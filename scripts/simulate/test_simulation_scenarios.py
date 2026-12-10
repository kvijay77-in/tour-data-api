"""Focused tests for simulation scenario contracts and helper utilities."""

from pathlib import Path
import importlib.util

import pytest
import yaml

SIMULATE_DIR = Path(__file__).resolve().parent
MODULE_PATH = SIMULATE_DIR / "generate_data.py"
SCENARIO_DIR = SIMULATE_DIR / "scenarios"


def _load_module():
    spec = importlib.util.spec_from_file_location("generate_data", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _load_yaml(path):
    with open(path, encoding="utf-8") as handle:
        return yaml.safe_load(handle)


generate_data = _load_module()


def test_tot_2026_uses_explicit_tour_data_scenario_type():
    config = _load_yaml(SCENARIO_DIR / "tot_2026.yaml")

    assert (
        generate_data.get_scenario_type(config) == generate_data.SCENARIO_TYPE_TOUR_DATA
    )
    assert generate_data.get_scenario_mode(config) == generate_data.SCENARIO_MODE_CREATE
    generate_data.validate_tour_data_scenario(config)


def test_personal_code_uses_standard_target_selection_payload_structure():
    config = _load_yaml(SCENARIO_DIR / "personal_code.yaml")

    assert (
        generate_data.get_scenario_type(config)
        == generate_data.SCENARIO_TYPE_PERSONAL_CODE
    )
    assert generate_data.get_scenario_mode(config) == generate_data.SCENARIO_MODE_UPDATE
    assert generate_data.resolve_selection_limit(
        config["selection"]["limit"], config
    ) == len(config["payload"]["personal_codes"])
    generate_data.validate_personal_code_scenario(config)


def test_selection_filter_requires_supported_filter_type():
    with pytest.raises(ValueError, match="selection.filter.type"):
        generate_data.resolve_selection_filter(
            {"type": "contains", "attribute": "personalCode"}
        )


def test_build_table_name_supports_shared_and_tour_scoped_tables():
    assert generate_data.build_table_name("dev", "RiderProfile") == "dev-RiderProfile"
    assert generate_data.build_table_name("dev", "CheckIn", tour_id="TOT-2026") == (
        "dev-CheckIn-TOT-2026"
    )


def test_event_simulation_emits_registration_and_self_service_fields():
    event = {
        "event_id": "EVT-REG",
        "event_name": "Registration",
        "event_type": "SINGLE",
        "location": "Venue",
        "sequence_enforced": True,
        "default_allowed_type_codes": ["1"],
        "registration_enabled": True,
        "self_service_allowed": True,
        "activities": [
            {
                "activity_id": "ACT-001",
                "name": "Register",
                "sequence_no": 0,
                "self_service_allowed": False,
            }
        ],
    }

    item = generate_data.build_event_definition_item(event, 0)
    occurrence, _ = generate_data.build_occurrence_item(
        "EVT-REG",
        {"day_offset": 0, "seq": 1, "self_service_allowed": True},
        generate_data.date.today(),
        False,
    )

    assert item["registrationEnabled"] is True
    assert item["selfServiceAllowed"] is True
    assert item["activities"][0]["selfServiceAllowed"] is False
    assert occurrence["selfServiceAllowed"] is True
    assert "allowSelfService" not in item
    assert "selfServiceEnabled" not in occurrence


def test_ride_simulation_emits_tour_ride_and_stage_policy_fields():
    # These private helpers hold the DynamoDB attribute mapping under test, so
    # they are exercised directly (scoped to this test only).
    # pylint: disable=protected-access
    stage = generate_data._build_stage(
        {
            "type": "START",
            "name": "Start",
            "self_check_in_allowed": True,
            "self_not_riding_allowed": False,
        },
        0,
        "2026-02-10",
        "08:00",
        "PLANNED",
    )
    ride = generate_data._ride_to_dynamodb(
        {
            "ride_id": "RIDE001",
            "date": "2026-02-10",
            "ride_no": 1,
            "name": "Ride",
            "start_location": "A",
            "finish_location": "B",
            "total_distance": 20,
            "flag_off_time": "08:00",
            "open_time": "07:30",
            "close_time": "10:00",
            "status": "PLANNED",
            "stages": [stage],
            "created_at": "2026-02-01T00:00:00Z",
            "updated_at": "2026-02-01T00:00:00Z",
            "self_check_in_allowed": True,
            "self_quit_riding_allowed": False,
        }
    )
    tour_config = _load_yaml(SCENARIO_DIR / "tot_2026.yaml")["tour"]

    assert tour_config["self_quit_riding_allowed"] is False
    assert ride["selfCheckInAllowed"] is True
    assert ride["selfQuitRidingAllowed"] is False
    assert ride["stages"][0]["selfCheckInAllowed"] is True
    assert ride["stages"][0]["selfNotRidingAllowed"] is False


def _registration_config():
    return _load_yaml(SCENARIO_DIR / "tour_registration.yaml")


def _registration_profiles(count, without_code=5):
    return [
        {
            "profileId": f"PROF-{index:03d}",
            "name": f"Rider {index}",
            **({} if index < without_code else {"personalCode": f"C{index:03d}"}),
        }
        for index in range(count)
    ]


def _build_registration(config=None, existing=("R1", "R2")):
    config = config or _registration_config()
    id_config = generate_data.resolve_id_sequence(None, config.get("id_sequence"))
    return generate_data.build_tour_registration_data(
        config,
        _registration_profiles(80),
        list(existing),
        id_config,
        generate_data.date(2026, 3, 10),
        generate_data.random.Random(7),
    )


def test_existing_scenarios_still_validate():
    for name in ("event_day0_registration.yaml", "event_baggage_handling.yaml"):
        generate_data.validate_event_data_scenario(_load_yaml(SCENARIO_DIR / name))
    generate_data.validate_tour_registration_scenario(_registration_config())


def test_event_items_carry_dates():
    config = _load_yaml(SCENARIO_DIR / "event_day0_registration.yaml")
    anchor = generate_data.date(2026, 3, 10)
    item = generate_data.build_event_definition_item(config["events"][0], 1, anchor)
    occurrence, _ = generate_data.build_occurrence_item(
        "EVT-DAY0", {"day_offset": 0, "end_day_offset": 2, "seq": 1}, anchor, False
    )
    assert (item["startDate"], item["endDate"]) == ("2026-03-10", "2026-03-10")
    assert item["participantScope"] == "TOUR_RIDER"
    assert (occurrence["startDate"], occurrence["endDate"]) == (
        "2026-03-10",
        "2026-03-12",
    )
    # Gate model: no occurrence-level self-service switch in the scenario any more.
    assert "self_service_allowed" not in config["events"][0]["occurrences"][0]


def test_registration_status_mix_adds_up_and_ids_follow_format():
    config = _registration_config()
    data = _build_registration(config)
    mix = config["applicants"]["status_mix"]
    counts = {}
    for applicant in data["applicants"]:
        counts[applicant["status"]] = counts.get(applicant["status"], 0) + 1
    assert counts == {status: count for status, count in mix.items() if count}
    assert [a["preRegistrationId"] for a in data["applicants"]][:3] == [
        "P1",
        "P2",
        "P3",
    ]
    # Rider IDs continue after the riders already in the tour.
    rider_ids = sorted(int(r["riderId"][1:]) for r in data["tour_riders"])
    assert rider_ids == list(range(3, 3 + mix["REGISTERED"]))
    assert data["tour_update"]["riderSeq"] == 2 + mix["REGISTERED"]
    assert data["tour_update"]["preRegistrationSeq"] == sum(mix.values())
    for rider in data["tour_riders"]:
        applicant = next(
            a for a in data["applicants"] if a.get("riderId") == rider["riderId"]
        )
        assert rider["preRegistrationId"] == applicant["preRegistrationId"]


def test_registration_roommates_reference_eligible_applicants():
    config = _registration_config()
    data = _build_registration(config)
    by_id = {a["preRegistrationId"]: a for a in data["applicants"]}
    refs = {
        pid: (a["activityInputs"].get("ACT-005") or {})
        .get("inputs", {})
        .get("roommate")
        for pid, a in by_id.items()
    }
    refs = {pid: ref for pid, ref in refs.items() if ref}
    roommates = config["applicants"]["roommates"]
    assert len(refs) == 2 * roommates["mutual_pairs"] + roommates["one_way"]
    mutual = sum(1 for pid, ref in refs.items() if refs.get(ref) == pid)
    assert mutual >= 2 * roommates["mutual_pairs"]
    for pid, ref in refs.items():
        assert ref != pid
        assert by_id[ref]["status"] in {"TOUR_FEE_PAID", "REGISTERED"}


def test_registration_records_and_links_are_consistent():
    data = _build_registration()
    record_types = {r["participantType"] for r in data["records"]}
    assert record_types == {"APPLICANT"}
    assert len({r["recordId"] for r in data["records"]}) == len(data["records"])
    gaps = [r for r in data["tour_riders"] if not r.get("qrCodeData")]
    assert len(gaps) == 3
    assert {row["preRegistrationId"] for row in data["rider_tours"]} == {
        a["preRegistrationId"] for a in data["applicants"]
    }
    assert data["event"]["participantScope"] == "APPLICANT"
    assert data["occurrence"]["status"] == "ACTIVE"
    assert data["tour_update"]["registrationOpen"] is True


def test_registration_scenario_validation_errors():
    config = _registration_config()
    config["applicants"]["roommates"] = {"mutual_pairs": 40, "one_way": 0}
    with pytest.raises(ValueError, match="roommates"):
        generate_data.validate_tour_registration_scenario(config)
    config = _registration_config()
    config["id_sequence"]["RIDER"]["prefix"] = "P"
    with pytest.raises(ValueError, match="prefixes"):
        generate_data.validate_tour_registration_scenario(config)
