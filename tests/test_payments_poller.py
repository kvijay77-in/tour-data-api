"""Status poller: its lock and interval, backoff, results, the limit and expiry."""

# pylint: disable=unused-argument  # fixtures set up the world

from datetime import datetime, timedelta, timezone

import pytest

from foundation import attempts, jobs, lookup, metrics, poller, refunds
from gateway.mock import state
from gateway.mock.adapter import Adapter

# pylint: disable-next=unused-import  # _world and _bridge are fixtures
from tests.test_payments_event_bridge import (
    _applicant,
    _attempts,
    _bridge,
    _cases,
    _fee_activity,
    _new_order,
    _order,
    _records,
)

# pylint: disable-next=unused-import  # _world is the "world" fixture
from tests.test_payments_orders import (
    JOIN,
    TOUR,
    _body,
    _items,
    _lookup,
    _of,
    _provider,
    _set,
    _world,
)
from tests.test_payments_refunds import _paid, _refund, _stored

PAST = "2020-01-01T00:00:00Z"


@pytest.fixture(name="counted")
def _counted(monkeypatch):
    found = {}
    monkeypatch.setattr(
        metrics, "count", lambda name, value=1: found.update({name: value})
    )
    return found


def _iso(**delta):
    moment = datetime.now(timezone.utc) + timedelta(**delta)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _watch(world, prefix="WATCH#ATTEMPT#"):
    (item,) = _lookup(world, prefix)
    return item


def _make_due(world):
    """Let the interval pass and bring every work item forward."""
    world.Table("o-lookup").delete_item(Key={"refKey": "JOB#POLLER"})
    for item in _lookup(world, "WATCH#"):
        lookup.reschedule(item["refKey"], PAST, int(item.get("checks") or 0))


def _run(world):
    _make_due(world)
    return poller.run()


def _succeeds(world, order_id):
    """The mock's payment has gone through, without a callback."""
    _provider(world, order_id, status="SUCCESS", succeedsAt=state.iso(state.now_utc()))


def _age_attempt(world, order_id, hours=49, **changes):
    attempt = _attempts(world, order_id)[-1]
    _set(world, order_id, attempt["sk"], createdAt=_iso(hours=-hours), **changes)


# ----------------------------------------------------------------------------
# Lock and interval
# ----------------------------------------------------------------------------


def test_a_cycle_runs_only_when_the_interval_has_passed(world, counted):
    assert poller.run() == 0
    assert poller.run() is None

    _set_job(world, startedAt=_iso(minutes=-6))
    assert poller.run() == 0


def _set_job(world, **changes):
    table = world.Table("o-lookup")
    item = table.get_item(Key={"refKey": "JOB#POLLER"})["Item"]
    table.put_item(Item={**item, **changes})


def test_a_run_that_is_still_working_is_not_overlapped(world, counted):
    assert jobs.start_if_due("POLLER", 5, 300)
    _set_job(world, startedAt=_iso(minutes=-10))

    assert poller.run() is None

    _set_job(world, lockedUntil=_iso(seconds=-1))
    assert poller.run() == 0


def test_items_that_are_not_due_are_left_alone(bridge, counted, monkeypatch):
    _new_order()
    monkeypatch.setattr(Adapter, "query_payment", pytest.fail)

    assert poller.run() == 0


# ----------------------------------------------------------------------------
# Attempts
# ----------------------------------------------------------------------------


def test_a_lost_callback_is_applied(bridge, counted):
    order_id = _new_order()
    _succeeds(bridge, order_id)

    assert _run(bridge) == 1

    assert _order(bridge, order_id)["status"] == "PAID"
    (record,) = _records(bridge)
    assert (record["method"], record["paymentOrderId"]) == ("PAYMENT", order_id)
    assert not _lookup(bridge, "WATCH#")
    assert len(_lookup(bridge, "SETTLEWAIT#")) == 1


def test_an_applicant_moves_on_through_the_poller(bridge, counted):
    _fee_activity(bridge)
    order_id = _new_order(sub="sub-a", body=_body(JOIN, "ACT-003"))
    _succeeds(bridge, order_id)

    _run(bridge)

    assert _applicant(bridge)["status"] == "TOUR_FEE_PAID"


def test_a_failure_reopens_the_order(bridge, counted):
    order_id = _new_order()
    _provider(bridge, order_id, status="FAILED", failureCode="DECLINED")

    _run(bridge)

    assert _order(bridge, order_id)["status"] == "OPEN"
    assert _attempts(bridge, order_id)[0]["attemptStatus"] == "FAILED"
    assert not _lookup(bridge, "WATCH#")


def test_a_pending_payment_is_checked_again_with_growing_delays(bridge, counted):
    order_id = _new_order()

    delays = []
    for _ in range(3):
        _run(bridge)
        due = datetime.fromisoformat(
            _watch(bridge)["nextCheckAt"].replace("Z", "+00:00")
        )
        delays.append(round((due - datetime.now(timezone.utc)).total_seconds() / 60))

    assert delays == [2, 5, 10]
    assert _watch(bridge)["checks"] == 3
    assert _order(bridge, order_id)["status"] == "IN_PROGRESS"


def test_an_expired_session_reopens_the_order_and_stays_watched(bridge, counted):
    order_id = _new_order()
    attempt = _attempts(bridge, order_id)[0]
    _set(bridge, order_id, attempt["sk"], expiresAt=PAST)

    _run(bridge)

    assert _order(bridge, order_id)["status"] == "OPEN"
    assert _attempts(bridge, order_id)[0]["attemptStatus"] == "EXPIRED"
    assert _watch(bridge)["attemptId"] == attempt["attemptId"]

    _succeeds(bridge, order_id)
    _run(bridge)
    assert _order(bridge, order_id)["status"] == "PAID"
    assert not _lookup(bridge, "WATCH#")


@pytest.mark.parametrize("expired", [False, True])
def test_no_answer_within_the_limit_is_unknown(bridge, counted, expired):
    order_id = _new_order()
    if expired:
        attempts.expire_session(
            _order(bridge, order_id), _attempts(bridge, order_id)[0]
        )
    _age_attempt(bridge, order_id)

    _run(bridge)

    assert _attempts(bridge, order_id)[0]["attemptStatus"] == "UNKNOWN"
    assert _order(bridge, order_id)["status"] == "OPEN"
    assert _cases(bridge) == ["UNKNOWN_ATTEMPT"]
    assert not _lookup(bridge, "WATCH#")
    assert counted[metrics.UNKNOWN_ATTEMPTS] == 1
    events = [item["type"] for item in _of(_items(bridge, order_id), "EVT#")]
    assert events[-1] == "ATTEMPT_UNKNOWN"


def test_an_unreachable_provider_is_asked_again(bridge, counted, monkeypatch):
    order_id = _new_order()
    attempt = _attempts(bridge, order_id)[0]
    _set(bridge, order_id, attempt["sk"], expiresAt=PAST)

    def down(*_):
        raise TimeoutError()

    monkeypatch.setattr(Adapter, "query_payment", down)
    _run(bridge)

    # Nothing is known, so the session is not given up.
    assert _order(bridge, order_id)["status"] == "IN_PROGRESS"
    assert _watch(bridge)["checks"] == 1


def test_the_attempts_own_provider_is_asked_after_a_mode_switch(bridge, counted):
    order_id = _new_order()
    _succeeds(bridge, order_id)
    bridge.Table("o-app-config").put_item(
        Item={
            "configType": "PAYMENT",
            "configId": "SETTINGS",
            "config": {"enabled": False, "mode": "SANDBOX"},
        }
    )
    poller.settings.clear_cache()

    _run(bridge)

    assert _order(bridge, order_id)["status"] == "PAID"


def test_the_backlog_metric_counts_old_unanswered_payments(bridge, counted):
    _new_order()
    watch = _watch(bridge)
    bridge.Table("o-lookup").put_item(Item={**watch, "createdAt": _iso(minutes=-31)})

    poller.run()

    assert counted[metrics.PENDING_OLDER_THAN_30M] == 1
    assert counted[metrics.UNKNOWN_ATTEMPTS] == 0


def test_a_bad_item_does_not_stop_the_others(bridge, counted):
    order_id = _new_order()
    _succeeds(bridge, order_id)
    lookup.reschedule(_watch(bridge)["refKey"], _iso(seconds=-1), 0)
    bridge.Table("o-lookup").put_item(
        Item={
            "refKey": "WATCH#ATTEMPT#bad",
            "pendingShard": "WATCH",
            "nextCheckAt": PAST,
        }
    )
    bridge.Table("o-lookup").delete_item(Key={"refKey": "JOB#POLLER"})

    assert poller.run() == 2

    assert _order(bridge, order_id)["status"] == "PAID"
    assert _watch(bridge)["nextCheckAt"] > _iso()


# ----------------------------------------------------------------------------
# Refunds
# ----------------------------------------------------------------------------


def _due_refund(world, order_id):
    """Let the mock's refund delay pass."""
    ref = _stored(world, order_id)["providerRefundRef"]
    record = state.load(state.REFUND_PREFIX + ref)
    state.save(state.REFUND_PREFIX + ref, {**record, "resolvesAt": PAST})


@pytest.mark.parametrize("fails", [False, True])
def test_a_gateway_refund_is_resolved(bridge, counted, fails):
    order_id = _paid(bridge)
    _provider(bridge, order_id, refundFails=fails)
    _refund(order_id)

    _run(bridge)
    assert _stored(bridge, order_id)["refundStatus"] == "PENDING"

    _due_refund(bridge, order_id)
    _run(bridge)

    status = "FAILED" if fails else "SUCCESS"
    assert _stored(bridge, order_id)["refundStatus"] == status
    assert _order(bridge, order_id)["refundedPaise"] == (0 if fails else 50000)
    assert _cases(bridge) == (["REFUND_FAILED"] if fails else [])
    assert not _lookup(bridge, "WATCH#")


def test_an_unsent_refund_is_failed_so_it_can_be_retried(bridge, counted, monkeypatch):
    order_id = _paid(bridge)
    monkeypatch.setattr(refunds, "_send", lambda *_: None)
    _refund(order_id)

    _run(bridge)
    assert _stored(bridge, order_id)["refundStatus"] == "REQUESTED"

    refund = _stored(bridge, order_id)
    _set(bridge, order_id, refund["sk"], updatedAt=_iso(seconds=-61))
    _run(bridge)

    assert _stored(bridge, order_id)["refundStatus"] == "FAILED"
    assert _cases(bridge) == ["REFUND_FAILED"]


def test_a_refund_without_an_answer_is_raised_and_stays_pending(bridge, counted):
    order_id = _paid(bridge)
    _refund(order_id)
    refund = _stored(bridge, order_id)
    _set(bridge, order_id, refund["sk"], updatedAt=_iso(hours=-49))

    _run(bridge)

    assert _stored(bridge, order_id)["refundStatus"] == "PENDING"
    assert _cases(bridge) == ["UNKNOWN_ATTEMPT"]
    assert not _lookup(bridge, "WATCH#")


# ----------------------------------------------------------------------------
# Request expiry
# ----------------------------------------------------------------------------


def _request(world, expires_at=PAST, pay=False):
    order_id = _new_order()
    if not pay:
        _set(world, order_id, "ORDER", status="OPEN")
        world.Table("o-lookup").delete_item(Key={"refKey": _watch(world)["refKey"]})
    _set(world, order_id, "ORDER", purpose="REQUEST", expiresAt=expires_at)
    world.Table("o-lookup").put_item(
        Item={
            "refKey": f"WATCH#EXPIRY#{order_id}",
            "pendingShard": "WATCH",
            "nextCheckAt": expires_at,
            "tourId": TOUR,
            "orderId": order_id,
        }
    )
    return order_id


def test_a_due_request_expires(bridge, counted):
    order_id = _request(bridge)

    assert _run(bridge) == 1

    assert _order(bridge, order_id)["status"] == "EXPIRED"
    assert not _lookup(bridge, "WATCH#")


def test_a_request_that_is_not_due_is_rescheduled(bridge, counted):
    expires_at = _iso(days=2)
    order_id = _request(bridge, expires_at)

    _run(bridge)

    assert _order(bridge, order_id)["status"] == "OPEN"
    assert _watch(bridge, "WATCH#EXPIRY#")["nextCheckAt"] == expires_at


@pytest.mark.parametrize("paid", [False, True])
def test_a_due_request_with_an_attempt_asks_the_provider_first(bridge, counted, paid):
    order_id = _request(bridge, pay=True)
    attempt = _attempts(bridge, order_id)[0]
    _set(bridge, order_id, attempt["sk"], expiresAt=PAST)
    if paid:
        _succeeds(bridge, order_id)
    lookup.reschedule(_watch(bridge)["refKey"], _iso(days=1), 0)
    bridge.Table("o-lookup").delete_item(Key={"refKey": "JOB#POLLER"})

    poller.run()

    assert _order(bridge, order_id)["status"] == ("PAID" if paid else "EXPIRED")


def test_the_work_of_an_archived_tour_is_dropped(world, counted):
    world.Table("o-lookup").put_item(
        Item={
            "refKey": "WATCH#ATTEMPT#att_1",
            "pendingShard": "WATCH",
            "nextCheckAt": PAST,
            "tourId": "TOT-GONE",
            "orderId": "ord_1",
            "attemptId": "att_1",
        }
    )

    assert poller.run() == 1
    assert not _lookup(world, "WATCH#")
