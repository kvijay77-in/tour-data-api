"""Search rider profiles for personal-code administration (ADMINISTRATOR only).

GET /v1/admin/riders/profiles?search=&missingPersonalCode=&tourId=&limit=&nextToken=
"""

import base64
import binascii
import json
import sys

import applicant_service
from dynamodb_utils import get_table, scan_tour_items
from handler_utils import api_handler
from personal_code_admin import PROFILE_SUMMARY_FIELDS, profile_summary
from rbac import Permission, require_permission
from response import bad_request_response, success_response
from validation import ValidationError, validate_tour_id

sys.path.insert(0, "/opt/python")

DEFAULT_LIMIT = 50
MAX_LIMIT = 100
MAX_SEARCH_LENGTH = 100
SCAN_PAGE_SIZE = 200
MAX_SCAN_PAGES = 20


def _parse_query(query):
    search = (query.get("search") or "").strip().lower()
    if len(search) > MAX_SEARCH_LENGTH:
        raise ValidationError("search is too long", {"field": "search"})
    missing = (query.get("missingPersonalCode") or "").lower()
    if missing not in ("", "true", "false"):
        raise ValidationError(
            "missingPersonalCode must be true or false",
            {"field": "missingPersonalCode"},
        )
    try:
        limit = int(query.get("limit") or DEFAULT_LIMIT)
    except ValueError:
        limit = 0
    if limit < 1 or limit > MAX_LIMIT:
        raise ValidationError(
            f"limit must be between 1 and {MAX_LIMIT}", {"field": "limit"}
        )
    tour_id = query.get("tourId")
    if tour_id:
        validate_tour_id(tour_id)
    return search, {"true": True, "false": False}.get(missing), limit, tour_id


def _matches(profile, search, missing):
    if missing is not None and (not profile.get("personalCode")) != missing:
        return False
    if not search:
        return True
    values = (
        profile.get("name"),
        profile.get("email"),
        profile.get("personalCode"),
        profile.get("profileId"),
    )
    return any(search in str(value).lower() for value in values if value)


def _encode_key(profile_id):
    raw = json.dumps({"profileId": profile_id}).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_key(token):
    if not token:
        return None
    try:
        key = json.loads(base64.urlsafe_b64decode(token.encode("ascii")))
    except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise ValidationError("Invalid nextToken", {"field": "nextToken"}) from exc
    if not isinstance(key, dict) or not isinstance(key.get("profileId"), str):
        raise ValidationError("Invalid nextToken", {"field": "nextToken"})
    return {"profileId": key["profileId"]}


def _tour_profiles(tour_id, search, missing, limit, token):
    """Profiles of a tour's applicants and riders (offset paging)."""
    try:
        offset = applicant_service.decode_token(token)
    except ValueError as exc:
        raise ValidationError("Invalid nextToken", {"field": "nextToken"}) from exc
    profile_ids = {
        item.get("profileId") for item in applicant_service.all_applicants(tour_id)
    }
    profile_ids |= {
        item.get("profileId") for item in scan_tour_items("TourRider", tour_id)
    }
    profiles = applicant_service.profiles_by_id(profile_ids)
    matched = sorted(
        (p for p in profiles.values() if _matches(p, search, missing)),
        key=lambda p: ((p.get("name") or "").lower(), p.get("profileId")),
    )
    page = matched[offset : offset + limit]
    next_offset = offset + limit
    next_token = (
        applicant_service.encode_token(next_offset)
        if next_offset < len(matched)
        else None
    )
    return page, next_token


def _all_profiles(search, missing, limit, token):
    """Paged projected scan; the token is the last profile examined."""
    table = get_table("RIDER_PROFILE_TABLE")
    names = {f"#{field}": field for field in PROFILE_SUMMARY_FIELDS}
    params = {
        "ProjectionExpression": ", ".join(names),
        "ExpressionAttributeNames": names,
        "Limit": SCAN_PAGE_SIZE,
    }
    start_key = _decode_key(token)
    page = []
    last_examined = None
    for _ in range(MAX_SCAN_PAGES):
        if start_key:
            params["ExclusiveStartKey"] = start_key
        response = table.scan(**params)
        for profile in response.get("Items", []):
            last_examined = profile.get("profileId")
            if _matches(profile, search, missing):
                page.append(profile)
                if len(page) == limit:
                    return page, _encode_key(last_examined)
        start_key = response.get("LastEvaluatedKey")
        if not start_key:
            return page, None
    return page, _encode_key(last_examined) if last_examined else None


@api_handler("Failed to search rider profiles")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.PERSONAL_CODE_MANAGE)
    if deny:
        return deny
    query = event.get("queryStringParameters") or {}
    try:
        search, missing, limit, tour_id = _parse_query(query)
        if tour_id:
            page, next_token = _tour_profiles(
                tour_id, search, missing, limit, query.get("nextToken")
            )
        else:
            page, next_token = _all_profiles(
                search, missing, limit, query.get("nextToken")
            )
    except ValidationError as exc:
        return bad_request_response(exc.message, exc.details)

    items = [profile_summary(profile) for profile in page]
    return success_response(
        {"items": items, "count": len(items), "nextToken": next_token}
    )
