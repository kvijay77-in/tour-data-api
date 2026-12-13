"""Order lists: newest first, with an opaque ``nextToken``."""

import base64
import binascii
import json
from typing import Any, Dict, Iterable, List, Optional, Tuple

from validation import ValidationError

Record = Dict[str, Any]


def _age(order: Record) -> Tuple[str, str]:
    return order["createdAt"], order["orderId"]


def newest_first(orders: Iterable[Record]) -> List[Record]:
    """Order records by creation, the latest first."""
    return sorted(orders, key=_age, reverse=True)


def decode_token(token: Optional[str]) -> Optional[Tuple[str, str]]:
    """The position after which a ``nextToken`` continues, ``None`` for the start."""
    if not token:
        return None
    try:
        created_at, order_id = json.loads(base64.urlsafe_b64decode(token.encode()))
        return str(created_at), str(order_id)
    except (binascii.Error, ValueError, TypeError) as error:
        raise ValidationError("nextToken is not valid") from error


def page(
    orders: List[Record], limit: int, after: Optional[Tuple[str, str]]
) -> Tuple[List[Record], Optional[str]]:
    """``(orders of this page, nextToken)`` of a ``newest_first`` list."""
    if after:
        orders = [order for order in orders if _age(order) < after]
    found = orders[:limit]
    if len(orders) <= limit:
        return found, None
    position = json.dumps(_age(found[-1])).encode()
    return found, base64.urlsafe_b64encode(position).decode()
