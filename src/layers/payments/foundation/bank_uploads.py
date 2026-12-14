"""Bank statement uploads: a presigned ``PUT``, then validation and matching.

``UPLOAD#<uploadId>`` / ``META`` of ``PaymentReconciliation`` holds the status. A file is
validated as a whole before anything is applied; each of its lines is then written with
its hash and claims in one transaction, so a run that stops part way leaves whole lines,
and uploading the file again imports the rest.
"""

import hashlib
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import boto3
from botocore.exceptions import ClientError

from dynamodb_utils import batch_get_items, get_table, query_items
from logger import get_logger
from models import utc_now_iso
from validation import ValidationError

from foundation import (
    audit,
    bank_csv,
    bank_formats,
    bank_lines,
    bank_matching,
    bank_targets,
    notify,
    paging,
    store,
    timeline,
)
from foundation.errors import PaymentError
from foundation.ids import new_id
from foundation.lookup import RETENTION

logger = get_logger(__name__)

PENDING = "PENDING"
PROCESSING = "PROCESSING"
COMPLETED = "COMPLETED"
REJECTED = "REJECTED"
FAILED = "FAILED"
STATUSES = (PENDING, PROCESSING, COMPLETED, REJECTED, FAILED)

UPLOAD_PREFIX = "bank-uploads"
URL_SECONDS = 900
MAX_FILE_NAME_LENGTH = 255

_TABLE = "PAYMENT_RECONCILIATION_TABLE"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_KEY = re.compile(rf"{UPLOAD_PREFIX}/(upl_[A-Za-z0-9]{{1,40}})\.csv")
_FIELDS = (
    "uploadId",
    "formatId",
    "fileName",
    "status",
    "counts",
    "errorCount",
    "createdAt",
    "createdBy",
    "processedAt",
)
_clients: Dict[str, Any] = {}

Record = Dict[str, Any]


def _s3():
    if "s3" not in _clients:
        _clients["s3"] = boto3.client("s3")
    return _clients["s3"]


def _key(upload_id: str) -> Dict[str, str]:
    return {"pk": f"UPLOAD#{upload_id}", "sk": "META"}


def _hash_key(sha256: str) -> Dict[str, str]:
    return {"pk": f"FILEHASH#{sha256}", "sk": "META"}


def _expires_at() -> int:
    return int((datetime.now(timezone.utc) + RETENTION).timestamp())


def upload_id_of_key(key: str) -> Optional[str]:
    """The upload of an object key, ``None`` for any other object."""
    match = _KEY.fullmatch(key or "")
    return match.group(1) if match else None


def validate_request(body: Dict[str, Any]) -> Dict[str, str]:
    """``{formatId, fileName, sha256}``."""
    if set(body) != {"formatId", "fileName", "sha256"} or not all(
        isinstance(value, str) for value in body.values()
    ):
        raise ValidationError("The body must be { formatId, fileName, sha256 }")
    bank_formats.validate_format_id(body["formatId"])
    name = body["fileName"].strip()
    if not 1 <= len(name) <= MAX_FILE_NAME_LENGTH:
        raise ValidationError(f"fileName must be 1-{MAX_FILE_NAME_LENGTH} characters")
    sha256 = body["sha256"].lower()
    if not _SHA256.fullmatch(sha256):
        raise ValidationError("sha256 must be 64 hexadecimal characters")
    return {"formatId": body["formatId"], "fileName": name, "sha256": sha256}


def create_upload(request: Dict[str, str], actor: str) -> Dict[str, Any]:
    """``{uploadId, uploadUrl, expiresAt}`` for a file not processed before."""
    bank_formats.require_format(request["formatId"])
    table = get_table(_TABLE)
    done = table.get_item(Key=_hash_key(request["sha256"]), ConsistentRead=True)
    if "Item" in done:
        raise PaymentError(
            "BANK_FILE_DUPLICATE",
            "This file was already processed",
            details={"uploadId": done["Item"]["uploadId"]},
        )

    upload_id = new_id("upl")
    now = utc_now_iso()
    table.put_item(
        Item={
            **_key(upload_id),
            "gsi1pk": f"UPLOAD#{PENDING}",
            "gsi1sk": now,
            "uploadId": upload_id,
            **request,
            "status": PENDING,
            "createdAt": now,
            "createdBy": actor,
            "expiresAt": _expires_at(),
        }
    )
    url = _s3().generate_presigned_url(
        "put_object",
        Params={
            "Bucket": os.environ["PAYMENTS_DATA_BUCKET"],
            "Key": f"{UPLOAD_PREFIX}/{upload_id}.csv",
            "ContentType": "text/csv",
        },
        ExpiresIn=URL_SECONDS,
    )
    expires = datetime.now(timezone.utc) + timedelta(seconds=URL_SECONDS)
    audit.log_audit("BANK_UPLOAD_CREATED", actor, uploadId=upload_id)
    return {
        "uploadId": upload_id,
        "uploadUrl": url,
        "expiresAt": expires.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


# ----------------------------------------------------------------------------
# Reads
# ----------------------------------------------------------------------------


def _view(item: Record) -> Record:
    return {name: item.get(name) for name in _FIELDS}


def list_uploads(limit: int, next_token: Optional[str]) -> Dict[str, Any]:
    """``{uploads, nextToken}``, newest first."""
    after = paging.decode_token(next_token)
    found: List[Record] = []
    for status in STATUSES:
        found += query_items(
            _TABLE,
            key_condition_expression="gsi1pk = :partition",
            expression_values={":partition": f"UPLOAD#{status}"},
            index_name="TypeStatusIndex",
        )
    page, token = paging.page(
        paging.newest_first(found, "uploadId"), limit, after, id_field="uploadId"
    )
    return {"uploads": [_view(item) for item in page], "nextToken": token}


def get_upload(upload_id: str) -> Record:
    """An upload with its row errors."""
    item = get_table(_TABLE).get_item(Key=_key(upload_id), ConsistentRead=True)
    if "Item" not in item:
        raise PaymentError("BANK_UPLOAD_NOT_FOUND", "Bank upload not found", 404)
    return {**_view(item["Item"]), "rowErrors": item["Item"].get("rowErrors", [])}


# ----------------------------------------------------------------------------
# Processing
# ----------------------------------------------------------------------------


def _move(
    upload_id: str, status: str, expected: List[str], changes: Record
) -> Optional[Record]:
    """The upload after the change; ``None`` when it is not in an expected status."""
    changes = {**changes, "status": status, "gsi1pk": f"UPLOAD#{status}"}
    conditions = {f":expected{index}": value for index, value in enumerate(expected)}
    try:
        response = get_table(_TABLE).update_item(
            Key=_key(upload_id),
            UpdateExpression="SET "
            + ", ".join(f"#{name} = :{name}" for name in changes),
            ConditionExpression=f"#status IN ({', '.join(conditions)})",
            ExpressionAttributeNames={f"#{name}": name for name in changes},
            ExpressionAttributeValues={
                **{f":{name}": value for name, value in changes.items()},
                **conditions,
            },
            ReturnValues="ALL_NEW",
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return None
    return response["Attributes"]


def _reject(upload_id: str, parsed: bank_csv.ParsedStatement) -> None:
    _move(
        upload_id,
        REJECTED,
        [PROCESSING],
        {
            "rowErrors": parsed.errors,
            "errorCount": parsed.error_count,
            "processedAt": utc_now_iso(),
        },
    )


def _imported(line_hash: str) -> bool:
    response = get_table(_TABLE).get_item(
        Key=bank_lines.hash_key(line_hash), ConsistentRead=True
    )
    return "Item" in response


def _import_line(upload_id: str, line: Record, line_hash: str) -> bool:
    """Store one line; ``False`` when it was imported before."""
    if store.try_commit(bank_lines.import_ops(upload_id, line, line_hash)):
        return True
    if _imported(line_hash):
        return False
    # A target was taken meanwhile: keep the line, for an organizer to match.
    line.update(matchStatus=bank_matching.UNMATCHED, targets=[], suggestions=[])
    store.commit(bank_lines.import_ops(upload_id, line, line_hash))
    return True


def _apply(upload_id: str, rows: List[Record]) -> Dict[str, int]:
    """Skip the lines already imported, match the others and store them."""
    hashes = bank_lines.line_hashes(rows)
    known = {
        item["pk"]
        for item in batch_get_items(_TABLE, [bank_lines.hash_key(h) for h in hashes])
    }
    new = [
        (row, line_hash)
        for row, line_hash in zip(rows, hashes)
        if bank_lines.hash_key(line_hash)["pk"] not in known
    ]
    counts = {
        "rows": len(rows),
        "matched": 0,
        "suggested": 0,
        "unmatched": 0,
        "skipped": len(rows) - len(new),
    }
    if not new:
        return counts

    days = sorted(row["date"] for row, _ in new)
    window = timedelta(days=bank_matching.DATE_WINDOW_DAYS)
    candidates = bank_targets.open_candidates(
        (datetime.fromisoformat(days[0]) - window).date().isoformat(),
        (datetime.fromisoformat(days[-1]) + window).date().isoformat(),
    )
    bank_matching.match([row for row, _ in new], candidates)

    for row, line_hash in new:
        if not _import_line(upload_id, row, line_hash):
            counts["skipped"] += 1
            continue
        counts[row["matchStatus"].lower()] += 1
        bank_targets.mark_suggested(row["suggestions"])
    return counts


def process(upload_id: str) -> None:
    """Validate and apply an uploaded file. A repeated event changes nothing.

    An unexpected error is raised: the failure destination then marks the upload.
    """
    upload = _move(upload_id, PROCESSING, [PENDING], {})
    if not upload:
        logger.info("Bank upload is not pending: uploadId=%s", upload_id)
        return

    fmt = bank_formats.require_format(upload["formatId"])
    found = _s3().get_object(
        Bucket=os.environ["PAYMENTS_DATA_BUCKET"],
        Key=f"{UPLOAD_PREFIX}/{upload_id}.csv",
    )
    if found["ContentLength"] > fmt["maxFileBytes"]:
        _reject(
            upload_id,
            bank_csv.rejected("FILE_TOO_LARGE", "The file is too large"),
        )
        return
    data = found["Body"].read()
    parsed = bank_csv.parse(data, fmt)
    if parsed.errors:
        _reject(upload_id, parsed)
        return

    counts = _apply(upload_id, parsed.rows)
    # The hash of what was read, not of what the caller declared.
    sha256 = hashlib.sha256(data).hexdigest()
    try:
        get_table(_TABLE).put_item(
            Item={
                **_hash_key(sha256),
                "uploadId": upload_id,
                "expiresAt": _expires_at(),
            },
            ConditionExpression="attribute_not_exists(pk)",
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
    _move(
        upload_id,
        COMPLETED,
        [PROCESSING],
        {
            "counts": counts,
            "errorCount": 0,
            "sha256": sha256,
            "processedAt": utc_now_iso(),
        },
    )
    audit.log_audit(
        "BANK_UPLOAD_PROCESSED", timeline.SYSTEM, uploadId=upload_id, **counts
    )
    notify.bank_upload_processed(upload_id)


def fail(upload_id: str, code: str) -> None:
    """Record that the processor stopped. A finished upload is left as it is."""
    message = (
        "The file was not processed in time"
        if code == "PROCESSING_TIMEOUT"
        else "The file could not be processed"
    )
    _move(
        upload_id,
        FAILED,
        [PENDING, PROCESSING],
        {
            "rowErrors": [{"row": 0, "code": code, "message": message}],
            "errorCount": 1,
            "processedAt": utc_now_iso(),
        },
    )
