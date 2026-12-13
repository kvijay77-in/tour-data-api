"""The exceptions list: raising, listing with unmatched bank lines, and resolving."""

# pylint: disable=unused-argument  # fixtures set up the world

import pytest

from foundation import exceptions

from tests.test_payments_offline_requests import _handler

# pylint: disable-next=unused-import  # _world is the "world" fixture
from tests.test_payments_orders import TOUR, _call, _world

LIST = _handler("list_payment_exceptions")
RESOLVE = _handler("resolve_payment_exception")
ADMIN = "ADMINISTRATOR"


@pytest.fixture(name="cases")
def _cases(world, monkeypatch):
    """Three open cases, one of them without a tour, and one unmatched bank line."""
    world.Table("o-reconciliation").delete()
    world.create_table(
        TableName="o-reconciliation",
        KeySchema=[
            {"AttributeName": "pk", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": name, "AttributeType": "S"}
            for name in ("pk", "sk", "gsi1pk", "gsi1sk")
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "TypeStatusIndex",
                "KeySchema": [
                    {"AttributeName": "gsi1pk", "KeyType": "HASH"},
                    {"AttributeName": "gsi1sk", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    ids = {}
    with monkeypatch.context() as patch:
        for day, name, kind, tour_id, order_id in (
            ("01", "duplicate", "DUPLICATE_PAYMENT", TOUR, "ord_1"),
            ("02", "failed", "REFUND_FAILED", "TOT-2028", "ord_2"),
            ("04", "unknown", "SETTLEMENT_UNKNOWN", None, None),
        ):
            patch.setattr(
                exceptions, "utc_now_iso", lambda day=day: f"2026-03-{day}T00:00:00Z"
            )
            ids[name] = exceptions.raise_exception(
                kind, tour_id, order_id, name, {"attemptId": "att_1"}
            )
    world.Table("o-reconciliation").put_item(
        Item={
            "pk": "UPLOAD#upl_1",
            "sk": "LINE#1",
            "gsi1pk": exceptions.UNMATCHED_BANK_LINES,
            "gsi1sk": "2026-03-03",
            "lineId": "upl_1-1",
            "uploadId": "upl_1",
            "createdAt": "2026-03-03T00:00:00Z",
        }
    )
    return ids


def _list(groups=ADMIN, **query):
    status, data = _call(LIST, "staff", query=query, groups=groups)
    assert status == 200
    return data


def _types(groups=ADMIN, **query):
    return [case["type"] for case in _list(groups, **query)["exceptions"]]


def _resolve(identifier, body=None, groups=ADMIN):
    path = {"exceptionId": identifier}
    body = {"note": "Refunded"} if body is None else body
    return _call(RESOLVE, "staff", path, body, groups=groups)


def test_open_cases_are_listed_newest_first(cases):
    assert _types() == [
        "SETTLEMENT_UNKNOWN",
        "BANK_LINE_UNMATCHED",
        "REFUND_FAILED",
        "DUPLICATE_PAYMENT",
    ]
    found = _list()["exceptions"]
    assert found[1] == {
        "type": "BANK_LINE_UNMATCHED",
        "status": "OPEN",
        "lineId": "upl_1-1",
        "tourId": None,
        "orderId": None,
        "details": {"uploadId": "upl_1"},
        "createdAt": "2026-03-03T00:00:00Z",
    }
    assert found[3] == {
        "exceptionId": cases["duplicate"],
        "type": "DUPLICATE_PAYMENT",
        "status": "OPEN",
        "tourId": TOUR,
        "orderId": "ord_1",
        "details": {"attemptId": "att_1"},
        "createdAt": "2026-03-01T00:00:00Z",
        "note": None,
        "resolvedAt": None,
        "resolvedBy": None,
    }


def test_bank_lines_need_the_reconcile_permission(cases):
    assert "BANK_LINE_UNMATCHED" not in _types("SUPER_USER")
    assert not _types("SUPER_USER", type="BANK_LINE_UNMATCHED")


@pytest.mark.parametrize(
    "query, expected",
    [
        ({"tourId": TOUR}, ["DUPLICATE_PAYMENT"]),
        ({"type": "REFUND_FAILED"}, ["REFUND_FAILED"]),
        ({"type": "BANK_LINE_UNMATCHED"}, ["BANK_LINE_UNMATCHED"]),
        ({"type": "BANK_LINE_UNMATCHED", "tourId": TOUR}, []),
        ({"status": "RESOLVED"}, []),
    ],
)
def test_filters(cases, query, expected):
    assert _types(**query) == expected


def test_paging(cases):
    first = _list(limit="3")
    second = _list(limit="3", nextToken=first["nextToken"])

    assert [case["type"] for case in second["exceptions"]] == ["DUPLICATE_PAYMENT"]
    assert len(first["exceptions"]) == 3 and second["nextToken"] is None


@pytest.mark.parametrize(
    "query",
    [{"status": "CLOSED"}, {"type": "OTHER"}, {"limit": "0"}, {"nextToken": "x"}],
)
def test_list_validation(cases, query):
    assert _call(LIST, "staff", query=query, groups=ADMIN) == (400, "VALIDATION_ERROR")


def test_a_case_is_raised_once(cases):
    again = exceptions.raise_exception(
        "DUPLICATE_PAYMENT", TOUR, "ord_1", "duplicate", {}
    )

    assert again == cases["duplicate"]
    assert _types(type="DUPLICATE_PAYMENT") == ["DUPLICATE_PAYMENT"]


def test_resolving_records_the_note(cases):
    status, data = _resolve(cases["duplicate"], {"note": " Refunded "})

    assert status == 200
    found = data["exception"]
    assert (found["status"], found["note"], found["resolvedBy"]) == (
        "RESOLVED",
        "Refunded",
        "staff",
    )
    assert found["resolvedAt"]
    assert "DUPLICATE_PAYMENT" not in _types()
    assert _list(status="RESOLVED")["exceptions"] == [found]
    assert _resolve(cases["duplicate"]) == (409, "PAYMENT_STATE_CHANGED")


@pytest.mark.parametrize(
    "body", [{}, {"note": ""}, {"note": 1}, {"note": "a" * 501}, {"note": "a", "x": 1}]
)
def test_resolve_validation(cases, body):
    assert _resolve(cases["duplicate"], body) == (400, "VALIDATION_ERROR")


def test_resolve_needs_a_known_case_and_permission(cases):
    assert _resolve("exc_none") == (404, "PAYMENT_EXCEPTION_NOT_FOUND")
    assert _resolve(cases["duplicate"], groups="SUPER_USER") == (403, "FORBIDDEN")
    assert _call(LIST, "sub-b", groups="RIDER") == (403, "FORBIDDEN")
