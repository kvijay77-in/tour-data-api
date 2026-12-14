"""Gateway settlements: the daily fetch, line matching, missing successes and reads."""

# pylint: disable=unused-argument  # fixtures set up the world

import json
from datetime import datetime, timedelta

import boto3
import pytest

from foundation import lookup, settlements
from gateway.mock import state
from gateway.mock.adapter import Adapter

# pylint: disable-next=unused-import  # _world and _bridge are fixtures
from tests.test_payments_event_bridge import (
    _apply,
    _attempts,
    _bridge,
    _new_order,
)
from tests.test_payments_offline_requests import _handler

# pylint: disable-next=unused-import  # _world is the "world" fixture
from tests.test_payments_orders import (
    _call,
    _lookup,
    _provider,
    _set,
    _world,
)
from tests.test_payments_refunds import _refund, _stored

LIST = _handler("list_settlements")
GET = _handler("get_settlement")
BUCKET = "o-payments-data"
# 11:00 IST tomorrow: today's mock successes are settled then.
TOMORROW = state.now_utc().astimezone(settlements.IST).date() + timedelta(days=1)


class _Clock(datetime):
    hour_of_day = 11
    day = TOMORROW

    @classmethod
    def now(cls, tz=None):
        if tz != settlements.IST:
            return datetime.now(tz)
        return datetime(
            cls.day.year, cls.day.month, cls.day.day, cls.hour_of_day, tzinfo=tz
        )


@pytest.fixture(name="bank")
def _bank(bridge, monkeypatch):
    monkeypatch.setenv("PAYMENTS_DATA_BUCKET", BUCKET)
    boto3.client("s3").create_bucket(Bucket=BUCKET)
    monkeypatch.setattr(settlements, "_clients", {})
    monkeypatch.setattr(settlements, "datetime", _Clock)
    monkeypatch.setattr(_Clock, "hour_of_day", 11)
    return bridge


def _paid(world, **changes):
    """A paid order whose mock record the settlement of tomorrow includes."""
    order_id = _new_order(**changes)
    _provider(world, order_id)
    attempt = _attempts(world, order_id)[-1]
    ref = state.PAYMENT_PREFIX + attempt["providerOrderRef"]
    record = state.load(ref)
    now = state.now_utc()
    record.update(status="SUCCESS", succeedsAt=state.iso(now))
    state.save(ref, record, succeeds_at=now)
    event = Adapter().query_payment(attempt["providerOrderRef"])
    assert _apply(
        world,
        order_id,
        providerTxnRef=event.providerTxnRef,
        utr=event.utr,
        occurredAt=event.occurredAt,
    )
    return order_id


def _items(world, prefix):
    found = world.Table("o-reconciliation").scan()["Items"]
    return sorted(
        (item for item in found if item["pk"].startswith(prefix)),
        key=lambda item: (item["pk"], item["sk"]),
    )


def _cases(world):
    return sorted(item["type"] for item in _items(world, "EXCEPTION#"))


def _read(handler, path=None, query=None, groups="ADMINISTRATOR"):
    return _call(handler, "staff", path, query=query, groups=groups)


def test_a_payment_is_matched_with_the_mock_fees(bank):
    order_id = _paid(bank)

    assert settlements.run() is True

    status, data = _read(LIST)
    assert status == 200
    (entry,) = data["settlements"]
    assert entry["providerRef"] == f"mock_stl_{TOMORROW:%Y%m%d}"
    assert (entry["provider"], entry["date"]) == ("mock", TOMORROW.isoformat())
    assert (
        entry["grossPaise"],
        entry["feesPaise"],
        entry["taxPaise"],
        entry["netPaise"],
    ) == (150000, 3000, 540, 146460)
    assert entry["bankMatchStatus"] == "UNMATCHED" and len(entry["utr"]) == 12

    status, data = _read(GET, {"settlementId": entry["settlementId"]})
    (line,) = data["settlement"]["lines"]
    attempt = _attempts(bank, order_id)[0]
    assert (line["result"], line["orderId"], line["attemptId"]) == (
        "SETTLED",
        order_id,
        attempt["attemptId"],
    )
    assert (attempt["settlementId"], attempt["settlementStatus"]) == (
        entry["settlementId"],
        "SETTLED",
    )
    assert not _lookup(bank, "SETTLEWAIT#") and not _cases(bank)
    report = boto3.client("s3").get_object(
        Bucket=BUCKET, Key=f"settlement-reports/mock/{TOMORROW.isoformat()}.json"
    )
    assert json.load(report["Body"])[0]["netPaise"] == 146460


def test_it_runs_once_a_day_after_the_configured_hour(bank, monkeypatch):
    _paid(bank)
    monkeypatch.setattr(_Clock, "hour_of_day", 9)
    assert settlements.run() is False
    assert not _items(bank, "SETTLEMENT#")

    monkeypatch.setattr(_Clock, "hour_of_day", 10)
    assert settlements.run() is True
    stored = _items(bank, "SETTLEMENT#")
    assert settlements.run() is False

    # Read again the next day, it is not stored twice.
    monkeypatch.setattr(_Clock, "day", TOMORROW + timedelta(days=1))
    assert settlements.run() is True
    assert _items(bank, "SETTLEMENT#") == stored


def test_a_failed_fetch_is_tried_again(bank, monkeypatch):
    _paid(bank)

    def down(*_):
        raise TimeoutError()

    with monkeypatch.context() as patch:
        patch.setattr(Adapter, "fetch_settlements", down)
        with pytest.raises(RuntimeError):
            settlements.run()

    assert settlements.run() is True
    assert _items(bank, "SETTLEMENT#")


def test_a_different_amount_is_a_mismatch(bank):
    order_id = _paid(bank)
    attempt = _attempts(bank, order_id)[0]
    _set(bank, order_id, attempt["sk"], amountPaise=149999)

    settlements.run()

    assert _attempts(bank, order_id)[0]["settlementStatus"] == "AMOUNT_MISMATCH"
    assert _cases(bank) == ["SETTLEMENT_MISMATCH"]


def test_a_line_the_platform_does_not_know_is_raised(bank):
    _paid(bank)
    for item in _lookup(bank, "PTXN#"):
        bank.Table("o-lookup").delete_item(Key={"refKey": item["refKey"]})

    settlements.run()

    (line,) = [i for i in _items(bank, "SETTLEMENT#") if i["sk"] != "META"]
    assert line["result"] == "UNKNOWN" and "orderId" not in line
    assert _cases(bank) == ["SETTLEMENT_UNKNOWN"]


@pytest.mark.parametrize(
    "refund_status, cases", [("SUCCESS", []), ("FAILED", ["SETTLEMENT_MISMATCH"])]
)
def test_a_refund_line_is_matched(bank, refund_status, cases):
    order_id = _paid(bank)
    _refund(order_id)
    refund = _stored(bank, order_id)
    ref = state.REFUND_PREFIX + refund["providerRefundRef"]
    state.save(ref, state.load(ref), succeeds_at=state.now_utc())
    _set(bank, order_id, refund["sk"], refundStatus=refund_status)

    settlements.run()

    lines = [i for i in _items(bank, "SETTLEMENT#") if i["sk"] != "META"]
    (line,) = [i for i in lines if i["type"] == "REFUND"]
    assert (line["result"], line["grossPaise"]) == ("SETTLED", -50000)
    assert _stored(bank, order_id)["settlementStatus"] == "SETTLED"
    assert _attempts(bank, order_id)[0]["settlementStatus"] == "SETTLED"
    assert _cases(bank) == cases


def test_a_success_that_is_never_settled_is_raised_once(bank):
    order_id = _new_order()
    _apply(bank, order_id, occurredAt=state.iso(state.now_utc()))
    (waiting,) = _lookup(bank, "SETTLEWAIT#")

    settlements.run()
    assert not _cases(bank)

    bank.Table("o-lookup").put_item(
        Item={**waiting, "nextCheckAt": "2020-01-01T00:00:00Z"}
    )
    bank.Table("o-lookup").delete_item(
        Key={"refKey": f"JOB#SETTLEMENT#{TOMORROW.isoformat()}"}
    )
    settlements.run()

    assert _cases(bank) == ["SETTLEMENT_MISSING"]
    assert not lookup.work_items(lookup.SETTLEMENT_SHARD)


def test_reads_are_filtered_paged_and_limited_to_reconcilers(bank):
    _paid(bank)
    settlements.run()
    day = TOMORROW.isoformat()

    assert len(_read(LIST, query={"from": day, "to": day})[1]["settlements"]) == 1
    assert not _read(LIST, query={"status": "MATCHED"})[1]["settlements"]
    assert _read(LIST, query={"to": "2020-01-01"})[1]["settlements"] == []
    assert _read(LIST, query={"from": "today"}) == (400, "VALIDATION_ERROR")
    assert _read(LIST, query={"status": "OPEN"}) == (400, "VALIDATION_ERROR")
    assert _read(GET, {"settlementId": "stl_none"}) == (404, "SETTLEMENT_NOT_FOUND")
    assert _read(LIST, groups="SUPER_USER")[0] == 403
    assert _read(GET, {"settlementId": "stl_none"}, groups="SUPER_USER")[0] == 403
