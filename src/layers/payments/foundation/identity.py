"""Who a rider caller is, taken from the login only (never from the request)."""

from typing import Any, Dict

from applicant_service import get_applicant_by_profile
from models import ParticipantScope
from rider_identity import resolve_caller_profile_id, resolve_caller_tour_rider

from foundation.errors import PaymentError


def require_profile_id(event: Dict[str, Any]) -> str:
    """The caller's rider profile; ``403`` when the login has none."""
    profile_id = resolve_caller_profile_id(event)
    if not profile_id:
        raise PaymentError(
            "RIDER_NOT_IN_TOUR", "No rider profile is linked to this login", 403
        )
    return profile_id


def participant_ids(
    event: Dict[str, Any], tour_id: str, profile_id: str
) -> Dict[str, str]:
    """The caller's IDs in the tour by participant type; a type they are not is absent.

    An applicant who was allocated a Rider ID has both.
    """
    found: Dict[str, str] = {}
    rider, _ = resolve_caller_tour_rider(event, tour_id)
    if rider:
        found[ParticipantScope.TOUR_RIDER.value] = rider["riderId"]
    applicant = get_applicant_by_profile(tour_id, profile_id)
    if applicant:
        found[ParticipantScope.APPLICANT.value] = applicant["preRegistrationId"]
    return found
