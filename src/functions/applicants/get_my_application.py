"""The calling rider's own application for a tour (Rider API).

GET /v1/tours/{tourId}/applicants/me
"""

import sys

import applicant_service
from handler_utils import api_handler
from rbac import Permission, require_permission
from response import bad_request_response, error_response, success_response
from rider_identity import resolve_caller_applicant
from validation import ValidationError, validate_tour_id

sys.path.insert(0, "/opt/python")

# Staff identities in the status history are not returned to riders.
RIDER_HISTORY_FIELDS = ("status", "at", "source", "eventId", "activityId", "decision")


@api_handler("Failed to get application")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.READ)
    if deny:
        return deny

    tour_id = (event.get("pathParameters") or {}).get("tourId")
    try:
        validate_tour_id(tour_id)
    except ValidationError as exc:
        return bad_request_response(exc.message, exc.details)

    _profile_id, applicant, error = resolve_caller_applicant(event, tour_id)
    if error:
        return error
    if not applicant:
        return error_response(
            "APPLICATION_NOT_FOUND",
            "You have not pre-registered for this tour.",
            status_code=404,
        )
    result = applicant_service.present_applicant(applicant, include_history=False)
    for field_name in ("statusUpdatedBy", "riderIdAllocatedBy"):
        result.pop(field_name, None)
    result["statusHistory"] = [
        {key: entry[key] for key in RIDER_HISTORY_FIELDS if entry.get(key)}
        for entry in applicant.get("statusHistory") or []
    ]
    return success_response(result)
