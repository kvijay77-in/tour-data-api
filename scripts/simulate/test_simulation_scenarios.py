"""Focused tests for simulation scenario contracts and helper utilities."""

from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import os
import random
import sys

import pytest
import yaml
from botocore.exceptions import ClientError

SIMULATE_DIR = Path(__file__).resolve().parent
SCENARIO_DIR = SIMULATE_DIR / "scenarios"
# The scripts import their sibling modules by name, as when they are run.
sys.path.insert(0, str(SIMULATE_DIR))
# The payment layer creates a boto3 resource on import; no test calls AWS.
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

# pylint: disable=wrong-import-position
import sim_common
import event_data
import events_common
import generate_data
import personal_code
import tour_data
import tour_payments
import tour_registration
from foundation import bank_csv, bank_matching  # found through tour_payments
from foundation.defaults import BANK_CSV_FORMAT_DEFAULT, SETTINGS_DEFAULTS


def _load_yaml(path):
    with open(path, encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def test_tot_2026_uses_explicit_tour_data_scenario_type():
    config = _load_yaml(SCENARIO_DIR / "tot_2026.yaml")

    assert sim_common.get_scenario_type(config) == sim_common.SCENARIO_TYPE_TOUR_DATA
    assert sim_common.get_scenario_mode(config) == sim_common.SCENARIO_MODE_CREATE
    tour_data.validate_tour_data_scenario(config)


def test_personal_code_uses_standard_target_selection_payload_structure():
    config = _load_yaml(SCENARIO_DIR / "personal_code.yaml")

    assert (
        sim_common.get_scenario_type(config) == sim_common.SCENARIO_TYPE_PERSONAL_CODE
    )
    assert sim_common.get_scenario_mode(config) == sim_common.SCENARIO_MODE_UPDATE
    assert sim_common.resolve_selection_limit(
        config["selection"]["limit"], config
    ) == len(config["payload"]["personal_codes"])
    personal_code.validate_personal_code_scenario(config)


def test_selection_filter_requires_supported_filter_type():
    with pytest.raises(ValueError, match="selection.filter.type"):
        sim_common.resolve_selection_filter(
            {"type": "contains", "attribute": "personalCode"}
        )


def test_build_table_name_supports_shared_and_tour_scoped_tables():
    assert sim_common.build_table_name("dev", "RiderProfile") == "dev-RiderProfile"
    assert sim_common.build_table_name("dev", "CheckIn", tour_id="TOT-2026") == (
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

    item = events_common.build_event_definition_item(event, 0)
    occurrence, _ = events_common.build_occurrence_item(
        "EVT-REG",
        {"day_offset": 0, "seq": 1, "self_service_allowed": True},
        date.today(),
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
    stage = tour_data._build_stage(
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
    ride = tour_data._ride_to_dynamodb(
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
    id_config = tour_registration.resolve_id_sequence(None, config.get("id_sequence"))
    return tour_registration.build_tour_registration_data(
        config,
        _registration_profiles(80),
        list(existing),
        id_config,
        date(2026, 3, 10),
        random.Random(7),
    )


def test_existing_scenarios_still_validate():
    for name in ("event_day0_registration.yaml", "event_baggage_handling.yaml"):
        event_data.validate_event_data_scenario(_load_yaml(SCENARIO_DIR / name))
    tour_registration.validate_tour_registration_scenario(_registration_config())


def test_event_items_carry_dates():
    config = _load_yaml(SCENARIO_DIR / "event_day0_registration.yaml")
    anchor = date(2026, 3, 10)
    item = events_common.build_event_definition_item(config["events"][0], 1, anchor)
    occurrence, _ = events_common.build_occurrence_item(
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
        tour_registration.validate_tour_registration_scenario(config)
    config = _registration_config()
    config["id_sequence"]["RIDER"]["prefix"] = "P"
    with pytest.raises(ValueError, match="prefixes"):
        tour_registration.validate_tour_registration_scenario(config)


# ----------------------------------------------------------------------------
# Tour registration: payments
# ----------------------------------------------------------------------------

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(name="table_env", autouse=True)
def _table_env(monkeypatch):
    """Restore the table names that building payment data sets."""
    for name in ("STACK_NAME", "PAYMENT_LOOKUP_TABLE", "PAYMENT_RECONCILIATION_TABLE"):
        monkeypatch.setenv(name, "unset")


def _build_payments():
    config = _registration_config()
    data = _build_registration(config)
    payments = tour_payments.build_tour_payment_data(
        config,
        data,
        SETTINGS_DEFAULTS,
        date(2026, 3, 10),
        random.Random(7),
        now=NOW,
    )
    return config, data, payments


def _activity_of(data, activity_id):
    return next(
        a for a in data["event"]["activities"] if a["activityId"] == activity_id
    )


def _lookups(payments, prefix):
    return {
        item["refKey"]: item
        for item in payments["lookups"]
        if item["refKey"].startswith(prefix)
    }


def test_payment_on_a_set_status_activity_is_rejected():
    config = _registration_config()
    config["event"]["activities"][1]["payment"] = {
        "amount_paise": 1000,
        "description": "Confirmation",
    }
    with pytest.raises(ValueError, match="not allowed on SET_STATUS"):
        tour_registration.validate_tour_registration_scenario(config)


@pytest.mark.parametrize(
    "section, key, value, message",
    [
        ("fee_payment_mix", "UPI", 1, "fee_payment_mix must add up to 25"),
        ("confirmed_mix", "NOT_STARTED", 30, "confirmed_mix exceeds"),
        ("refunds", "gateway_full", 30, "UPI fee payments"),
        ("refunds", "outside_gateway", 9, "offline payments"),
    ],
)
def test_wrong_payment_mix_is_rejected(section, key, value, message):
    config = _registration_config()
    config["payments"][section][key] = value
    with pytest.raises(ValueError, match=message):
        tour_registration.validate_tour_registration_scenario(config)


def test_payment_activities_need_a_payments_section():
    config = _registration_config()
    del config["payments"]
    with pytest.raises(ValueError, match="payments section is required"):
        tour_registration.validate_tour_registration_scenario(config)


def test_every_fee_paid_applicant_has_a_paid_fee_order():
    _, data, payments = _build_payments()
    orders = {o["orderId"]: o for o in payments["orders"]}
    fee = _activity_of(data, "ACT-003")
    fee_records = {
        r["riderId"]: r for r in data["records"] if r["activityId"] == "ACT-003"
    }
    paid = [
        a for a in data["applicants"] if a["status"] in {"TOUR_FEE_PAID", "REGISTERED"}
    ]
    assert set(fee_records) == {a["preRegistrationId"] for a in paid}
    for applicant in paid:
        record = fee_records[applicant["preRegistrationId"]]
        order = orders[record["paymentOrderId"]]
        assert order["status"] == "PAID"
        assert order["amountPaise"] == fee["payment"]["amountPaise"]
        assert order["participantId"] == applicant["preRegistrationId"]
        assert record["method"] in {"PAYMENT", "MANUAL"}
        (entry,) = [
            e
            for e in applicant["statusHistory"]
            if e.get("recordId") == record["recordId"]
        ]
        assert entry["source"] == record["method"]
    assert [r["method"] for r in fee_records.values()].count("MANUAL") == 6


def test_addons_are_separate_paid_or_opted_out_records():
    _, data, payments = _build_payments()
    orders = {o["orderId"]: o for o in payments["orders"]}
    for activity_id, paid, opted_out in (("ACT-004", 3, 2), ("ACT-008", 2, 1)):
        records = [r for r in data["records"] if r["activityId"] == activity_id]
        completed = [r for r in records if r["outcome"] == "COMPLETED"]
        assert (len(completed), len(records) - len(completed)) == (paid, opted_out)
        assert {orders[r["paymentOrderId"]]["status"] for r in completed} == {"PAID"}
        assert not [
            r for r in records if r["outcome"] == "OPTED_OUT" and "paymentOrderId" in r
        ]
    event = data["event"]
    assert event["paymentLockedActivityIds"] == ["ACT-003", "ACT-004", "ACT-008"]
    assert event["paymentLockedAt"]
    assert data["tour_update"]["paymentsEnabled"] is True


def test_order_totals_guards_and_attempt_order():
    _, _, payments = _build_payments()
    attempts = {}
    for attempt in payments["attempts"]:
        attempts.setdefault(attempt["orderId"], []).append(attempt)
    for order in payments["orders"]:
        own = sorted(attempts.get(order["orderId"], []), key=lambda a: a["sk"])
        successes = [a for a in own if a["attemptStatus"] == "SUCCESS"]
        assert order["paidPaise"] == sum(a["amountPaise"] for a in successes)
        if order["status"] == "PAID":
            assert order["paidAttemptId"] == own[-1]["attemptId"]
        if order.get("flags") == ["DUPLICATE"]:
            assert order["paidPaise"] == 2 * order["amountPaise"]
    guarded = [g["ownerOrderId"] for g in payments["guards"]]
    assert sorted(guarded) == sorted(
        o["orderId"] for o in payments["orders"] if o["purpose"] == "ACTIVITY"
    )
    assert len({g["orderId"] for g in payments["guards"]}) == len(guarded)


def test_confirmed_and_request_mixes():
    config, data, payments = _build_payments()
    confirmed = {
        a["preRegistrationId"] for a in data["applicants"] if a["status"] == "CONFIRMED"
    }
    unpaid = [o for o in payments["orders"] if o["participantId"] in confirmed]
    attempts = {a["orderId"]: a for a in payments["attempts"]}
    assert sorted(
        (o["status"], attempts[o["orderId"]]["attemptStatus"]) for o in unpaid
    ) == [
        ("IN_PROGRESS", "PENDING"),
        ("IN_PROGRESS", "PENDING"),
        ("OPEN", "FAILED"),
        ("OPEN", "FAILED"),
        ("OPEN", "UNKNOWN"),
    ]
    requests = [o for o in payments["orders"] if o["purpose"] == "REQUEST"]
    statuses = [o["status"] for o in requests]
    for status, count in config["payments"]["requests"][0]["outcome_mix"].items():
        assert statuses.count(status) == count
    assert {o["participantType"] for o in requests} <= {"APPLICANT", "TOUR_RIDER"}
    expiry = _lookups(payments, "WATCH#EXPIRY#")
    assert {item["orderId"] for item in expiry.values()} == {
        o["orderId"] for o in requests if o["status"] == "OPEN"
    }


def test_pending_attempts_are_watched_and_known_to_the_mock():
    _, _, payments = _build_payments()
    mock = {entry["key"]: entry["record"] for entry in payments["mock_records"]}
    watches = _lookups(payments, "WATCH#ATTEMPT#")
    pending = [a for a in payments["attempts"] if a["attemptStatus"] == "PENDING"]
    assert len(watches) == len(pending) == 2
    for attempt in pending:
        watch = watches[f"WATCH#ATTEMPT#{attempt['attemptId']}"]
        assert watch["createdAt"] == attempt["createdAt"]
        assert mock[f"MOCK#{attempt['providerOrderRef']}"]["status"] == "SUCCESS"
    for attempt in payments["attempts"]:
        if attempt["channel"] == "UPI_INTENT":
            ref = attempt["providerOrderRef"]
            assert f"MOCK#{ref}" in mock
            assert f"PORDER#mock#{ref}" in _lookups(payments, "PORDER#")


def test_shared_items_are_marked_for_cleaning():
    _, _, payments = _build_payments()
    shared = payments["lookups"] + tour_payments.reconciliation_items(payments)
    shared += [entry["record"] for entry in payments["mock_records"]]
    assert {(item["tourId"], item["source"]) for item in shared} == {
        ("TOT-2027", "SIMULATION")
    }


def test_refunds_stay_within_the_paid_amount():
    _, _, payments = _build_payments()
    orders = {o["orderId"]: o for o in payments["orders"]}
    attempts = {a["attemptId"]: a for a in payments["attempts"]}
    refunds = payments["refunds"]
    assert sorted((r["mode"], r["refundStatus"]) for r in refunds) == [
        ("GATEWAY", "FAILED"),
        ("GATEWAY", "SUCCESS"),
        ("GATEWAY", "SUCCESS"),
        ("OUTSIDE_GATEWAY", "SUCCESS"),
    ]
    for refund in refunds:
        order = orders[refund["orderId"]]
        assert 0 < refund["amountPaise"] <= attempts[refund["attemptId"]]["amountPaise"]
        assert order["refundedPaise"] <= order["paidPaise"]
        expected = refund["amountPaise"] if refund["refundStatus"] == "SUCCESS" else 0
        assert order["refundedPaise"] == expected
    kinds = sorted(item["type"] for item in payments["exceptions"])
    assert kinds == [
        "DUPLICATE_PAYMENT",
        "LATE_COMPLETION",
        "REFUND_FAILED",
        "UNKNOWN_ATTEMPT",
    ]


def test_old_successes_are_settled_and_recent_ones_left_to_the_job():
    _, _, payments = _build_payments()
    waiting = {item["attemptId"] for item in _lookups(payments, "SETTLEWAIT#").values()}
    settled = {a["attemptId"] for a in payments["attempts"] if a.get("settlementId")}
    online = {
        a["attemptId"]
        for a in payments["attempts"]
        if a["channel"] == "UPI_INTENT" and a["attemptStatus"] == "SUCCESS"
    }
    assert settled and waiting
    assert settled | waiting == online and not settled & waiting
    lines = [s for s in payments["settlements"] if s["sk"].startswith("LINE#")]
    assert {line["attemptId"] for line in lines} == settled
    for meta in (s for s in payments["settlements"] if s["sk"] == "META"):
        own = [line for line in lines if line["pk"] == meta["pk"]]
        assert meta["netPaise"] == sum(line["netPaise"] for line in own)
        assert meta["grossPaise"] - meta["feesPaise"] - meta["taxPaise"] == (
            meta["netPaise"]
        )


def test_bank_csv_is_read_and_matched_by_the_platform(tmp_path):
    _, _, payments = _build_payments()
    path = tmp_path / "statement.csv"
    tour_payments.write_bank_csv(payments["bank_rows"], str(path))

    parsed = bank_csv.parse(path.read_bytes(), BANK_CSV_FORMAT_DEFAULT)
    assert not parsed.errors
    settlements = [s for s in payments["settlements"] if s["sk"] == "META"]
    credit_lines = [row["description"] for row in parsed.rows if row["creditPaise"]]
    for settlement in settlements:
        assert any(settlement["utr"] in text for text in credit_lines)

    candidates = [
        {
            "type": "SETTLEMENT",
            "id": s["settlementId"],
            "amountPaise": s["netPaise"],
            "date": s["date"],
            "references": [s["utr"], s["providerRef"], s["settlementId"]],
            "claimed": False,
        }
        for s in settlements
    ] + [
        {
            "type": item["type"],
            "id": item["targetId"],
            "amountPaise": item["amountPaise"],
            "date": item["date"],
            "references": [item["reference"]],
            "claimed": False,
        }
        for item in payments["expected"]
    ]
    bank_matching.match(parsed.rows, candidates)
    statuses = [row["matchStatus"] for row in parsed.rows]
    assert statuses.count("MATCHED") == len(candidates)
    assert statuses.count("UNMATCHED") == 3


class _ReadOnlyDynamo:
    """Answers the guard's two reads; anything else fails the test."""

    def __init__(self, mode):
        self.item = {"config": {"mode": mode}} if mode else None
        self.tables = []

    def Table(self, name):  # pylint: disable=invalid-name
        self.tables.append(name)
        response = {"Item": self.item} if self.item else {}
        return SimpleNamespace(get_item=lambda **_: response, load=lambda: None)


@pytest.mark.parametrize(
    "stack_name, mode, message",
    [
        ("dev", "SANDBOX", "SANDBOX mode"),
        ("dev", None, "make seed-app-config"),
        ("prod", "MOCK", "never written to prod"),
    ],
)
@pytest.mark.parametrize("flags", [{}, {"dry_run": True}, {"clean_only": True}])
def test_guard_stops_the_run_before_any_write(
    monkeypatch, caplog, tmp_path, stack_name, mode, message, flags
):
    fake = _ReadOnlyDynamo(mode)
    monkeypatch.setattr(
        tour_registration, "create_dynamodb_session", lambda region: (None, fake)
    )
    args = SimpleNamespace(
        **{
            "dry_run": False,
            "clean": False,
            "clean_only": False,
            "output_dir": str(tmp_path),
            **flags,
        }
    )
    with pytest.raises(SystemExit) as stop:
        tour_registration.run_tour_registration_scenario(
            args, _registration_config(), stack_name, None, 42
        )
    assert stop.value.code == 1
    assert message in caplog.text
    assert not list(tmp_path.iterdir())


def test_guard_needs_the_payment_table_and_returns_the_settings():
    config = _registration_config()
    settings = tour_payments.require_mock_stack(config, "dev", _ReadOnlyDynamo("MOCK"))
    assert settings["mode"] == "MOCK"
    assert settings["pollLimitHours"] == SETTINGS_DEFAULTS["pollLimitHours"]

    fake = _ReadOnlyDynamo("MOCK")
    reads = fake.Table

    def missing(name):
        table = reads(name)
        if "-Payment-" in name:

            def load():
                raise ClientError(
                    {"Error": {"Code": "ResourceNotFoundException"}}, "DescribeTable"
                )

            table.load = load
        return table

    fake.Table = missing
    with pytest.raises(tour_payments.PaymentGuardError, match="re-provision"):
        tour_payments.require_mock_stack(config, "dev", fake)


# ----------------------------------------------------------------------------
# --clean-only never loads, and --dry-run never deletes
# ----------------------------------------------------------------------------


def _clean_only_args():
    return SimpleNamespace(
        dry_run=False,
        clean=False,
        clean_only=True,
        include_in_progress=False,
        in_progress_only=False,
    )


def test_dry_run_with_clean_only_is_rejected(monkeypatch, capsys):
    scenario = str(SCENARIO_DIR / "tour_registration.yaml")
    monkeypatch.setattr(
        sys,
        "argv",
        ["generate_data.py", "--scenario", scenario, "--dry-run", "--clean-only"],
    )
    monkeypatch.setattr(
        generate_data,
        "run_tour_registration_scenario",
        lambda *_: pytest.fail("the scenario must not run"),
    )
    with pytest.raises(SystemExit) as stop:
        generate_data.main()
    assert stop.value.code == 2
    assert "--dry-run cannot be combined with --clean-only" in capsys.readouterr().err


def test_event_data_clean_only_cleans_the_events_and_loads_nothing(monkeypatch):
    cleaned = []
    monkeypatch.setattr(
        event_data, "create_dynamodb_session", lambda region: (None, None)
    )
    monkeypatch.setattr(event_data, "fetch_tour", lambda *_: {"name": "Tour"})
    monkeypatch.setattr(
        event_data, "clean_event_data", lambda *args: cleaned.append(args[1:])
    )
    for name in ("fetch_tour_riders", "load_to_dynamodb"):
        monkeypatch.setattr(
            event_data, name, lambda *_, **__: pytest.fail("nothing is loaded")
        )
    config = _load_yaml(SCENARIO_DIR / "event_baggage_handling.yaml")

    event_data.run_event_data_scenario(_clean_only_args(), config, "dev", None, 42)

    event_ids = [event["event_id"] for event in config["events"]]
    assert cleaned == [("dev", config["tour"]["tour_id"], event_ids)]


def test_personal_code_clean_only_stops_without_touching_data(monkeypatch, caplog):
    monkeypatch.setattr(
        personal_code,
        "create_dynamodb_session",
        lambda region: pytest.fail("no data is read or written"),
    )
    config = _load_yaml(SCENARIO_DIR / "personal_code.yaml")

    with pytest.raises(SystemExit) as stop:
        personal_code.run_personal_code_scenario(
            _clean_only_args(), config, "dev", None, 42
        )
    assert stop.value.code == 1
    assert "nothing to clean" in caplog.text
