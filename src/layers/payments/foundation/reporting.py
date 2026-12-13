"""Management reads of a tour's payments: summary, order list, details and CSV export.

A plain order list reads the sparse indexes, which hold orders only. A text search,
the summary and the export need the attempts of every order, so they scan the tour's
``Payment`` table once instead of querying order by order.
"""

import csv
import io
from typing import Any, Dict, Iterable, List, Optional, Tuple

from botocore.exceptions import ClientError

from applicant_service import profiles_by_id
from dynamodb_utils import query_tour_items, scan_tour_items
from validation import (
    ValidationError,
    validate_activity_id,
    validate_event_id,
    validate_iso_date,
    validate_rider_id,
)

from foundation import exceptions, paging, records, views
from foundation.errors import PaymentError
from foundation.models import AttemptStatus, OrderPurpose, OrderStatus

FILTERS = (
    "status",
    "purpose",
    "eventId",
    "activityId",
    "participantId",
    "from",
    "to",
    "q",
)
MAX_SEARCH_LENGTH = 100
CSV_COLUMNS = (
    "orderId",
    "purpose",
    "participantType",
    "participantId",
    "participantName",
    "title",
    "amount",
    "status",
    "paid",
    "refunded",
    "paidAt",
    "channel",
    "utr",
)
# A spreadsheet runs a cell that starts with one of these as a formula.
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")
_AMOUNTS = (
    "collectedPaise",
    "pendingPaise",
    "failedPaise",
    "refundedPaise",
    "netPaise",
)
_GIVEN_UP = {AttemptStatus.FAILED.value, AttemptStatus.EXPIRED.value}
_UNPAID = {OrderStatus.OPEN.value, OrderStatus.IN_PROGRESS.value}

Record = Dict[str, Any]
Records = Dict[str, Any]


def filters_of(query: Dict[str, str]) -> Dict[str, str]:
    """The validated order filters of the query string."""
    found = {name: query[name] for name in FILTERS if query.get(name)}
    if "status" in found and found["status"] not in [s.value for s in OrderStatus]:
        raise ValidationError("status is not an order status")
    if "purpose" in found and found["purpose"] not in [p.value for p in OrderPurpose]:
        raise ValidationError("purpose must be ACTIVITY or REQUEST")
    if "eventId" in found:
        validate_event_id(found["eventId"])
    if "activityId" in found:
        validate_activity_id(found["activityId"])
    if "participantId" in found:
        validate_rider_id(found["participantId"], "participantId")
    for name in ("from", "to"):
        if name in found:
            validate_iso_date(found[name], name)
    if len(found.get("q", "")) > MAX_SEARCH_LENGTH:
        raise ValidationError(f"q must be at most {MAX_SEARCH_LENGTH} characters")
    return found


def _matches(order: Record, filters: Dict[str, str]) -> bool:
    if any(
        order.get(name) != filters[name]
        for name in ("status", "purpose", "eventId", "activityId", "participantId")
        if name in filters
    ):
        return False
    day = order["createdAt"][:10]
    return filters.get("from", day) <= day <= filters.get("to", day)


def _names(orders: Iterable[Record]) -> Dict[str, str]:
    """``profileId`` -> rider name."""
    profiles = profiles_by_id(order.get("profileId") for order in orders)
    return {key: profile.get("name") or "" for key, profile in profiles.items()}


def _tour_records(tour_id: str) -> List[Records]:
    """Every order of the tour with its attempts and refunds."""
    try:
        items = scan_tour_items(
            "Payment",
            tour_id,
            filter_expression="sk = :order OR begins_with(sk, :attempt) "
            "OR begins_with(sk, :refund)",
            expression_values={
                ":order": "ORDER",
                ":attempt": "ATTEMPT#",
                ":refund": "REFUND#",
            },
        )
    except ClientError as error:
        if not records.missing_table(error):
            raise
        return []
    by_order: Dict[str, List[Record]] = {}
    for item in items:
        by_order.setdefault(item["orderId"], []).append(item)
    return [found for found in map(records.group_records, by_order.values()) if found]


def _indexed_orders(tour_id: str, filters: Dict[str, str]) -> List[Record]:
    """Order records from the index that fits the filters."""
    if "participantId" in filters:
        queries = [("ParticipantIndex", "participantId", filters["participantId"])]
    else:
        statuses = (
            [filters["status"]]
            if "status" in filters
            else [status.value for status in OrderStatus]
        )
        queries = [("StatusIndex", "status", status) for status in statuses]
    found: List[Record] = []
    for index, attribute, value in queries:
        try:
            found.extend(
                query_tour_items(
                    "Payment",
                    tour_id,
                    key_condition_expression="#key = :value",
                    expression_values={":value": value},
                    expression_names={"#key": attribute},
                    index_name=index,
                )
            )
        except ClientError as error:
            if not records.missing_table(error):
                raise
            return []
    return found


def _found_by(search: str, found: Records, name: str) -> bool:
    order = found["order"]
    texts = [name, order["participantId"]]
    for attempt in found["attempts"]:
        texts += [attempt.get("utr"), attempt.get("offlineReference")]
    needle = search.casefold()
    return any(needle in text.casefold() for text in texts if text)


def _search(tour_id: str, filters: Dict[str, str]) -> Tuple[List[Records], Dict]:
    """``(records, names)`` of the matching orders, read with one scan."""
    everything = [
        found for found in _tour_records(tour_id) if _matches(found["order"], filters)
    ]
    names = _names(found["order"] for found in everything)
    if "q" in filters:
        everything = [
            found
            for found in everything
            if _found_by(
                filters["q"], found, names.get(found["order"].get("profileId"), "")
            )
        ]
    return everything, names


def list_orders(
    tour_id: str, filters: Dict[str, str], limit: int, next_token: Optional[str]
) -> Dict[str, Any]:
    """``{orders, nextToken}``, newest first."""
    records.require_tour(tour_id)
    after = paging.decode_token(next_token)
    if "q" in filters:
        found, names = _search(tour_id, filters)
        by_id = {item["order"]["orderId"]: item for item in found}
        orders = [item["order"] for item in found]
    else:
        by_id, names = {}, None
        orders = [
            order
            for order in _indexed_orders(tour_id, filters)
            if _matches(order, filters)
        ]
    page, token = paging.page(paging.newest_first(orders), limit, after)
    if names is None:
        names = _names(page)

    result = []
    for order in page:
        found = by_id.get(order["orderId"]) or records.load_records(
            tour_id, order["orderId"]
        )
        if found:
            name = names.get(order.get("profileId"), "")
            result.append({**views.staff_order(found), "participantName": name})
    return {"orders": result, "nextToken": token}


def order_details(tour_id: str, order_id: str) -> Dict[str, Any]:
    """One order with its attempts, refunds, reversals and timeline."""
    records.require_tour(tour_id)
    found = records.load_records(tour_id, order_id)
    if not found:
        raise PaymentError("PAYMENT_ORDER_NOT_FOUND", "Payment order not found", 404)
    name = _names([found["order"]]).get(found["order"].get("profileId"), "")
    return views.staff_order_details(found, name)


def _amounts(found: Records) -> Dict[str, int]:
    """What one order adds to a summary row."""
    order = found["order"]
    collected = int(order.get("paidPaise") or 0)
    refunded = int(order.get("refundedPaise") or 0)
    pending = failed = 0
    if order["status"] in _UNPAID:
        attempts = found["attempts"]
        given_up = (
            order["status"] == OrderStatus.OPEN.value
            and attempts
            and attempts[-1]["attemptStatus"] in _GIVEN_UP
        )
        amount = int(order["amountPaise"])
        failed, pending = (amount, 0) if given_up else (0, amount)
    values = (collected, pending, failed, refunded, collected - refunded)
    return dict(zip(_AMOUNTS, values))


def _add(row: Dict[str, Any], amounts: Dict[str, int]) -> None:
    for name, value in amounts.items():
        row[name] = row.get(name, 0) + value


def summary(tour_id: str) -> Dict[str, Any]:
    """Totals of the tour, per activity and per request title, and open exceptions."""
    records.require_tour(tour_id)
    totals: Dict[str, Any] = dict.fromkeys(_AMOUNTS, 0)
    by_activity: Dict[Tuple[str, str], Dict[str, Any]] = {}
    by_request: Dict[str, Dict[str, Any]] = {}
    for found in sorted(_tour_records(tour_id), key=lambda r: r["order"]["createdAt"]):
        order = found["order"]
        if order["purpose"] == OrderPurpose.ACTIVITY.value:
            key = (order["eventId"], order["activityId"])
            row = by_activity.setdefault(
                key,
                {"eventId": key[0], "activityId": key[1], "title": order["title"]},
            )
        else:
            row = by_request.setdefault(order["title"], {"title": order["title"]})
        amounts = _amounts(found)
        _add(row, amounts)
        _add(totals, amounts)
    return {
        "tourId": tour_id,
        "totals": totals,
        "byActivity": [by_activity[key] for key in sorted(by_activity)],
        "byRequest": [by_request[title] for title in sorted(by_request)],
        "openExceptions": exceptions.open_count(tour_id),
    }


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(_FORMULA_STARTS) else text


def _rupees(paise: Any) -> str:
    amount = int(paise or 0)
    return f"{amount // 100}.{amount % 100:02d}"


def export_csv(tour_id: str, filters: Dict[str, str]) -> str:
    """The matching orders as CSV, newest first, amounts in rupees."""
    records.require_tour(tour_id)
    found, names = _search(tour_id, filters)
    by_id = {item["order"]["orderId"]: item for item in found}
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(CSV_COLUMNS)
    for order in paging.newest_first(item["order"] for item in found):
        view = views.staff_order(by_id[order["orderId"]])
        attempt = view["latestAttempt"] or {}
        row = {
            **view,
            "participantName": names.get(view["profileId"], ""),
            "amount": _rupees(view["amountPaise"]),
            "status": view["displayStatus"],
            "paid": _rupees(view["paidPaise"]),
            "refunded": _rupees(view["refundedPaise"]),
            "channel": attempt.get("channel"),
            "utr": attempt.get("utr"),
        }
        writer.writerow([_cell(row.get(column)) for column in CSV_COLUMNS])
    return buffer.getvalue()
