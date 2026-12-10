"""
Event dates and windows.

- Event definitions carry ``startDate``/``endDate`` (ISO 8601 dates).
- Occurrences carry ``startDate``/``endDate``. Occurrences created before these
  fields existed are read as one-day windows (``startDate = endDate = date``).
- Activities may carry ``opensOn``/``closesOn``; an occurrence activity override
  may change them. The effective activity window is the activity window
  clipped to the occurrence window.

Dates are compared as UTC calendar dates, the same as ride self check-in.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from validation import ValidationError, validate_iso_date


def occurrence_window(occurrence: Dict[str, Any]) -> Tuple[str, str]:
    start = occurrence.get("startDate") or occurrence.get("date") or ""
    end = occurrence.get("endDate") or start
    return start, end


def override_for(occurrence: Dict[str, Any], activity_id: str) -> Dict[str, Any]:
    for override in occurrence.get("activityOverrides") or []:
        if override.get("activityId") == activity_id:
            return override
    return {}


def activity_window(
    occurrence: Dict[str, Any], activity: Dict[str, Any]
) -> Tuple[str, str]:
    """Effective (opensOn, closesOn) for an activity in an occurrence."""
    occurrence_start, occurrence_end = occurrence_window(occurrence)
    override = override_for(occurrence, activity.get("activityId"))
    opens = override.get("opensOn") or activity.get("opensOn") or occurrence_start
    closes = override.get("closesOn") or activity.get("closesOn") or occurrence_end
    return max(opens, occurrence_start), min(closes, occurrence_end)


def is_within(day: str, window: Tuple[str, str]) -> bool:
    start, end = window
    return bool(day) and start <= day <= end


def optional_date(body: Dict[str, Any], field_name: str) -> Optional[str]:
    """Return a validated ISO date, or None when absent/null."""
    value = body.get(field_name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError(
            f"{field_name} must be a date (YYYY-MM-DD)",
            {"field": field_name, "value": value},
        )
    validate_iso_date(value, field_name)
    return value


def validate_range(
    start: Optional[str],
    end: Optional[str],
    start_field: str = "startDate",
    end_field: str = "endDate",
) -> None:
    if start and end and end < start:
        raise ValidationError(
            f"{end_field} must be on or after {start_field}",
            {"field": end_field, "value": end},
        )


def validate_inside(
    start: Optional[str],
    end: Optional[str],
    outer_start: Optional[str],
    outer_end: Optional[str],
    field_name: str,
    outer_label: str,
) -> None:
    """Both bounds (when set) must fall inside the outer range (when set)."""
    for value in (start, end):
        if not value:
            continue
        if (outer_start and value < outer_start) or (outer_end and value > outer_end):
            raise ValidationError(
                f"{field_name} must be within the {outer_label} "
                f"({outer_start or '...'} to {outer_end or '...'})",
                {"field": field_name, "value": value},
            )
