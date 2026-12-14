"""
Archive tour Lambda function

Archives a completed tour by optionally exporting data to S3
and deleting tour-specific DynamoDB tables. A tour with unfinished payments or
refunds is not archived.

Tables are processed one at a time. A failed export stops the run before that
table is deleted, and running archive again continues with what is left.
"""

import sys

import json
import os
import time

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from logger import get_logger, log_event
from response import (
    success_response,
    error_response,
    bad_request_response,
    not_found_response,
)
from handler_utils import api_handler
from dynamodb_utils import get_item, put_item, get_tour_table_name
from validation import validate_tour_id, ValidationError
from models import TourStatus, TOUR_TABLE_TYPES, utc_now_iso
from rbac import require_permission, Permission
from self_service_policy import apply_tour_defaults

from foundation import archive_guard

sys.path.insert(0, "/opt/python")

logger = get_logger(__name__)

dynamodb_client = boto3.client("dynamodb")
s3_client = boto3.client("s3")

# Appended to the description so an archived record still shows it was cancelled.
CANCELLED_TOUR_MARKER = "CANCELLED TOUR"

# Payment records are kept for 8 years: a PhotosBucket lifecycle rule matches this tag.
PAYMENT_RETENTION_TAG = "retention=payments-8y"


def _is_deleted_or_deleting(table_name):
    """Return True if the table does not exist or is already being deleted"""
    try:
        response = dynamodb_client.describe_table(TableName=table_name)
    except ClientError as e:
        if e.response["Error"]["Code"] == "ResourceNotFoundException":
            return True
        raise
    return response["Table"]["TableStatus"] == "DELETING"


def _export_table_to_s3(table_name, tour_id, table_type):
    """
    Export table data to S3 as JSON (simple scan-based export)

    Returns the S3 key, or None if the table is empty. Raises if the export fails.
    """
    bucket = os.environ.get("PHOTOS_BUCKET")
    if not bucket:
        raise ValueError("Environment variable PHOTOS_BUCKET not set")

    # Scan all items from the table
    paginator = dynamodb_client.get_paginator("scan")
    items = []
    for page in paginator.paginate(TableName=table_name):
        items.extend(page.get("Items", []))

    if not items:
        logger.info("No items to export from %s", table_name)
        return None

    # Write to S3
    key = f"archives/{tour_id}/{table_type}.json"
    tags = {"Tagging": PAYMENT_RETENTION_TAG} if table_type == "Payment" else {}
    s3_client.put_object(
        Bucket=bucket,
        Key=key,
        Body=json.dumps(items, default=str),
        ContentType="application/json",
        **tags,
    )

    logger.info(
        "Exported %s items from %s to s3://%s/%s",
        len(items),
        table_name,
        bucket,
        key,
    )
    return key


def _delete_table(table_name):
    """Delete a DynamoDB table"""
    try:
        dynamodb_client.delete_table(TableName=table_name)
        logger.info("Delete initiated for table: %s", table_name)
    except ClientError as e:
        if e.response["Error"]["Code"] == "ResourceNotFoundException":
            logger.warning("Table %s does not exist, skipping", table_name)
        else:
            raise


def _wait_for_table_deletion(table_names, max_wait=90):
    """Wait for all tables to be deleted"""
    start = time.time()
    pending = set(table_names)

    while pending and (time.time() - start) < max_wait:
        for table_name in list(pending):
            try:
                dynamodb_client.describe_table(TableName=table_name)
            except ClientError as e:
                if e.response["Error"]["Code"] == "ResourceNotFoundException":
                    logger.info("Table %s deleted", table_name)
                    pending.discard(table_name)

        if pending:
            time.sleep(3)

    if pending:
        logger.warning("Tables still pending deletion after %ss: %s", max_wait, pending)


@api_handler("Failed to archive tour")
def lambda_handler(event, context):
    """
    Archive a completed tour

    Path Parameters:
        tourId: Tour identifier

    Query Parameters:
        exportToS3: Whether to export data to S3 before deletion (default: true).
            The Payment table is always exported, for its 8-year retention
        deleteTables: Whether to delete tour-specific tables (default: true)

    Steps:
        1. Verify tour exists and status is ACTIVE, COMPLETED or CANCELLED, and
           that no payment order is in progress and no refund is pending
           (PAYMENTS_NOT_SETTLED otherwise; nothing is exported or deleted)
        2. For each tour-specific table, optionally export its data to S3 (the
           Payment table always) and record the export key on the tour
        3. Optionally delete that table. A failed export stops here with
           ARCHIVE_EXPORT_FAILED and leaves the tour status unchanged
        4. Update Tour status to ARCHIVED (a CANCELLED tour also gets
           "CANCELLED TOUR" appended to its description)
    """
    log_event(logger, event)

    # Enforce RBAC — only TOUR_MANAGE permission may archive tours
    deny = require_permission(event, Permission.TOUR_MANAGE)
    if deny:
        return deny

    # Extract tour ID from path parameters
    tour_id = event.get("pathParameters", {}).get("tourId")

    if not tour_id:
        return bad_request_response("tourId is required in path")

    try:
        validate_tour_id(tour_id)
    except ValidationError as e:
        return bad_request_response(str(e))

    # Parse query parameters
    query_params = event.get("queryStringParameters") or {}
    export_to_s3 = query_params.get("exportToS3", "true").lower() == "true"
    delete_tables = query_params.get("deleteTables", "true").lower() == "true"

    # Get tour record
    tour = get_item(table_name_env="TOUR_MASTER_TABLE", key={"tourId": tour_id})

    if not tour:
        return not_found_response("Tour", tour_id)

    # Validate tour status (allow archiving from ACTIVE, COMPLETED or CANCELLED)
    current_status = tour.get("status")
    if current_status == TourStatus.ARCHIVED.value:
        return bad_request_response(f"Tour '{tour_id}' is already archived")

    if current_status not in [
        TourStatus.ACTIVE.value,
        TourStatus.COMPLETED.value,
        TourStatus.CANCELLED.value,
    ]:
        return bad_request_response(
            f"Tour '{tour_id}' must be in ACTIVE, COMPLETED or CANCELLED status "
            "to archive. "
            f"Current status: {current_status}"
        )

    unsettled = archive_guard.unsettled(tour_id)
    if any(unsettled.values()):
        logger.warning(
            "Archive of tour %s refused, payments not settled: %s", tour_id, unsettled
        )
        return error_response(
            error_code="PAYMENTS_NOT_SETTLED",
            message=(
                "The tour has payments or refunds that are not final. "
                "Archive it once they are."
            ),
            status_code=409,
            details=unsettled,
        )

    logger.info(
        "Archiving tour: %s (export=%s, delete=%s)",
        tour_id,
        export_to_s3,
        delete_tables,
    )

    # Keys recorded by an earlier, stopped run are kept
    export_keys = dict(tour.get("archiveExportKeys") or {})
    deleted_tables = []

    for table_type in TOUR_TABLE_TYPES:
        table_name = get_tour_table_name(table_type, tour_id)

        # Payment records are retained even when no export was asked for.
        if export_to_s3 or table_type == "Payment":
            try:
                key = (
                    None
                    if _is_deleted_or_deleting(table_name)
                    else _export_table_to_s3(table_name, tour_id, table_type)
                )
            except (BotoCoreError, ClientError, ValueError) as e:
                logger.error(
                    "Archive of tour %s stopped, export of %s failed: %s",
                    tour_id,
                    table_name,
                    e,
                )
                return error_response(
                    error_code="ARCHIVE_EXPORT_FAILED",
                    message=(
                        f"Export of the {table_type} table failed, so archiving "
                        "stopped without deleting it. Fix the issue and run "
                        "archive again to continue."
                    ),
                    status_code=500,
                    details={
                        "failedTable": table_type,
                        "deletedTables": len(deleted_tables),
                    },
                )

            if key:
                export_keys[table_type] = key
                # Saved before the delete so a later run still knows the export
                tour["archiveExportKeys"] = export_keys
                put_item("TOUR_MASTER_TABLE", tour)

        if delete_tables:
            _delete_table(table_name)
            deleted_tables.append(table_name)

    if deleted_tables:
        _wait_for_table_deletion(deleted_tables)

    # Update tour status to ARCHIVED
    now = utc_now_iso()
    tour["status"] = TourStatus.ARCHIVED.value
    tour["archivedAt"] = now
    tour["updatedAt"] = now

    if current_status == TourStatus.CANCELLED.value:
        description = tour.get("description") or ""
        if CANCELLED_TOUR_MARKER not in description:
            tour["description"] = (
                f"{description} - {CANCELLED_TOUR_MARKER}"
                if description
                else CANCELLED_TOUR_MARKER
            )

    put_item("TOUR_MASTER_TABLE", tour)

    logger.info("Tour %s archived successfully", tour_id)

    return success_response(
        {
            "tour": apply_tour_defaults(tour),
            "exportedTables": [t for t in TOUR_TABLE_TYPES if t in export_keys],
            "deletedTables": len(deleted_tables),
        }
    )
