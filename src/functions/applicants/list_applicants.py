"""List the applicants of a tour (tour registration workflow).

GET /v1/tours/{tourId}/applicants?status=&search=&limit=&nextToken=
"""

import sys

import applicant_service
from dynamodb_utils import scan_tour_items
from handler_utils import api_handler
from logger import get_logger
from rbac import Permission, require_permission
from response import bad_request_response, success_response
from validation import ValidationError, validate_tour_id

sys.path.insert(0, "/opt/python")

logger = get_logger(__name__)

DEFAULT_LIMIT = 50
MAX_LIMIT = 100
MAX_SEARCH_LENGTH = 100


def _limit(value):
    if value in (None, ""):
        return DEFAULT_LIMIT
    try:
        limit = int(value)
    except (TypeError, ValueError):
        limit = 0
    if limit < 1 or limit > MAX_LIMIT:
        raise ValidationError(
            f"limit must be between 1 and {MAX_LIMIT}", {"field": "limit"}
        )
    return limit


def _matches(search, applicant, profile):
    values = (
        applicant.get("preRegistrationId"),
        applicant.get("riderId"),
        profile.get("name"),
        profile.get("email"),
        profile.get("personalCode"),
    )
    return any(search in str(value).lower() for value in values if value)


@api_handler("Failed to list applicants")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.APPLICANT_MANAGE)
    if deny:
        return deny

    tour_id = (event.get("pathParameters") or {}).get("tourId")
    query = event.get("queryStringParameters") or {}
    status = query.get("status")
    search = (query.get("search") or "").strip().lower()
    try:
        validate_tour_id(tour_id)
        if status and not applicant_service.is_valid_status(status):
            raise ValidationError(
                "status must be an applicant status",
                {"field": "status", "allowed": sorted(applicant_service.ALL_STATUSES)},
            )
        if len(search) > MAX_SEARCH_LENGTH:
            raise ValidationError("search is too long", {"field": "search"})
        limit = _limit(query.get("limit"))
        offset = applicant_service.decode_token(query.get("nextToken"))
    except ValidationError as exc:
        return bad_request_response(exc.message, exc.details)
    except ValueError:
        return bad_request_response("Invalid nextToken", {"field": "nextToken"})

    # One scan serves the status counts, the filters and the mutual-match check.
    applicants = applicant_service.all_applicants(tour_id)
    status_counts = {}
    for applicant in applicants:
        key = applicant.get("status") or ""
        status_counts[key] = status_counts.get(key, 0) + 1

    filtered = [
        applicant
        for applicant in applicants
        if not status or applicant.get("status") == status
    ]
    filtered.sort(
        key=lambda item: applicant_service.participant_number(
            item.get("preRegistrationId")
        )
    )
    profiles = applicant_service.profiles_by_id(
        item.get("profileId") for item in (filtered if search else [])
    )
    if search:
        filtered = [
            item
            for item in filtered
            if _matches(search, item, profiles.get(item.get("profileId")) or {})
        ]

    page = filtered[offset : offset + limit]
    if not search:
        profiles = applicant_service.profiles_by_id(
            item.get("profileId") for item in page
        )
    refs = applicant_service.participant_refs(
        applicants,
        applicant_service.participant_ref_fields(scan_tour_items("Event", tour_id)),
    )
    items = [
        applicant_service.present_applicant(
            item,
            profiles.get(item.get("profileId")) or {},
            refs.get(item.get("preRegistrationId"), []),
            include_history=False,
        )
        for item in page
    ]
    next_offset = offset + limit
    return success_response(
        {
            "tourId": tour_id,
            "items": items,
            "count": len(items),
            "total": len(filtered),
            "statusCounts": status_counts,
            "nextToken": (
                applicant_service.encode_token(next_offset)
                if next_offset < len(filtered)
                else None
            ),
        }
    )
