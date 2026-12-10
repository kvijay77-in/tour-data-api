"""Get one tour applicant with status history and activity inputs.

GET /v1/tours/{tourId}/applicants/{preRegistrationId}
"""

import sys

import applicant_service
from dynamodb_utils import get_item, scan_tour_items
from handler_utils import api_handler
from rbac import Permission, require_permission
from response import bad_request_response, error_response, success_response
from validation import ValidationError, validate_rider_id, validate_tour_id

sys.path.insert(0, "/opt/python")


@api_handler("Failed to get applicant")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.APPLICANT_MANAGE)
    if deny:
        return deny

    params = event.get("pathParameters") or {}
    tour_id = params.get("tourId")
    pre_registration_id = params.get("preRegistrationId")
    try:
        validate_tour_id(tour_id)
        validate_rider_id(pre_registration_id, "preRegistrationId")
    except ValidationError as exc:
        return bad_request_response(exc.message, exc.details)

    applicant = applicant_service.get_applicant(tour_id, pre_registration_id)
    if not applicant:
        return error_response(
            "APPLICANT_NOT_FOUND", "Applicant not found.", status_code=404
        )
    profile = get_item("RIDER_PROFILE_TABLE", {"profileId": applicant["profileId"]})
    refs = applicant_service.participant_refs(
        applicant_service.all_applicants(tour_id),
        applicant_service.participant_ref_fields(scan_tour_items("Event", tour_id)),
    )
    return success_response(
        applicant_service.present_applicant(
            applicant, profile or {}, refs.get(pre_registration_id, [])
        )
    )
