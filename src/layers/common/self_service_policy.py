"""
Self-service permission resolution for riders.

Single place that turns the stored tour, ride, stage, and event settings into
the effective permissions used by the Rider API self-service endpoints and
returned (read-only) on ride and event responses.

Ride check-ins
- Stage check-in allowed: stage ``selfCheckInAllowed`` if set, else ride
  ``selfCheckInAllowed`` if set, else the stage-type default
  (START = true, FINISH = true, PIT_STOP = false).
- Not Riding allowed: the START stage's ``selfNotRidingAllowed``, default false.
- Quit Riding allowed: ride ``selfQuitRidingAllowed`` if set, else tour
  ``selfQuitRidingAllowed``, default false.

Event activities (gate model)
- Self-service allowed for one activity in one occurrence only when:
  * no level (event, activity, occurrence, occurrence activity override)
    explicitly says ``false``,
  * the activity effect is not staff-only (see ``STAFF_ONLY_EFFECTS``), and
  * the activity value, or the event value when the activity value is not set,
    is ``true``.
  Occurrence and override values can switch self-service off but never on.

Settings that are absent (or stored as null) fall through to the next level, so
rides and events created before these settings existed resolve to the defaults.
"""

from typing import Any, Dict, List, Optional

from models import TourStatus

STAGE_TYPE_SELF_CHECKIN_DEFAULTS = {
    "START": True,
    "FINISH": True,
    "PIT_STOP": False,
}


def _explicit_bool(value: Any) -> Optional[bool]:
    """Return the value when it is a stored boolean, else None (not set)."""
    return value if isinstance(value, bool) else None


def _first_set(*values: Any) -> Optional[bool]:
    for value in values:
        explicit = _explicit_bool(value)
        if explicit is not None:
            return explicit
    return None


def stage_check_in_allowed(ride: Dict[str, Any], stage: Dict[str, Any]) -> bool:
    """Resolve whether a rider may self check in at a stage."""
    resolved = _first_set(
        stage.get("selfCheckInAllowed"), ride.get("selfCheckInAllowed")
    )
    if resolved is not None:
        return resolved
    return STAGE_TYPE_SELF_CHECKIN_DEFAULTS.get(stage.get("type"), False)


def not_riding_allowed(ride: Dict[str, Any]) -> bool:
    """Resolve whether a rider may self-report Not Riding for a ride."""
    for stage in ride.get("stages") or []:
        if stage.get("type") == "START":
            return _explicit_bool(stage.get("selfNotRidingAllowed")) is True
    return False


def quit_riding_allowed(ride: Dict[str, Any], tour: Optional[Dict[str, Any]]) -> bool:
    """Resolve whether a rider may self-report Quit Riding for a ride."""
    resolved = _first_set(
        ride.get("selfQuitRidingAllowed"), (tour or {}).get("selfQuitRidingAllowed")
    )
    return resolved is True


def build_ride_self_service(
    ride: Dict[str, Any], tour: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    """Build the calculated ``selfService`` object returned on ride responses."""
    stages: List[Dict[str, Any]] = []
    for stage in sorted(
        ride.get("stages") or [], key=lambda item: int(item.get("stageNumber", 0))
    ):
        stages.append(
            {
                "stageNumber": int(stage.get("stageNumber", 0)),
                "stageId": stage.get("stageId"),
                "stageType": stage.get("type"),
                "checkInAllowed": stage_check_in_allowed(ride, stage),
            }
        )
    return {
        "quitRidingAllowed": quit_riding_allowed(ride, tour),
        "notRidingAllowed": not_riding_allowed(ride),
        "stages": stages,
    }


# Activity effects that only staff may record, whatever the self-service flags say.
STAFF_ONLY_EFFECTS = frozenset({"SET_STATUS", "ALLOCATE_RIDER_ID"})


def is_staff_only_effect(activity: Dict[str, Any]) -> bool:
    """Return True when the activity effect may never be recorded by self-service."""
    return (activity or {}).get("effect") in STAFF_ONLY_EFFECTS


def activity_self_service_allowed(
    event_definition: Dict[str, Any],
    activity: Dict[str, Any],
    occurrence: Dict[str, Any],
    override: Optional[Dict[str, Any]] = None,
) -> bool:
    """Resolve rider self-service for one activity in one occurrence (gate model)."""
    levels = (
        event_definition.get("selfServiceAllowed"),
        activity.get("selfServiceAllowed"),
        occurrence.get("selfServiceAllowed"),
        (override or {}).get("selfServiceAllowed"),
    )
    if any(_explicit_bool(value) is False for value in levels):
        return False
    if is_staff_only_effect(activity):
        return False
    base = _first_set(
        activity.get("selfServiceAllowed"), event_definition.get("selfServiceAllowed")
    )
    return base is True


def apply_tour_defaults(tour: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Return the tour with its read-time defaults applied.

    ``selfQuitRidingAllowed`` and ``paymentsEnabled`` are always present
    (missing -> false), and ``registrationOpen`` is reported false unless the tour is ``OPEN``.
    """
    if tour is None:
        return None
    result = dict(tour)
    result["selfQuitRidingAllowed"] = (
        _explicit_bool(tour.get("selfQuitRidingAllowed")) is True
    )
    result["paymentsEnabled"] = _explicit_bool(tour.get("paymentsEnabled")) is True
    if "registrationOpen" in result and result.get("status") != TourStatus.OPEN.value:
        result["registrationOpen"] = False
    return result
