"""Set or clear a rider profile's personal code (ADMINISTRATOR only).

PUT /v1/admin/riders/profile/{profileId}/personal-code
Body: {"personalCode": "D220"} or {"personalCode": null}

Only the personal code changes; the full profile required-attribute checks are
not run, so incomplete profiles can still receive a code.
"""

import json
import sys

from botocore.exceptions import ClientError

from dynamodb_utils import get_item, get_table, query_items
from handler_utils import api_handler
from logger import get_logger
from models import utc_now_iso
from personal_code_admin import (
    profile_summary,
    validate_personal_code,
    validate_profile_id,
)
from rbac import Permission, require_permission
from response import bad_request_response, error_response, success_response
from validation import ValidationError

sys.path.insert(0, "/opt/python")

logger = get_logger(__name__)


def _actor(event):
    claims = (
        (event.get("requestContext") or {})
        .get("authorizer", {})
        .get("jwt", {})
        .get("claims", {})
    )
    return claims.get("sub") or "unknown"


@api_handler("Failed to update personal code")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PERSONAL_CODE_MANAGE)
    if deny:
        return deny

    try:
        profile_id = validate_profile_id(
            (event.get("pathParameters") or {}).get("profileId")
        )
        try:
            body = json.loads(event.get("body") or "{}")
        except json.JSONDecodeError as exc:
            raise ValidationError("Request body must be valid JSON") from exc
        if not isinstance(body, dict) or "personalCode" not in body:
            raise ValidationError(
                "personalCode is required (null clears it)",
                {"field": "personalCode"},
            )
        code = validate_personal_code(body["personalCode"])
    except ValidationError as exc:
        return bad_request_response(exc.message, exc.details)

    profile = get_item("RIDER_PROFILE_TABLE", {"profileId": profile_id})
    if not profile:
        return error_response(
            "PROFILE_NOT_FOUND", "Rider profile not found.", status_code=404
        )
    current = profile.get("personalCode")
    if current == code:
        return success_response(profile_summary(profile))

    if code:
        existing = query_items(
            table_name_env="RIDER_PROFILE_TABLE",
            key_condition_expression="personalCode = :personalCode",
            expression_values={":personalCode": code},
            index_name="PersonalCodeIndex",
            limit=1,
        )
        if existing and existing[0].get("profileId") != profile_id:
            return error_response(
                "PERSONAL_CODE_ALREADY_EXISTS",
                f"Personal code {code} is already used by another rider.",
                status_code=409,
            )

    now = utc_now_iso()
    actor = _actor(event)
    values = {":now": now, ":actor": actor}
    if current:
        condition = "personalCode = :current"
        values[":current"] = current
    else:
        condition = "attribute_exists(profileId) AND attribute_not_exists(personalCode)"
    if code:
        update = (
            "SET personalCode = :code, personalCodeUpdatedAt = :now, "
            "personalCodeUpdatedBy = :actor, updatedAt = :now"
        )
        values[":code"] = code
    else:
        update = (
            "REMOVE personalCode SET personalCodeUpdatedAt = :now, "
            "personalCodeUpdatedBy = :actor, updatedAt = :now"
        )
    try:
        response = get_table("RIDER_PROFILE_TABLE").update_item(
            Key={"profileId": profile_id},
            UpdateExpression=update,
            ConditionExpression=condition,
            ExpressionAttributeValues=values,
            ReturnValues="ALL_NEW",
        )
    except ClientError as exc:
        if (
            exc.response.get("Error", {}).get("Code")
            == "ConditionalCheckFailedException"
        ):
            return error_response(
                "PROFILE_CHANGED",
                "The profile was changed by someone else; reload and try again.",
                status_code=409,
            )
        raise

    # Audit entry: IDs and the action only, never the code or other PII.
    logger.info(
        "Personal code %s: profileId=%s by=%s",
        "set" if code else "cleared",
        profile_id,
        actor,
    )
    return success_response(profile_summary(response.get("Attributes") or {}))
