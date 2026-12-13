"""Management reads: summary, order list and search, details and CSV export."""

# pylint: disable=unused-argument  # fixtures set up the world

import csv
import io

import pytest

# pylint: disable-next=unused-import  # _world and _bridge are fixtures
from tests.test_payments_event_bridge import _bridge
from tests.test_payments_offline_requests import (
    _activity_body,
    _handler,
    _request_body,
    cancel,
    offline,
    request_payment,
)
from tests.test_payments_orders import (
    TOUR,
    _call,
    _provider,
    _table,
    _world,
    create,
    retry,
)

SUMMARY = _handler("get_payment_summary")
LIST = _handler("list_payment_orders")
DETAILS = _handler("get_payment_order")
EXPORT = _handler("export_payment_orders")

NAMES = {"PA": "Asha", "PB": "=Bala", "PC": "Chitra"}


@pytest.fixture(name="books")
def _books(bridge):
    """R1 paid the gala in cash, R2's online payment failed, three requests."""
    for profile_id, name in NAMES.items():
        bridge.Table("o-profiles").put_item(
            Item={"profileId": profile_id, "name": name}
        )
    bridge.Table("o-reconciliation").delete()
    bridge.create_table(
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
    for tour_id, key in ((TOUR, "1"), ("TOT-2028", "2")):
        bridge.Table("o-reconciliation").put_item(
            Item={
                "pk": f"EXCEPTION#{key}",
                "sk": "META",
                "gsi1pk": "EXCEPTION#OPEN",
                "gsi1sk": key,
                "tourId": tour_id,
            }
        )

    paid = offline(_activity_body())[1]["order"]["orderId"]
    failed = create("sub-c")[1]["order"]["orderId"]
    _provider(bridge, failed, status="FAILED", failureCode="DECLINED")
    assert retry(failed, "sub-c")[0] == 201
    _provider(bridge, failed, status="PENDING")
    body = _request_body(
        ("TOUR_RIDER", "R1"), ("TOUR_RIDER", "R2"), ("APPLICANT", "P1")
    )
    requests = [o["orderId"] for o in request_payment(body)[1]["orders"]]
    assert (
        offline(
            {
                "orderId": requests[0],
                "method": "BANK_TRANSFER",
                "reference": "412345678901",
                "paidOn": "2026-03-05",
            }
        )[0]
        == 201
    )
    assert cancel(requests[2])[0] == 200
    return {"world": bridge, "paid": paid, "failed": failed, "requests": requests}


def _get(handler, path=None, query=None, groups="SUPER_USER"):
    path = {"tourId": TOUR, **(path or {})}
    return _call(handler, "staff", path, query=query, groups=groups)


def _ids(**query):
    status, data = _get(LIST, query=query)
    assert status == 200
    return [order["orderId"] for order in data["orders"]]


def test_summary(books):
    status, data = _get(SUMMARY)

    assert status == 200
    assert data["totals"] == {
        "collectedPaise": 300000,
        "pendingPaise": 300000,
        "failedPaise": 0,
        "refundedPaise": 0,
        "netPaise": 300000,
    }
    (activity,) = data["byActivity"]
    assert (activity["eventId"], activity["activityId"], activity["title"]) == (
        "EVT-GALA",
        "ACT-001",
        "Gala dinner",
    )
    assert (activity["collectedPaise"], activity["pendingPaise"]) == (150000, 150000)
    (request,) = data["byRequest"]
    assert (request["title"], request["pendingPaise"]) == ("Jersey", 150000)
    assert data["openExceptions"] == 1


def test_a_given_up_order_counts_as_failed(books):
    books["world"].Table(f"test-stack-Payment-{TOUR}").update_item(
        Key={"orderId": books["failed"], "sk": "ORDER"},
        UpdateExpression="SET #status = :open",
        ExpressionAttributeNames={"#status": "status"},
        ExpressionAttributeValues={":open": "OPEN"},
    )
    items = books["world"].Table(f"test-stack-Payment-{TOUR}").scan()["Items"]
    for item in items:
        if item["orderId"] == books["failed"] and item["sk"].startswith("ATTEMPT#"):
            books["world"].Table(f"test-stack-Payment-{TOUR}").put_item(
                Item={**item, "attemptStatus": "FAILED"}
            )

    totals = _get(SUMMARY)[1]["totals"]

    assert (totals["failedPaise"], totals["pendingPaise"]) == (150000, 150000)


def test_list_is_newest_first_with_names(books):
    status, data = _get(LIST)

    assert status == 200 and data["nextToken"] is None
    orders = data["orders"]
    assert [o["orderId"] for o in orders] == [
        *reversed(books["requests"]),
        books["failed"],
        books["paid"],
    ]
    assert orders[-1]["participantName"] == "=Bala"
    assert orders[-1]["profileId"] == "PB"
    assert orders[-1]["latestAttempt"]["channel"] == "OFFLINE"


def test_list_filters(books):
    first, second, third = books["requests"]

    assert set(_ids(status="PAID")) == {books["paid"], first}
    assert _ids(status="CANCELLED") == [third]
    assert _ids(purpose="ACTIVITY") == [books["failed"], books["paid"]]
    assert _ids(eventId="EVT-GALA", activityId="ACT-001", status="PAID") == [
        books["paid"]
    ]
    assert _ids(participantId="R2") == [second, books["failed"]]
    assert _ids(participantId="R2", status="OPEN") == [second]
    assert not _ids(to="2000-01-01")
    assert len(_ids(**{"from": "2000-01-01"})) == 5


@pytest.mark.parametrize(
    "search, expected",
    [("chitra", 2), ("p1", 1), ("41234567", 1), ("rcpt-42", 1), ("nobody", 0)],
)
def test_search(books, search, expected):
    assert len(_ids(q=search)) == expected


@pytest.mark.parametrize("query", [{}, {"q": "r"}])
def test_paging(books, query):
    seen, token = [], None
    while True:
        page = {**query, "limit": "2", **({"nextToken": token} if token else {})}
        data = _get(LIST, query=page)[1]
        seen += [order["orderId"] for order in data["orders"]]
        token = data["nextToken"]
        if not token:
            break

    assert seen == _ids(**query)


@pytest.mark.parametrize(
    "query",
    [
        {"status": "DONE"},
        {"purpose": "GIFT"},
        {"from": "05-03-2026"},
        {"q": "x" * 101},
        {"limit": "0"},
        {"nextToken": "???"},
    ],
)
def test_list_validation(books, query):
    assert _get(LIST, query=query) == (400, "VALIDATION_ERROR")


def test_details_have_attempts_and_timeline(books):
    status, data = _get(DETAILS, {"orderId": books["failed"]})

    assert status == 200
    order = data["order"]
    assert order["participantName"] == "Chitra"
    assert [a["status"] for a in order["attempts"]] == ["FAILED", "PENDING"]
    assert "sessionPayload" not in order["attempts"][1]
    assert order["refunds"] == order["reversals"] == []
    first = order["timeline"][0]
    assert (first["type"], first["actor"], first["to"]) == (
        "ORDER_CREATED",
        "PC",
        "OPEN",
    )
    assert _get(DETAILS, {"orderId": "ord_missing"}) == (404, "PAYMENT_ORDER_NOT_FOUND")


def _export(**query):
    response = EXPORT(
        {
            "requestContext": {
                "authorizer": {
                    "jwt": {"claims": {"sub": "s", "cognito:groups": "SUPER_USER"}}
                }
            },
            "pathParameters": {"tourId": TOUR},
            "queryStringParameters": query or None,
        },
        None,
    )
    assert response["statusCode"] == 200
    assert response["headers"]["Content-Type"].startswith("text/csv")
    return list(csv.DictReader(io.StringIO(response["body"])))


def test_export(books):
    rows = _export(status="PAID")

    assert [row["orderId"] for row in rows] == [books["requests"][0], books["paid"]]
    transfer, cash = rows
    assert (cash["amount"], cash["paid"], cash["refunded"]) == (
        "1500.00",
        "1500.00",
        "0.00",
    )
    assert (cash["channel"], cash["utr"]) == ("OFFLINE", "")
    assert transfer["utr"] == "412345678901"
    assert cash["participantName"] == "'=Bala"
    assert len(_export()) == 5


def test_reads_of_unknown_tours_and_callers(books):
    for handler in (SUMMARY, LIST, EXPORT):
        assert _call(handler, "s", {"tourId": "TOT-1999"}, groups="SUPER_USER") == (
            404,
            "TOUR_NOT_FOUND",
        )
        assert _get(handler, groups="RIDER")[0] == 403


def test_a_tour_without_tables_has_no_payments(bridge):
    bridge.Table("o-tour-master").put_item(Item={"tourId": "TOT-EMPTY"})

    status, data = _call(LIST, "s", {"tourId": "TOT-EMPTY"}, groups="ADMINISTRATOR")

    assert (status, data["orders"]) == (200, [])
