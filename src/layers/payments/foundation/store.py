"""Table names and transactional writes of the payment records."""

from typing import Any, Dict, List

from botocore.exceptions import ClientError

from dynamodb_utils import (
    get_tour_table_name,
    shared_table_name,
    transact_write,
    transaction_cancel_reasons,
)

from foundation.errors import PaymentError

# Cancellation codes that mean somebody else changed a record first.
_CONFLICTS = {"None", "ConditionalCheckFailed", "TransactionConflict"}

Operation = Dict[str, Any]


def payment_table(tour_id: str) -> str:
    """Physical name of the tour's ``Payment`` table."""
    return get_tour_table_name("Payment", tour_id)


def lookup_table() -> str:
    """Physical name of ``PaymentLookup``."""
    return shared_table_name("PAYMENT_LOOKUP_TABLE")


def state_changed() -> PaymentError:
    """The record is no longer in the expected state."""
    return PaymentError(
        "PAYMENT_STATE_CHANGED", "The payment changed; reload and try again"
    )


def try_commit(operations: List[Operation]) -> bool:
    """Write all operations, or nothing and ``False`` when a condition failed."""
    try:
        transact_write(operations)
    except ClientError as error:
        reasons = transaction_cancel_reasons(error)
        if not reasons or not set(reasons) <= _CONFLICTS:
            raise
        return False
    return True


def commit(operations: List[Operation]) -> None:
    """``try_commit`` that raises ``409 PAYMENT_STATE_CHANGED``."""
    if not try_commit(operations):
        raise state_changed()
