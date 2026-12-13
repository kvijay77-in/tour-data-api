"""Items of the Payment tour table and their sparse indexes."""

from foundation.models import (
    AttemptChannel,
    OrderPurpose,
    PaymentAttempt,
    PaymentEvent,
    PaymentOrder,
    PaymentRefund,
    PaymentReversal,
    RefundMode,
    ReversalType,
)
from tour_provisioning import TOUR_TABLE_DEFINITIONS

ORDER = PaymentOrder(
    orderId="ord_1",
    tourId="TOT-2027",
    purpose=OrderPurpose.ACTIVITY,
    participantType="APPLICANT",
    participantId="P1",
    profileId="profile-1",
    title="Tour fee",
    amountPaise=100,
    occurrenceId="EVT#2026-12-01#1",
    activityId="ACT-1",
)
OTHERS = [
    PaymentAttempt("att_1", "ord_1", AttemptChannel.UPI_INTENT, 100),
    PaymentRefund(
        "rfd_1", "ord_1", "att_1", 100, RefundMode.GATEWAY, "reason", "staff-1"
    ),
    PaymentReversal("rev_1", "ord_1", "att_1", ReversalType.DISPUTE, 100, "now"),
    PaymentEvent("ord_1", "ORDER_CREATED", "SYSTEM", toStatus="OPEN"),
]


def _index_keys():
    return {
        index["IndexName"]: {key["AttributeName"] for key in index["KeySchema"]}
        for index in TOUR_TABLE_DEFINITIONS["Payment"]["GlobalSecondaryIndexes"]
    }


def test_order_item_is_in_every_index():
    item = ORDER.to_item()
    assert item["sk"] == "ORDER"
    assert item["status"] == "OPEN"
    assert item["purpose"] == "ACTIVITY"
    assert item["activityKey"] == "EVT#2026-12-01#1#ACT-1"
    assert "notes" not in item
    for keys in _index_keys().values():
        assert keys <= set(item)


def test_other_items_stay_out_of_the_indexes():
    for record in OTHERS:
        item = record.to_item()
        assert item["orderId"] == "ord_1"
        for name, keys in _index_keys().items():
            assert not keys <= set(item), (item["sk"], name)


def test_sort_keys_and_timeline_names():
    attempt, refund, reversal, event = [record.to_item() for record in OTHERS]
    assert attempt["sk"] == "ATTEMPT#att_1"
    assert attempt["attemptStatus"] == "INITIATED"
    assert refund["sk"] == "REFUND#rfd_1"
    assert reversal["sk"] == "REVERSAL#rev_1"
    assert event["sk"] == f"EVT#{event['at']}#0000"
    assert event["to"] == "OPEN"
    assert "toStatus" not in event and "from" not in event
