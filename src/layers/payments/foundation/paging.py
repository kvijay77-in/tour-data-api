"""Order and exception lists: newest first, with an opaque ``nextToken``."""

import base64
import binascii
import json
from typing import Any, Dict, Iterable, List, Optional, Tuple

from validation import ValidationError

Record = Dict[str, Any]


def _age(item: Record, id_field: str) -> Tuple[str, str]:
    return item["createdAt"], item[id_field]


def newest_first(items: Iterable[Record], id_field: str = "orderId") -> List[Record]:
    """Records by creation, the latest first. ``id_field`` breaks ties."""
    return sorted(items, key=lambda item: _age(item, id_field), reverse=True)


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
    items: List[Record],
    limit: int,
    after: Optional[Tuple[str, str]],
    id_field: str = "orderId",
) -> Tuple[List[Record], Optional[str]]:
    """``(records of this page, nextToken)`` of a ``newest_first`` list."""
    if after:
        items = [item for item in items if _age(item, id_field) < after]
    found = items[:limit]
    if len(items) <= limit:
        return found, None
    position = json.dumps(_age(found[-1], id_field)).encode()
    return found, base64.urlsafe_b64encode(position).decode()
