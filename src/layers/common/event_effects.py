"""
Generic event activity extensions: participant scope, activity effects,
eligibility, input fields and activity windows.

- ``participantScope``: ``TOUR_RIDER`` (default) or ``APPLICANT`` (pre-tour).
- ``effect``: what recording the activity does. ``NONE`` and ``CAPTURE_INPUT``
  are allowed in both scopes; ``CREATE_PARTICIPANT``, ``SET_STATUS``,
  ``WITHDRAW_PARTICIPANT`` and ``ALLOCATE_RIDER_ID`` only on APPLICANT events.
- ``decisionOptions``: SET_STATUS choices, each mapping to an applicant status.
- ``eligibleStatuses``: applicant statuses that may record the activity.
- ``inputFields``: a small schema of values captured with a record.
- ``payment``: the activity is completed by paying (see ``event_payments``).

The definition rules are validated here; the record-time behaviour lives in
``event_engine.record_activity`` (both scopes) and ``applicant_events``.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from applicant_service import ALL_STATUSES
from models import ActivityEffect, InputFieldType, ParticipantScope
from validation import PARTICIPANT_ID_PATTERN, ValidationError
import event_payments
import event_schedule

APPLICANT_ONLY_EFFECTS = frozenset(
    {
        ActivityEffect.CREATE_PARTICIPANT.value,
        ActivityEffect.SET_STATUS.value,
        ActivityEffect.WITHDRAW_PARTICIPANT.value,
        ActivityEffect.ALLOCATE_RIDER_ID.value,
    }
)
ALL_EFFECTS = frozenset(effect.value for effect in ActivityEffect)
SCOPES = frozenset(scope.value for scope in ParticipantScope)
# Effects whose records change the participant and therefore cannot be cancelled.
NON_CANCELLABLE_EFFECTS = APPLICANT_ONLY_EFFECTS
# Effects whose activity may be recorded more than once (latest record wins).
REPEATABLE_EFFECTS = frozenset(
    {ActivityEffect.SET_STATUS.value, ActivityEffect.CAPTURE_INPUT.value}
)

INPUT_KEY_PATTERN = re.compile(r"^[a-z][a-zA-Z0-9]{0,29}$")
OPTION_VALUE_PATTERN = re.compile(r"^[A-Za-z0-9_\-]{1,40}$")
DECISION_VALUE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{0,29}$")
MAX_INPUT_FIELDS = 10
MAX_OPTIONS = 30
DEFAULT_TEXT_MAX_LENGTH = 500
MAX_TEXT_MAX_LENGTH = 2000
MAX_LABEL_LENGTH = 100
INPUT_FIELD_KEYS = {
    "key",
    "label",
    "type",
    "required",
    "options",
    "refAllowedStatuses",
    "maxLength",
}


class InputError(Exception):
    """Invalid record ``inputs`` (422)."""

    def __init__(self, code: str, message: str, details: Optional[Dict] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def effect_of(activity: Dict[str, Any]) -> str:
    return activity.get("effect") or ActivityEffect.NONE.value


def scope_of(event_definition: Dict[str, Any]) -> str:
    return event_definition.get("participantScope") or ParticipantScope.TOUR_RIDER.value


def is_applicant_event(event_definition: Dict[str, Any]) -> bool:
    return scope_of(event_definition) == ParticipantScope.APPLICANT.value


# ---------------------------------------------------------------------------
# Definition validation
# ---------------------------------------------------------------------------


def _label(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_LABEL_LENGTH:
        raise ValidationError(
            f"{field_name} must be a non-empty string of at most {MAX_LABEL_LENGTH} characters",
            {"field": field_name, "value": value},
        )
    return value.strip()


def _status_list(value: Any, field_name: str) -> List[str]:
    if not isinstance(value, list) or not value:
        raise ValidationError(
            f"{field_name} must be a non-empty list of applicant statuses",
            {"field": field_name, "value": value},
        )
    invalid = [item for item in value if item not in ALL_STATUSES]
    if invalid:
        raise ValidationError(
            f"{field_name} has unknown status(es): {', '.join(map(str, invalid))}",
            {"field": field_name, "value": invalid, "allowed": sorted(ALL_STATUSES)},
        )
    return list(dict.fromkeys(value))


def _decision_options(value: Any, prefix: str) -> List[Dict[str, Any]]:
    field_name = f"{prefix}.decisionOptions"
    if not isinstance(value, list) or not value:
        raise ValidationError(
            "decisionOptions must be a non-empty list for SET_STATUS activities",
            {"field": field_name},
        )
    options = []
    seen = set()
    for index, option in enumerate(value):
        option_field = f"{field_name}[{index}]"
        if not isinstance(option, dict):
            raise ValidationError(
                "decision option must be an object", {"field": option_field}
            )
        option_value = option.get("value")
        if not isinstance(option_value, str) or not DECISION_VALUE_PATTERN.match(
            option_value
        ):
            raise ValidationError(
                "decision option value must be 1-30 uppercase letters, digits or _",
                {"field": f"{option_field}.value", "value": option_value},
            )
        if option_value in seen:
            raise ValidationError(
                f"Duplicate decision option value {option_value}",
                {"field": f"{option_field}.value"},
            )
        seen.add(option_value)
        target = option.get("targetStatus")
        if target not in ALL_STATUSES:
            raise ValidationError(
                "targetStatus must be an applicant status",
                {"field": f"{option_field}.targetStatus", "value": target},
            )
        options.append(
            {
                "value": option_value,
                "label": _label(option.get("label"), f"{option_field}.label"),
                "targetStatus": target,
            }
        )
    return options


def _options(value: Any, field_name: str) -> List[Dict[str, Any]]:
    if not isinstance(value, list) or not value or len(value) > MAX_OPTIONS:
        raise ValidationError(
            f"options must be a list of 1-{MAX_OPTIONS} options",
            {"field": field_name},
        )
    options = []
    seen = set()
    for index, option in enumerate(value):
        option_field = f"{field_name}[{index}]"
        if not isinstance(option, dict):
            raise ValidationError("option must be an object", {"field": option_field})
        option_value = option.get("value")
        if not isinstance(option_value, str) or not OPTION_VALUE_PATTERN.match(
            option_value
        ):
            raise ValidationError(
                "option value must be 1-40 letters, digits, _ or -",
                {"field": f"{option_field}.value", "value": option_value},
            )
        if option_value in seen:
            raise ValidationError(
                f"Duplicate option value {option_value}",
                {"field": f"{option_field}.value"},
            )
        seen.add(option_value)
        options.append(
            {
                "value": option_value,
                "label": _label(option.get("label"), f"{option_field}.label"),
            }
        )
    return options


def _input_fields(value: Any, prefix: str, scope: str) -> List[Dict[str, Any]]:
    field_name = f"{prefix}.inputFields"
    if not isinstance(value, list) or not value or len(value) > MAX_INPUT_FIELDS:
        raise ValidationError(
            f"inputFields must be a list of 1-{MAX_INPUT_FIELDS} fields",
            {"field": field_name},
        )
    fields = []
    seen = set()
    types = {item.value for item in InputFieldType}
    for index, item in enumerate(value):
        item_field = f"{field_name}[{index}]"
        if not isinstance(item, dict):
            raise ValidationError(
                "input field must be an object", {"field": item_field}
            )
        unknown = sorted(set(item) - INPUT_FIELD_KEYS)
        if unknown:
            raise ValidationError(
                f"Unsupported input field attribute(s): {', '.join(unknown)}",
                {"field": f"{item_field}.{unknown[0]}"},
            )
        key = item.get("key")
        if not isinstance(key, str) or not INPUT_KEY_PATTERN.match(key):
            raise ValidationError(
                "input field key must start with a lowercase letter and use letters or digits (max 30)",
                {"field": f"{item_field}.key", "value": key},
            )
        if key in seen:
            raise ValidationError(
                f"Duplicate input field key {key}", {"field": f"{item_field}.key"}
            )
        seen.add(key)
        field_type = item.get("type")
        if field_type not in types:
            raise ValidationError(
                "input field type is not supported",
                {
                    "field": f"{item_field}.type",
                    "value": field_type,
                    "allowed": sorted(types),
                },
            )
        required = item.get("required", False)
        if not isinstance(required, bool):
            raise ValidationError(
                "required must be true or false", {"field": f"{item_field}.required"}
            )
        normalised: Dict[str, Any] = {
            "key": key,
            "label": _label(item.get("label"), f"{item_field}.label"),
            "type": field_type,
            "required": required,
        }
        if field_type in {
            InputFieldType.SELECT.value,
            InputFieldType.MULTI_SELECT.value,
        }:
            normalised["options"] = _options(
                item.get("options"), f"{item_field}.options"
            )
        elif item.get("options") is not None:
            raise ValidationError(
                "options are only allowed for SELECT and MULTI_SELECT fields",
                {"field": f"{item_field}.options"},
            )
        if field_type == InputFieldType.PARTICIPANT_REF.value:
            if scope != ParticipantScope.APPLICANT.value:
                raise ValidationError(
                    "PARTICIPANT_REF fields are only allowed on APPLICANT events",
                    {"field": f"{item_field}.type"},
                )
            normalised["refAllowedStatuses"] = _status_list(
                item.get("refAllowedStatuses"), f"{item_field}.refAllowedStatuses"
            )
        elif item.get("refAllowedStatuses") is not None:
            raise ValidationError(
                "refAllowedStatuses is only allowed on PARTICIPANT_REF fields",
                {"field": f"{item_field}.refAllowedStatuses"},
            )
        if field_type == InputFieldType.TEXT.value:
            max_length = item.get("maxLength", DEFAULT_TEXT_MAX_LENGTH)
            if (
                isinstance(max_length, bool)
                or not isinstance(max_length, int)
                or not 1 <= max_length <= MAX_TEXT_MAX_LENGTH
            ):
                raise ValidationError(
                    f"maxLength must be an integer between 1 and {MAX_TEXT_MAX_LENGTH}",
                    {"field": f"{item_field}.maxLength", "value": max_length},
                )
            normalised["maxLength"] = max_length
        elif item.get("maxLength") is not None:
            raise ValidationError(
                "maxLength is only allowed on TEXT fields",
                {"field": f"{item_field}.maxLength"},
            )
        fields.append(normalised)
    return fields


def normalise_activity_extensions(
    activity: Dict[str, Any], scope: str, index: int
) -> Dict[str, Any]:
    """Validate and return the extension fields of one activity (absent -> None)."""
    prefix = f"activities[{index}]"
    effect = activity.get("effect")
    if effect is not None and effect not in ALL_EFFECTS:
        raise ValidationError(
            "effect is not supported",
            {
                "field": f"{prefix}.effect",
                "value": effect,
                "allowed": sorted(ALL_EFFECTS),
            },
        )
    if effect == ActivityEffect.NONE.value:
        effect = None
    if effect in APPLICANT_ONLY_EFFECTS and scope != ParticipantScope.APPLICANT.value:
        raise ValidationError(
            f"effect {effect} is only allowed on APPLICANT events",
            {"field": f"{prefix}.effect", "value": effect},
        )

    decision_options = None
    if effect == ActivityEffect.SET_STATUS.value:
        decision_options = _decision_options(activity.get("decisionOptions"), prefix)
    elif activity.get("decisionOptions") is not None:
        raise ValidationError(
            "decisionOptions are only allowed on SET_STATUS activities",
            {"field": f"{prefix}.decisionOptions"},
        )

    eligible = None
    if activity.get("eligibleStatuses") is not None:
        if scope != ParticipantScope.APPLICANT.value:
            raise ValidationError(
                "eligibleStatuses are only allowed on APPLICANT events",
                {"field": f"{prefix}.eligibleStatuses"},
            )
        eligible = _status_list(
            activity.get("eligibleStatuses"), f"{prefix}.eligibleStatuses"
        )

    input_fields = None
    if activity.get("inputFields") is not None:
        input_fields = _input_fields(activity.get("inputFields"), prefix, scope)
    elif effect == ActivityEffect.CAPTURE_INPUT.value:
        raise ValidationError(
            "CAPTURE_INPUT activities need inputFields",
            {"field": f"{prefix}.inputFields"},
        )

    opens_on = event_schedule.optional_date(activity, "opensOn")
    closes_on = event_schedule.optional_date(activity, "closesOn")
    event_schedule.validate_range(opens_on, closes_on, "opensOn", "closesOn")

    rule_id = activity.get("notifyOnRecordRuleId")
    if rule_id is not None and (not isinstance(rule_id, str) or not rule_id.strip()):
        raise ValidationError(
            "notifyOnRecordRuleId must be a non-empty string",
            {"field": f"{prefix}.notifyOnRecordRuleId"},
        )

    return {
        "effect": effect,
        "decisionOptions": decision_options,
        "eligibleStatuses": eligible,
        "inputFields": input_fields,
        "opensOn": opens_on,
        "closesOn": closes_on,
        "notifyOnRecordRuleId": rule_id.strip() if isinstance(rule_id, str) else None,
        "payment": event_payments.normalise_payment(
            activity,
            effect=effect,
            scope=scope,
            eligible=eligible,
            input_fields=input_fields,
            prefix=prefix,
        ),
    }


def validate_scope(value: Any) -> str:
    if value is None:
        return ParticipantScope.TOUR_RIDER.value
    if value not in SCOPES:
        raise ValidationError(
            "participantScope must be TOUR_RIDER or APPLICANT",
            {"field": "participantScope", "value": value, "allowed": sorted(SCOPES)},
        )
    return value


def validate_definition_rules(definition: Dict[str, Any]) -> None:
    """Cross-field rules for a complete (merged) event definition dict."""
    scope = scope_of(definition)
    activities = definition.get("activities") or []
    start, end = definition.get("startDate"), definition.get("endDate")
    event_schedule.validate_range(start, end)
    for index, activity in enumerate(activities):
        event_schedule.validate_inside(
            activity.get("opensOn"),
            activity.get("closesOn"),
            start,
            end,
            f"activities[{index}] window",
            "event dates",
        )

    if scope != ParticipantScope.APPLICANT.value:
        return

    if definition.get("registrationEnabled") is True:
        raise ValidationError(
            "registrationEnabled must be false on APPLICANT events (every applicant takes part)",
            {"field": "registrationEnabled"},
        )
    if definition.get("defaultAllowedTypeCodes"):
        raise ValidationError(
            "APPLICANT events do not use ID types; defaultAllowedTypeCodes must be empty",
            {"field": "defaultAllowedTypeCodes"},
        )
    creators = []
    for index, activity in enumerate(activities):
        if activity.get("allowedTypeCodes"):
            raise ValidationError(
                "APPLICANT events do not use ID types; allowedTypeCodes must be empty",
                {"field": f"activities[{index}].allowedTypeCodes"},
            )
        if activity.get("effect") == ActivityEffect.CREATE_PARTICIPANT.value:
            creators.append((index, activity))
    if len(creators) > 1:
        raise ValidationError(
            "An APPLICANT event may have only one CREATE_PARTICIPANT activity",
            {"field": "activities"},
        )
    if creators:
        index, creator = creators[0]
        lowest = min(int(item.get("sequenceNo", 0)) for item in activities)
        if int(creator.get("sequenceNo", 0)) != lowest:
            raise ValidationError(
                "The CREATE_PARTICIPANT activity must be the first activity",
                {"field": f"activities[{index}].sequenceNo"},
            )
        if creator.get("prerequisiteActivityIds"):
            raise ValidationError(
                "The CREATE_PARTICIPANT activity cannot have prerequisites",
                {"field": f"activities[{index}].prerequisiteActivityIds"},
            )


# ---------------------------------------------------------------------------
# Occurrence override extensions
# ---------------------------------------------------------------------------


def validate_disabled_input_options(
    value: Any, activity: Dict[str, Any]
) -> Optional[Dict[str, List[str]]]:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValidationError(
            "disabledInputOptions must be an object", {"field": "disabledInputOptions"}
        )
    fields = {item.get("key"): item for item in activity.get("inputFields") or []}
    result: Dict[str, List[str]] = {}
    for key, options in value.items():
        field = fields.get(key)
        if not field or not field.get("options"):
            raise ValidationError(
                f"{key} is not a SELECT or MULTI_SELECT input field of this activity",
                {"field": f"disabledInputOptions.{key}"},
            )
        known = {option.get("value") for option in field["options"]}
        if not isinstance(options, list) or any(
            option not in known for option in options
        ):
            raise ValidationError(
                f"disabledInputOptions.{key} must list option values of that field",
                {"field": f"disabledInputOptions.{key}", "allowed": sorted(known)},
            )
        if options:
            result[key] = list(dict.fromkeys(options))
    return result or None


def enabled_input_options(
    activity: Dict[str, Any], override: Optional[Dict[str, Any]]
) -> Dict[str, List[str]]:
    disabled = (override or {}).get("disabledInputOptions") or {}
    result = {}
    for field in activity.get("inputFields") or []:
        if field.get("options"):
            off = set(disabled.get(field.get("key")) or [])
            result[field["key"]] = [
                option["value"]
                for option in field["options"]
                if option["value"] not in off
            ]
    return result


# ---------------------------------------------------------------------------
# Record-time input validation
# ---------------------------------------------------------------------------


def validate_inputs(
    activity: Dict[str, Any],
    override: Optional[Dict[str, Any]],
    inputs: Any,
) -> Dict[str, Any]:
    """Validate record ``inputs`` against the activity's ``inputFields``.

    PARTICIPANT_REF values are checked for shape only; the caller checks that the
    referenced participant exists and is eligible.
    """
    fields = activity.get("inputFields") or []
    if inputs is None:
        inputs = {}
    if not isinstance(inputs, dict):
        raise InputError(
            "INVALID_INPUT", "inputs must be an object", {"field": "inputs"}
        )
    if not fields:
        if inputs:
            raise InputError(
                "INVALID_INPUT",
                "This activity does not accept inputs",
                {"field": "inputs"},
            )
        return {}
    by_key = {item["key"]: item for item in fields}
    unknown = sorted(set(inputs) - set(by_key))
    if unknown:
        raise InputError(
            "INVALID_INPUT",
            f"Unknown input field(s): {', '.join(unknown)}",
            {"field": f"inputs.{unknown[0]}", "allowed": sorted(by_key)},
        )
    enabled = enabled_input_options(activity, override)
    result: Dict[str, Any] = {}
    for key, field in by_key.items():
        value = inputs.get(key)
        path = f"inputs.{key}"
        if value is None or value == "" or value == []:
            if field.get("required"):
                raise InputError(
                    "INVALID_INPUT", f"{field['label']} is required", {"field": path}
                )
            continue
        field_type = field.get("type")
        if field_type == InputFieldType.TEXT.value:
            if not isinstance(value, str):
                raise InputError(
                    "INVALID_INPUT", f"{field['label']} must be text", {"field": path}
                )
            value = value.strip()
            if len(value) > int(field.get("maxLength") or DEFAULT_TEXT_MAX_LENGTH):
                raise InputError(
                    "INVALID_INPUT", f"{field['label']} is too long", {"field": path}
                )
        elif field_type == InputFieldType.BOOLEAN.value:
            if not isinstance(value, bool):
                raise InputError(
                    "INVALID_INPUT",
                    f"{field['label']} must be true or false",
                    {"field": path},
                )
        elif field_type == InputFieldType.SELECT.value:
            if value not in enabled.get(key, []):
                raise InputError(
                    "INVALID_INPUT",
                    f"{field['label']} must be one of the available options",
                    {"field": path, "allowed": enabled.get(key, [])},
                )
        elif field_type == InputFieldType.MULTI_SELECT.value:
            if not isinstance(value, list) or any(
                item not in enabled.get(key, []) for item in value
            ):
                raise InputError(
                    "INVALID_INPUT",
                    f"{field['label']} must list available options",
                    {"field": path, "allowed": enabled.get(key, [])},
                )
            value = list(dict.fromkeys(value))
        elif field_type == InputFieldType.PARTICIPANT_REF.value:
            if not isinstance(value, str) or not PARTICIPANT_ID_PATTERN.match(
                value.strip().upper()
            ):
                raise InputError(
                    "INVALID_INPUT",
                    f"{field['label']} must be a pre-registration ID such as P12",
                    {"field": path},
                )
            value = value.strip().upper()
        result[key] = value
    return result


def participant_ref_values(
    activity: Dict[str, Any], inputs: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """The PARTICIPANT_REF fields present in validated inputs."""
    refs = []
    for field in activity.get("inputFields") or []:
        if field.get("type") == InputFieldType.PARTICIPANT_REF.value and inputs.get(
            field["key"]
        ):
            refs.append(
                {
                    "key": field["key"],
                    "label": field.get("label"),
                    "value": inputs[field["key"]],
                    "refAllowedStatuses": field.get("refAllowedStatuses") or [],
                }
            )
    return refs
