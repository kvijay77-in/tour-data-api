"""Payment part of the tour registration simulation (mock gateway only).

Builds what the payment APIs, the mock gateway and the daily jobs would have left behind,
with the record types and key builders of the payments layer, so the status poller, the
settlement fetch, the management reads and a bank statement upload work on it.

It writes only to a stack that is in ``MOCK`` mode and is not ``prod``. The layer needs an
AWS region when it is imported, so ``generate_data.py`` imports this module on demand.

Every ``PaymentLookup`` and ``PaymentReconciliation`` item carries ``tourId`` and
``source = SIMULATION``, which is how cleaning finds it again.
"""

import csv
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError

_LAYERS = Path(__file__).resolve().parents[2] / "src" / "layers"
for _layer in ("common", "payments"):
    if str(_LAYERS / _layer) not in sys.path:
        sys.path.append(str(_LAYERS / _layer))

# pylint: disable=wrong-import-position
import event_payments
from validation import ValidationError

from foundation import bank_targets, exceptions, lookup
from foundation.csv_format import rupees
from foundation.defaults import BANK_CSV_FORMAT_DEFAULT, SETTINGS_DEFAULTS
from foundation.ids import new_id
from foundation.models import (
    AttemptChannel,
    AttemptStatus,
    OfflineMethod,
    OrderFlag,
    OrderPurpose,
    OrderStatus,
    PaymentAttempt,
    PaymentEvent,
    PaymentOrder,
    PaymentRefund,
    RefundMode,
    RefundStatus,
)
from gateway.mock import adapter as mock_adapter
from gateway.mock import state

MODE = "MOCK"
SOURCE = "SIMULATION"
ACTOR = "simulation-script"
PROVIDER = "mock"
FEE_STATUS = "TOUR_FEE_PAID"

UPI = "UPI"
UPI_AFTER_FAILURE = "UPI_AFTER_FAILURE"
CASH = "CASH"
BANK_TRANSFER = "BANK_TRANSFER"
FEE_METHODS = (UPI, UPI_AFTER_FAILURE, CASH, BANK_TRANSFER)
CONFIRMED_STATES = ("NOT_STARTED", "FAILED", "PENDING", "UNKNOWN")
REQUEST_OUTCOMES = ("OPEN", "PAID", "CANCELLED", "EXPIRED")
REFUND_KINDS = ("gateway_partial", "gateway_full", "gateway_failed", "outside_gateway")
EXCEPTION_KINDS = ("duplicate", "late_completion")
_PAYMENT_KEYS = {
    "required_mode",
    "enable_tour",
    "fee_payment_mix",
    "confirmed_mix",
    "requests",
    "refunds",
    "exceptions",
    "settlements",
    "bank_statement",
}
# Share of the paid amount that a partial refund returns.
_PARTIAL_DIVISOR = 5
_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class PaymentGuardError(Exception):
    """The stack must not receive simulated payments."""


# ============================================================================
# VALIDATION
# ============================================================================


def has_payments(activities):
    """Whether any activity of the event takes a payment."""
    return any(event_payments.requires_payment(activity) for activity in activities)


def _counts(section, allowed, label):
    """``{name: count}`` with known names and counts of zero or more."""
    if not isinstance(section, dict):
        raise ValueError(f"{label} must be a mapping")
    unknown = sorted(set(section) - set(allowed))
    if unknown:
        raise ValueError(f"{label} has unknown key(s): {unknown}")
    if any(not isinstance(v, int) or v < 0 for v in section.values()):
        raise ValueError(f"{label} counts must be whole numbers of zero or more")
    return {name: section.get(name, 0) for name in allowed}


def _check_activities(activities):
    """The payment rules of the event definition API."""
    for index, activity in enumerate(activities):
        try:
            payment = event_payments.normalise_payment(
                activity,
                effect=activity.get("effect"),
                scope="APPLICANT",
                eligible=activity.get("eligibleStatuses"),
                input_fields=activity.get("inputFields"),
                prefix=f"event.activities[{index}]",
            )
        except (ValidationError, event_payments.PaymentRuleError) as error:
            raise ValueError(
                f"payment of {activity['activityId']}: {error.message}"
            ) from error
        if payment:
            activity["payment"] = payment


def fee_activity(activities):
    """The payment activity that moves an applicant to ``TOUR_FEE_PAID``."""
    return next(
        (
            activity
            for activity in activities
            if event_payments.requires_payment(activity)
            and activity["payment"].get("onSuccessStatus") == FEE_STATUS
        ),
        None,
    )


def _check_addons(addons, activities, paid):
    by_id = {activity["activityId"]: activity for activity in activities}
    fee = fee_activity(activities)
    for activity_id, mix in addons.items():
        label = f"applicants.addons.{activity_id}"
        activity = by_id.get(activity_id)
        if not event_payments.requires_payment(activity) or activity is fee:
            raise ValueError(f"{label} must be a payment activity other than the fee")
        counts = _counts(mix, ("paid", "opted_out"), label)
        if counts["opted_out"] and not activity.get("allowOptOut"):
            raise ValueError(f"{label}: the activity does not allow opting out")
        if sum(counts.values()) > paid:
            raise ValueError(f"{label} exceeds fee-paid applicants")


def _check_requests(requests, status_mix):
    for index, request in enumerate(requests):
        label = f"payments.requests[{index}]"
        if not isinstance(request.get("title"), str) or not request["title"].strip():
            raise ValueError(f"{label}.title is required")
        amount = request.get("amount_paise")
        if not isinstance(amount, int) or not (
            event_payments.MIN_AMOUNT_PAISE
            <= amount
            <= event_payments.DEFAULT_MAX_AMOUNT_PAISE
        ):
            raise ValueError(f"{label}.amount_paise is out of range")
        if int(request.get("expires_offset_days", 0)) <= 0:
            raise ValueError(f"{label}.expires_offset_days must be above zero")
        statuses = request.get("participant_statuses") or []
        if not statuses or set(statuses) - set(status_mix):
            raise ValueError(f"{label}.participant_statuses must be in status_mix")
        outcomes = _counts(
            request.get("outcome_mix"), REQUEST_OUTCOMES, f"{label}.outcome_mix"
        )
        available = sum(int(status_mix[status]) for status in set(statuses))
        if sum(outcomes.values()) > available:
            raise ValueError(
                f"{label}.outcome_mix needs {sum(outcomes.values())} applicants; "
                f"participant_statuses has {available}"
            )


def validate_payments(config, activities):
    """Validate the ``payments`` section against the event's built activities."""
    _check_activities(activities)
    payments = config.get("payments")
    if not isinstance(payments, dict):
        raise ValueError(
            "A payments section is required: the event has payment activities"
        )
    unknown = sorted(set(payments) - _PAYMENT_KEYS)
    if unknown:
        raise ValueError(f"payments has unknown key(s): {unknown}")
    if payments.get("required_mode") != MODE:
        raise ValueError(f"payments.required_mode must be {MODE}")

    status_mix = config["applicants"]["status_mix"]
    paid = int(status_mix.get(FEE_STATUS, 0)) + int(status_mix.get("REGISTERED", 0))
    mix = _counts(
        payments.get("fee_payment_mix"), FEE_METHODS, "payments.fee_payment_mix"
    )
    if sum(mix.values()) != paid:
        raise ValueError(
            f"payments.fee_payment_mix must add up to {paid} "
            f"({FEE_STATUS} + REGISTERED); it adds up to {sum(mix.values())}"
        )
    confirmed = _counts(
        payments.get("confirmed_mix") or {},
        CONFIRMED_STATES,
        "payments.confirmed_mix",
    )
    if sum(confirmed.values()) > int(status_mix.get("CONFIRMED", 0)):
        raise ValueError("payments.confirmed_mix exceeds the CONFIRMED applicants")
    needs_fee = paid or sum(confirmed.values()) - confirmed["NOT_STARTED"]
    if needs_fee and not fee_activity(activities):
        raise ValueError(
            f"payments needs an activity with on_success_status {FEE_STATUS}"
        )

    refunds = _counts(payments.get("refunds") or {}, REFUND_KINDS, "payments.refunds")
    cases = _counts(
        payments.get("exceptions") or {}, EXCEPTION_KINDS, "payments.exceptions"
    )
    upi_needed = sum(cases.values()) + sum(refunds[k] for k in REFUND_KINDS[:3])
    if upi_needed > mix[UPI]:
        raise ValueError(
            f"payments.refunds and payments.exceptions need {upi_needed} UPI fee "
            f"payments; fee_payment_mix has {mix[UPI]}"
        )
    if refunds["outside_gateway"] > mix[CASH] + mix[BANK_TRANSFER]:
        raise ValueError("payments.refunds.outside_gateway exceeds offline payments")

    _check_addons(config["applicants"].get("addons") or {}, activities, paid)
    _check_requests(payments.get("requests") or [], status_mix)


# ============================================================================
# GUARD (MOCK stacks only)
# ============================================================================


def require_mock_stack(config, stack_name, dynamodb):
    """The stack's payment settings, or ``PaymentGuardError``. Only reads."""
    if (config.get("payments") or {}).get("required_mode") != MODE:
        raise PaymentGuardError(f"payments.required_mode must be {MODE}")
    if stack_name == "prod":
        raise PaymentGuardError("Simulated payments are never written to prod")
    item = (
        dynamodb.Table(f"{stack_name}-AppConfig")
        .get_item(Key={"configType": "PAYMENT", "configId": "SETTINGS"})
        .get("Item")
    )
    if not item:
        raise PaymentGuardError(
            "AppConfig PAYMENT/SETTINGS is missing: deploy P1 and run "
            "make seed-app-config"
        )
    stored = json.loads(json.dumps(item.get("config") or {}, default=int))
    if stored.get("mode") != MODE:
        raise PaymentGuardError(
            f"The stack is in {stored.get('mode')} mode; simulated payments need {MODE}"
        )
    table_name = f"{stack_name}-Payment-{config['tour']['tour_id']}"
    try:
        dynamodb.Table(table_name).load()
    except ClientError as error:
        if error.response["Error"]["Code"] != "ResourceNotFoundException":
            raise
        raise PaymentGuardError(
            f"{table_name} does not exist: re-provision the tour"
        ) from error
    return {**SETTINGS_DEFAULTS, **stored}


# ============================================================================
# BUILD (pure: no AWS calls)
# ============================================================================


def _iso(moment):
    return moment.astimezone(timezone.utc).strftime(_TIME_FORMAT)


def _time(value):
    return datetime.strptime(value, _TIME_FORMAT).replace(tzinfo=timezone.utc)


def _shift(value, **delta):
    return _iso(_time(value) + timedelta(**delta))


def _ist_day(value):
    return _time(value).astimezone(state.IST).date()


def _digits(seed):
    """12 digits, the shape of a UTR, as the mock derives them."""
    return mock_adapter._digits(seed)  # pylint: disable=protected-access


def _suffix(identifier):
    return identifier.split("_", 1)[-1]


class _Builder:
    """Collects the items of one simulation run."""

    def __init__(self, tour_id, settings, now):
        self.tour_id = tour_id
        self.settings = settings
        self.now = now
        self.data = {
            name: []
            for name in (
                "guards",
                "orders",
                "attempts",
                "refunds",
                "timeline",
                "lookups",
                "mock_records",
                "exceptions",
                "expected",
                "settlements",
                "bank_rows",
            )
        }
        # Online successes, for the settlements: (order, attempt, paidAt, mock entry).
        self.successes = []

    # -- shared items --------------------------------------------------------

    def own(self, item):
        """Mark a shared-table item as this tour's simulation data."""
        return {**item, "tourId": self.tour_id, "source": SOURCE}

    def lookup(self, operation, **changes):
        """Keep the item of a layer write operation as a ``PaymentLookup`` item."""
        self.data["lookups"].append(self.own({**operation["Put"]["Item"], **changes}))

    def mock(self, key, record, shard_at=None):
        """A record of the mock provider; ``shard_at`` leaves it to be settled."""
        entry = {"key": key, "record": self.own(record), "settlesFrom": shard_at}
        self.data["mock_records"].append(entry)
        return entry

    def case(self, kind, order_id, subject, details, at):
        """An open exception."""
        put = exceptions.exception_op(kind, self.tour_id, order_id, subject, details)
        item = {**put["Put"]["Item"], "createdAt": at, "gsi1sk": at}
        self.data["exceptions"].append(self.own(item))

    # -- tour table ----------------------------------------------------------

    def event(self, order, event_type, at, actor=ACTOR, move=None, **details):
        """One timeline entry; ``move`` is ``(from, to)`` of the order status."""
        before, after = move or (None, None)
        entry = PaymentEvent(
            orderId=order["orderId"],
            type=event_type,
            actor=actor,
            seq=len(self.data["timeline"]) % 10000,
            fromStatus=before,
            toStatus=after,
            details=details or None,
            at=at,
        )
        self.data["timeline"].append(entry.to_item())

    def order(self, created_at, **fields):
        """A new ``OPEN`` order; the caller changes it as payments happen."""
        item = PaymentOrder(
            orderId=new_id("ord"),
            tourId=self.tour_id,
            createdAt=created_at,
            updatedAt=created_at,
            **fields,
        ).to_item()
        self.data["orders"].append(item)
        self.event(item, "ORDER_CREATED", created_at, move=(None, "OPEN"))
        return item

    def set_status(self, order, status, at):
        order["status"] = status.value
        order["updatedAt"] = at

    def paid(self, order, attempt, at):
        """Count a successful attempt on its order."""
        order["paidPaise"] += attempt["amountPaise"]
        if order["status"] != OrderStatus.PAID.value:
            self.set_status(order, OrderStatus.PAID, at)
            order["paidAt"] = at
            order["paidAttemptId"] = attempt["attemptId"]
        order["updatedAt"] = at

    def online(
        self, order, created_at, status, attempt_id=None, paid_at=None, failure=None
    ):
        """A mock attempt with its provider reference and mock record.

        ``status`` is the attempt status. A ``SUCCESS`` is counted on the order.
        """
        attempt_id = attempt_id or new_id("att")
        suffix = _suffix(attempt_id)
        ref = f"mock_ord_{suffix}"
        ttl = self.settings["sessionTtlMinutes"]
        attempt = PaymentAttempt(
            attemptId=attempt_id,
            orderId=order["orderId"],
            channel=AttemptChannel.UPI_INTENT,
            amountPaise=order["amountPaise"],
            status=status,
            provider=PROVIDER,
            mode=MODE,
            providerOrderRef=ref,
            failureCode=failure,
            expiresAt=_shift(created_at, minutes=ttl),
            createdBy=order["profileId"],
            createdAt=created_at,
            updatedAt=paid_at or created_at,
        ).to_item()
        self.data["attempts"].append(attempt)
        ids = (self.tour_id, order["orderId"], attempt_id)
        self.lookup(lookup.provider_order_op(PROVIDER, ref, *ids))
        self.event(
            order,
            "ATTEMPT_CREATED",
            created_at,
            order["profileId"],
            ("OPEN", "IN_PROGRESS"),
            attemptId=attempt_id,
        )
        self.event(order, "ATTEMPT_PENDING", created_at, attemptId=attempt_id)

        record = {
            "providerOrderRef": ref,
            "amountPaise": order["amountPaise"],
            "status": "PENDING",
            "occurredAt": paid_at or created_at,
            "providerTxnRef": f"mock_txn_{suffix}",
            "utr": _digits(ref),
            "maskedVpa": mock_adapter.MASKED_PAYER_VPA,
        }
        if status == AttemptStatus.FAILED:
            record.update(status="FAILED", failureCode=failure)
        if status == AttemptStatus.SUCCESS:
            record.update(status="SUCCESS", succeedsAt=paid_at)
            attempt["providerTxnRef"] = record["providerTxnRef"]
            attempt["utr"] = record["utr"]
            attempt["maskedVpa"] = record["maskedVpa"]
            self.lookup(
                lookup.provider_txn_op(PROVIDER, record["providerTxnRef"], *ids)
            )
            self.lookup(lookup.utr_op(record["utr"], *ids))
        entry = self.mock(state.PAYMENT_PREFIX + ref, record)
        if status == AttemptStatus.SUCCESS:
            before = order["status"]
            self.paid(order, attempt, paid_at)
            self.successes.append((order, attempt, paid_at, entry))
            self.event(
                order,
                "PAYMENT_SUCCEEDED",
                paid_at,
                "GATEWAY",
                (before, order["status"]),
                attemptId=attempt_id,
            )
        return attempt, entry

    def failed_online(self, order, created_at, attempt_id=None):
        """A declined attempt; the order stays ``OPEN``."""
        attempt, _ = self.online(
            order, created_at, AttemptStatus.FAILED, attempt_id, failure="DECLINED"
        )
        self.event(
            order,
            "ATTEMPT_FAILED",
            created_at,
            "GATEWAY",
            ("IN_PROGRESS", "OPEN"),
            attemptId=attempt["attemptId"],
            failureCode="DECLINED",
        )

    def offline(self, order, method, paid_at):
        """Cash or a bank transfer recorded by staff."""
        attempt_id = new_id("att")
        reference = _digits(attempt_id)
        utr = reference if method == OfflineMethod.BANK_TRANSFER else None
        if method == OfflineMethod.CASH:
            reference = f"RCPT-{reference[:6]}"
        attempt = PaymentAttempt(
            attemptId=attempt_id,
            orderId=order["orderId"],
            channel=AttemptChannel.OFFLINE,
            amountPaise=order["amountPaise"],
            status=AttemptStatus.SUCCESS,
            offlineMethod=method,
            offlineReference=reference,
            paidOn=paid_at[:10],
            utr=utr,
            createdBy=ACTOR,
            createdAt=paid_at,
            updatedAt=paid_at,
        ).to_item()
        self.data["attempts"].append(attempt)
        self.paid(order, attempt, paid_at)
        self.event(
            order,
            "PAYMENT_SUCCEEDED",
            paid_at,
            move=("OPEN", "PAID"),
            attemptId=attempt_id,
            offlineMethod=method.value,
        )
        if utr:
            self.lookup(lookup.utr_op(utr, self.tour_id, order["orderId"], attempt_id))
            put = bank_targets.offline_op(self.tour_id, attempt)
            self.data["expected"].append(self.own(put["Put"]["Item"]))
        return attempt

    def refund(self, order, attempt, amount, mode, status):
        """A refund of a paid attempt, in its final state."""
        created = _iso(self.now - timedelta(hours=2))
        refund_id = new_id("rfd")
        outside = mode == RefundMode.OUTSIDE_GATEWAY
        failed = status == RefundStatus.FAILED
        item = PaymentRefund(
            refundId=refund_id,
            orderId=order["orderId"],
            attemptId=attempt["attemptId"],
            amountPaise=amount,
            mode=mode,
            reason="Simulated refund",
            requestedBy=ACTOR,
            status=status,
            reference=f"SIMRFD{_digits(refund_id)}" if outside else None,
            failureCode="GATEWAY_ERROR" if failed else None,
            sends=0 if outside else 1,
            createdAt=created,
            updatedAt=created,
        ).to_item()
        self.data["refunds"].append(item)
        order["refundSeq"] = order.get("refundSeq", 0) + 1
        order["updatedAt"] = created
        if not failed:
            order["refundedPaise"] += amount
        details = {"refundId": refund_id, "attemptId": attempt["attemptId"]}

        if outside:
            self.event(order, "REFUND_SUCCEEDED", created, **details)
            put = bank_targets.refund_op(self.tour_id, item)
            self.data["expected"].append(self.own(put["Put"]["Item"]))
            return item

        ref = f"mock_rfd_{_suffix(refund_id)}"
        item["providerRefundRef"] = ref
        resolves = _shift(created, seconds=self.settings["mock"]["refundDelaySeconds"])
        self.lookup(
            lookup.provider_refund_op(
                PROVIDER,
                ref,
                self.tour_id,
                order["orderId"],
                attempt["attemptId"],
                refund_id,
            )
        )
        self.mock(
            state.REFUND_PREFIX + ref,
            {
                "providerRefundRef": ref,
                "providerOrderRef": attempt["providerOrderRef"],
                "amountPaise": amount,
                "fails": failed,
                "createdAt": created,
                "resolvesAt": resolves,
            },
            shard_at=None if failed else resolves,
        )
        self.event(order, "REFUND_REQUESTED", created, **details)
        self.event(order, "REFUND_PENDING", created, "SYSTEM", **details)
        if failed:
            self.event(order, "REFUND_FAILED", resolves, "GATEWAY", **details)
            self.case(
                exceptions.REFUND_FAILED,
                order["orderId"],
                f"{refund_id}#1",
                {**details, "failureCode": "GATEWAY_ERROR"},
                resolves,
            )
        else:
            self.event(order, "REFUND_SUCCEEDED", resolves, "GATEWAY", **details)
        return item

    # -- settlements and bank statement --------------------------------------

    def settle(self, enabled):
        """Settle the successes before yesterday (IST); leave the rest to the job.

        A settlement is dated the day after its payments, as the mock reports them.
        """
        yesterday = self.now.astimezone(state.IST).date() - timedelta(days=1)
        days = {}
        for order, attempt, paid_at, entry in self.successes:
            day = _ist_day(paid_at)
            if enabled and day < yesterday:
                days.setdefault(day + timedelta(days=1), []).append((order, attempt))
                continue
            entry["settlesFrom"] = paid_at
            self.lookup(
                lookup.await_settlement_op(
                    self.tour_id, order["orderId"], attempt["attemptId"], paid_at
                )
            )
        for day in sorted(days):
            self._settlement(day, days[day])

    def _settlement(self, day, payments):
        settlement_id = new_id("stl")
        # Not the mock's own ``mock_stl_<date>``, which the daily fetch may still use.
        ref = f"mock_stl_{day:%Y%m%d}sim{_suffix(settlement_id)[-6:]}"
        expires = int((self.now + lookup.RETENTION).timestamp())
        totals = dict.fromkeys(("grossPaise", "feePaise", "taxPaise", "netPaise"), 0)
        for number, (order, attempt) in enumerate(payments, start=1):
            amount = attempt["amountPaise"]
            fees = self.settings["mock"]
            # The mock's own arithmetic, so fetched and simulated fees agree.
            line = mock_adapter._settlement_line(  # pylint: disable=protected-access
                {
                    "refKey": state.PAYMENT_PREFIX + attempt["providerOrderRef"],
                    "amountPaise": amount,
                    "providerTxnRef": attempt["providerTxnRef"],
                },
                fees,
            )
            for name in totals:
                totals[name] += getattr(line, name)
            attempt["settlementId"] = settlement_id
            attempt["settlementStatus"] = "SETTLED"
            self.data["settlements"].append(
                self.own(
                    {
                        "pk": f"SETTLEMENT#{settlement_id}",
                        "sk": f"LINE#{number:05d}",
                        "type": line.type.value,
                        "providerRef": line.providerRef,
                        **{name: getattr(line, name) for name in totals},
                        "orderId": order["orderId"],
                        "attemptId": attempt["attemptId"],
                        "result": "SETTLED",
                        "expiresAt": expires,
                    }
                )
            )
        self.data["settlements"].append(
            self.own(
                {
                    "pk": f"SETTLEMENT#{settlement_id}",
                    "sk": "META",
                    "gsi1pk": "SETTLEMENT#UNMATCHED",
                    "gsi1sk": day.isoformat(),
                    "settlementId": settlement_id,
                    "provider": PROVIDER,
                    "providerRef": ref,
                    "utr": _digits(ref),
                    "date": day.isoformat(),
                    "grossPaise": totals["grossPaise"],
                    "feesPaise": totals["feePaise"],
                    "taxPaise": totals["taxPaise"],
                    "netPaise": totals["netPaise"],
                    "bankMatchStatus": "UNMATCHED",
                    "createdAt": _iso(self.now),
                    "expiresAt": expires,
                }
            )
        )

    def statement(self, unrelated, rng):
        """Bank lines of the settlements, transfers and outside refunds, plus noise."""
        rows = self.data["bank_rows"]

        def row(day, kind, description, debit=0, credit=0):
            rows.append(
                {
                    "date": day,
                    "type": kind,
                    "description": description,
                    "debitPaise": debit,
                    "creditPaise": credit,
                }
            )

        for item in self.data["settlements"]:
            if item["sk"] == "META":
                row(
                    item["date"],
                    "NEFT CR",
                    f"NEFT {item['providerRef']} {item['utr']}",
                    credit=item["netPaise"],
                )
        for item in self.data["expected"]:
            if item["type"] == bank_targets.REFUND:
                row(
                    item["date"],
                    "NEFT DR",
                    f"Refund {item['reference']}",
                    debit=item["amountPaise"],
                )
            else:
                row(
                    item["date"],
                    "NEFT CR",
                    f"NEFT/{item['reference']}/Tour payment",
                    credit=item["amountPaise"],
                )
        noise = ("ATM withdrawal", "Bank charges", "Interest credit", "Shop purchase")
        for index in range(unrelated):
            day = (self.now - timedelta(days=rng.randint(2, 20))).date().isoformat()
            # Odd paise, so no amount of the simulation is equal to it.
            amount = rng.randint(100, 900) * 100 + 37
            description = f"{noise[index % len(noise)]} {index + 1}"
            if "credit" in description:
                row(day, "CR", description, credit=amount)
            else:
                row(day, "DR", description, debit=amount)
        rows.sort(key=lambda item: (item["date"], item["description"]))


def _participant(applicant, by_rider_id=False):
    """``participantType``, ``participantId`` and ``profileId`` of an order."""
    rider_id = applicant.get("riderId") if by_rider_id else None
    return {
        "participantType": "TOUR_RIDER" if rider_id else "APPLICANT",
        "participantId": rider_id or applicant["preRegistrationId"],
        "profileId": applicant["profileId"],
    }


def _activity_order(build, occurrence_id, activity, applicant, created_at):
    """An activity order with its guard, so the participant gets no second one."""
    order = build.order(
        created_at,
        purpose=OrderPurpose.ACTIVITY,
        title=activity["payment"].get("description") or activity["name"],
        amountPaise=activity["payment"]["amountPaise"],
        eventId=occurrence_id.split("#", 1)[0],
        occurrenceId=occurrence_id,
        activityId=activity["activityId"],
        createdBy=applicant["profileId"],
        **_participant(applicant),
    )
    guard = f"GUARD#{occurrence_id}#{activity['activityId']}#{order['participantId']}"
    build.data["guards"].append(
        {"orderId": guard, "sk": "GUARD", "ownerOrderId": order["orderId"]}
    )
    return order


def _paid_activities(build, config, data, rng):
    """An order for every record that a payment wrote, paid as the fee mix says.

    Returns the fee orders by method: ``[(order, paying attempt, record, earlier)]``.
    ``earlier`` is an unused attempt ID that sorts before the paying one.
    """
    activities = {a["activityId"]: a for a in data["event"]["activities"]}
    fee = fee_activity(data["event"]["activities"])
    applicants = {a["preRegistrationId"]: a for a in data["applicants"]}
    mix = config["payments"]["fee_payment_mix"]
    methods = [name for name in FEE_METHODS for _ in range(mix.get(name, 0))]
    rng.shuffle(methods)

    fee_orders = {name: [] for name in FEE_METHODS}
    for record in data["records"]:
        activity = activities[record["activityId"]]
        if record["outcome"] != "COMPLETED" or not event_payments.requires_payment(
            activity
        ):
            continue
        applicant = applicants[record["riderId"]]
        method = methods.pop() if activity is fee else UPI
        paid_at = record["timestamp"]
        order = _activity_order(
            build,
            record["occurrenceId"],
            activity,
            applicant,
            _shift(paid_at, minutes=-5),
        )
        record["paymentOrderId"] = order["orderId"]
        # Sorted, because an order's newest attempt is the one with the last ID.
        earlier, later = sorted((new_id("att"), new_id("att")))
        if method in (CASH, BANK_TRANSFER):
            attempt = build.offline(order, OfflineMethod(method), paid_at)
            record["method"] = "MANUAL"
            for entry in applicant["statusHistory"]:
                if entry.get("recordId") == record["recordId"]:
                    entry["source"] = "MANUAL"
        else:
            if method == UPI_AFTER_FAILURE:
                build.failed_online(order, _shift(paid_at, minutes=-4), earlier)
            attempt, _ = build.online(
                order,
                _shift(paid_at, minutes=-2),
                AttemptStatus.SUCCESS,
                later,
                paid_at=paid_at,
            )
        if activity is fee:
            fee_orders[method].append((order, attempt, record, earlier))
    return fee_orders


def _duplicate_payment(build, order, earlier):
    """The provider reports an earlier, given-up attempt as paid too."""
    created = _shift(order["createdAt"], minutes=1)
    paid_at = _shift(order["paidAt"], minutes=10)
    extra, _ = build.online(
        order, created, AttemptStatus.SUCCESS, earlier, paid_at=paid_at
    )
    build.event(
        order,
        "ATTEMPT_EXPIRED",
        _shift(created, minutes=1),
        "SYSTEM",
        ("IN_PROGRESS", "OPEN"),
        attemptId=earlier,
        failureCode="TIMEOUT",
    )
    order["flags"] = [OrderFlag.DUPLICATE.value]
    build.case(
        exceptions.DUPLICATE_PAYMENT,
        order["orderId"],
        extra["attemptId"],
        {"attemptId": extra["attemptId"]},
        paid_at,
    )


def _late_completion(build, order, attempt, record):
    order["flags"] = [OrderFlag.LATE_COMPLETION.value]
    record["lateCompletion"] = True
    build.case(
        exceptions.LATE_COMPLETION,
        order["orderId"],
        attempt["attemptId"],
        {"attemptId": attempt["attemptId"]},
        order["paidAt"],
    )


def _cases_and_refunds(build, payments, fee_orders, rng):
    """Exceptions and refunds, each on an order of its own."""
    online = list(fee_orders[UPI])
    offline = fee_orders[CASH] + fee_orders[BANK_TRANSFER]
    rng.shuffle(online)
    rng.shuffle(offline)

    cases = payments.get("exceptions") or {}
    for _ in range(cases.get("duplicate", 0)):
        order, _attempt, _record, earlier = online.pop()
        _duplicate_payment(build, order, earlier)
    for _ in range(cases.get("late_completion", 0)):
        _late_completion(build, *online.pop()[:3])

    wanted = payments.get("refunds") or {}
    for kind in REFUND_KINDS:
        for _ in range(wanted.get(kind, 0)):
            outside = kind == "outside_gateway"
            order, attempt, *_ = (offline if outside else online).pop()
            amount = order["paidPaise"]
            if kind != "gateway_full":
                amount //= _PARTIAL_DIVISOR
            build.refund(
                order,
                attempt,
                amount,
                RefundMode.OUTSIDE_GATEWAY if outside else RefundMode.GATEWAY,
                (
                    RefundStatus.FAILED
                    if kind == "gateway_failed"
                    else RefundStatus.SUCCESS
                ),
            )


def _unpaid_fees(build, payments, data, rng):
    """``CONFIRMED`` applicants whose fee payment has not succeeded (yet)."""
    mix = payments.get("confirmed_mix") or {}
    fee = fee_activity(data["event"]["activities"])
    confirmed = [a for a in data["applicants"] if a["status"] == "CONFIRMED"]
    rng.shuffle(confirmed)
    occurrence_id = data["occurrence"]["occurrenceId"]
    now = build.now

    def next_order(created_at):
        return _activity_order(build, occurrence_id, fee, confirmed.pop(), created_at)

    for _ in range(mix.get("FAILED", 0)):
        confirmed_at = confirmed[-1]["confirmedAt"]
        order = next_order(_shift(confirmed_at, hours=1))
        build.failed_online(order, order["createdAt"])

    for _ in range(mix.get("PENDING", 0)):
        created = _iso(now - timedelta(minutes=5))
        order = next_order(created)
        attempt, entry = build.online(order, created, AttemptStatus.PENDING)
        build.set_status(order, OrderStatus.IN_PROGRESS, created)
        # The mock has the money; the poller finds out and completes the payment.
        succeeded = _iso(now - timedelta(minutes=4))
        entry["record"].update(
            status="SUCCESS", succeedsAt=succeeded, occurredAt=succeeded
        )
        entry["settlesFrom"] = succeeded
        ids = (build.tour_id, order["orderId"], attempt["attemptId"])
        build.lookup(
            lookup.watch_attempt_op(*ids, 0),
            nextCheckAt=_iso(now),
            createdAt=created,
        )

    for _ in range(mix.get("UNKNOWN", 0)):
        hours = build.settings["pollLimitHours"] + 1
        created = _iso(now - timedelta(hours=hours))
        order = next_order(created)
        attempt, _ = build.online(order, created, AttemptStatus.UNKNOWN)
        given_up = _iso(now - timedelta(minutes=30))
        attempt["updatedAt"] = order["updatedAt"] = given_up
        build.event(
            order,
            "ATTEMPT_UNKNOWN",
            given_up,
            "SYSTEM",
            ("IN_PROGRESS", "OPEN"),
            attemptId=attempt["attemptId"],
        )
        build.case(
            exceptions.UNKNOWN_ATTEMPT,
            order["orderId"],
            attempt["attemptId"],
            {"attemptId": attempt["attemptId"]},
            given_up,
        )


def _request_orders(build, payments, data, anchor_date, rng):
    """Payment requests in every state."""
    now = build.now
    created = _iso(now - timedelta(days=5))
    for request in payments.get("requests") or []:
        statuses = set(request["participant_statuses"])
        available = [a for a in data["applicants"] if a["status"] in statuses]
        outcomes = [
            name
            for name in REQUEST_OUTCOMES
            for _ in range(request["outcome_mix"].get(name, 0))
        ]
        open_until = datetime.combine(
            anchor_date + timedelta(days=int(request["expires_offset_days"])),
            datetime.min.time(),
            tzinfo=timezone.utc,
        ) + timedelta(hours=18)
        paid_count = 0
        for applicant, outcome in zip(rng.sample(available, len(outcomes)), outcomes):
            expires = (
                _iso(now - timedelta(days=1))
                if outcome == "EXPIRED"
                else _iso(open_until)
            )
            order = build.order(
                created,
                purpose=OrderPurpose.REQUEST,
                title=request["title"],
                amountPaise=request["amount_paise"],
                expiresAt=expires,
                createdBy=ACTOR,
                **_participant(applicant, by_rider_id=True),
            )
            if outcome == "OPEN":
                build.lookup(
                    lookup.watch_expiry_op(build.tour_id, order["orderId"], expires)
                )
            elif outcome == "PAID":
                # Every other one is old enough to be in a simulated settlement.
                age = timedelta(hours=1) if paid_count % 2 else timedelta(days=3)
                paid_at = _iso(now - age)
                paid_count += 1
                build.online(
                    order,
                    _shift(paid_at, minutes=-2),
                    AttemptStatus.SUCCESS,
                    paid_at=paid_at,
                )
            elif outcome == "CANCELLED":
                at = _shift(created, days=1)
                build.set_status(order, OrderStatus.CANCELLED, at)
                order.update(cancelledBy=ACTOR, cancelReason="Simulated cancellation")
                build.event(order, "REQUEST_CANCELLED", at, move=("OPEN", "CANCELLED"))
            else:
                build.set_status(order, OrderStatus.EXPIRED, expires)
                build.event(
                    order, "ORDER_EXPIRED", expires, "SYSTEM", ("OPEN", "EXPIRED")
                )


def _lock_activities(data, orders):
    """An activity with an order can no longer change its payment."""
    activity_orders = [o for o in orders if o["purpose"] == "ACTIVITY"]
    if not activity_orders:
        return
    data["event"]["paymentLockedActivityIds"] = sorted(
        {o["activityId"] for o in activity_orders}
    )
    data["event"]["paymentLockedAt"] = min(o["createdAt"] for o in activity_orders)


def build_tour_payment_data(
    config, registration_data, settings, anchor_date, rng, now=None
):
    """Every payment item of the scenario (no AWS calls).

    ``registration_data`` is the result of ``build_tour_registration_data``. It is
    completed in place: records written by a payment get ``paymentOrderId`` (and
    ``MANUAL`` when paid offline), the event gets the payment lock and the tour is
    enabled for payments. ``settings`` is ``PAYMENT/SETTINGS`` over its defaults.
    """
    payments = config["payments"]
    tour_id = config["tour"]["tour_id"]
    # The layer's key builders need the table names; only the items are used.
    stack_name = (config.get("aws") or {}).get("stack_name", "dev")
    configure_environment(stack_name)
    build = _Builder(tour_id, settings, now or datetime.now(timezone.utc))

    fee_orders = _paid_activities(build, config, registration_data, rng)
    _cases_and_refunds(build, payments, fee_orders, rng)
    _unpaid_fees(build, payments, registration_data, rng)
    _request_orders(build, payments, registration_data, anchor_date, rng)
    build.settle((payments.get("settlements") or {}).get("enabled", False))
    statement = payments.get("bank_statement") or {}
    if statement.get("enabled"):
        build.statement(int(statement.get("unrelated_lines", 0)), rng)

    _lock_activities(registration_data, build.data["orders"])
    if payments.get("enable_tour"):
        registration_data["tour_update"]["paymentsEnabled"] = True
    return build.data


def table_items(data):
    """The items of the tour's ``Payment`` table."""
    names = ("guards", "orders", "attempts", "refunds", "timeline")
    return [item for name in names for item in data[name]]


def reconciliation_items(data):
    """The items of ``PaymentReconciliation``."""
    names = ("exceptions", "expected", "settlements")
    return [item for name in names for item in data[name]]


def write_bank_csv(rows, path):
    """The statement in the ``DEFAULT`` bank format, for a manual upload."""
    headers = BANK_CSV_FORMAT_DEFAULT["headers"]
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            headers[name] for name in ("date", "type", "description", "debit", "credit")
        )
        for row in rows:
            writer.writerow(
                (
                    date.fromisoformat(row["date"]).strftime("%d/%m/%Y"),
                    row["type"],
                    row["description"],
                    rupees(row["debitPaise"]) if row["debitPaise"] else "",
                    rupees(row["creditPaise"]) if row["creditPaise"] else "",
                )
            )


# ============================================================================
# DYNAMODB
# ============================================================================


def configure_environment(stack_name):
    """The table names the payments layer reads from the environment."""
    os.environ["STACK_NAME"] = stack_name
    os.environ["PAYMENT_LOOKUP_TABLE"] = f"{stack_name}-PaymentLookup"
    os.environ["PAYMENT_RECONCILIATION_TABLE"] = f"{stack_name}-PaymentReconciliation"


def _put_all(table, items):
    with table.batch_writer() as batch:
        for item in items:
            batch.put_item(Item=item)


def load_payment_data(dynamodb, stack_name, tour_id, data):
    """Write the payment items and return the counts per table.

    Run it after the event and records are loaded. ``PaymentLookup`` comes last: its
    work items make the status poller act.
    """
    configure_environment(stack_name)
    tables = (
        (f"{stack_name}-Payment-{tour_id}", table_items(data)),
        (f"{stack_name}-PaymentReconciliation", reconciliation_items(data)),
    )
    for name, items in tables:
        _put_all(dynamodb.Table(name), items)
    for entry in data["mock_records"]:
        shard_at = entry["settlesFrom"]
        state.save(
            entry["key"],
            entry["record"],
            succeeds_at=state.from_iso(shard_at) if shard_at else None,
        )
    lookup_name = f"{stack_name}-PaymentLookup"
    _put_all(dynamodb.Table(lookup_name), data["lookups"])
    counts = {name: len(items) for name, items in tables}
    counts[lookup_name] = len(data["lookups"]) + len(data["mock_records"])
    return counts


def _delete_matching(table, key_names, condition=None):
    """Delete the items that meet ``condition`` (all without one)."""
    names = {f"#k{index}": name for index, name in enumerate(key_names)}
    query = {
        "ProjectionExpression": ", ".join(names),
        "ExpressionAttributeNames": names,
    }
    if condition is not None:
        query["FilterExpression"] = condition
    keys = []
    while True:
        page = table.scan(**query)
        keys.extend(page.get("Items", []))
        if "LastEvaluatedKey" not in page:
            break
        query["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    with table.batch_writer() as batch:
        for key in keys:
            batch.delete_item(Key=key)
    return len(keys)


def clean_payment_data(dynamodb, stack_name, tour_id):
    """Delete the tour's payment data and return the counts per table.

    All of the ``Payment`` table and the tour's ``PaymentLookup`` items; from
    ``PaymentReconciliation`` only what the simulation wrote.
    """
    ours = Attr("tourId").eq(tour_id)
    return {
        "Payment": _delete_matching(
            dynamodb.Table(f"{stack_name}-Payment-{tour_id}"), ("orderId", "sk")
        ),
        "PaymentLookup": _delete_matching(
            dynamodb.Table(f"{stack_name}-PaymentLookup"), ("refKey",), ours
        ),
        "PaymentReconciliation": _delete_matching(
            dynamodb.Table(f"{stack_name}-PaymentReconciliation"),
            ("pk", "sk"),
            ours & Attr("source").eq(SOURCE),
        ),
    }
