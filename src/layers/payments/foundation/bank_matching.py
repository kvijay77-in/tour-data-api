"""Automatic matching of the new lines of a statement.

A credit is matched to a settlement or to offline bank transfers, a debit to refunds
made outside the gateway. All reference matches are made before any suggestion, so a
suggestion never offers a target that another line names.
"""

import re
from datetime import date
from typing import Any, Dict, List, Sequence

from foundation.bank_targets import OFFLINE_ATTEMPT, REFUND, SETTLEMENT

MATCHED = "MATCHED"
SUGGESTED = "SUGGESTED"
UNMATCHED = "UNMATCHED"

DATE_WINDOW_DAYS = 3
# A shorter reference is too likely to appear in a description by chance.
MIN_REFERENCE_LENGTH = 6
# Keeps a line and its claims inside one transaction.
MAX_TARGETS = 50
MAX_SUGGESTIONS = 10

Record = Dict[str, Any]


def _near(first: str, second: str) -> bool:
    return (
        abs((date.fromisoformat(first) - date.fromisoformat(second)).days)
        <= DATE_WINDOW_DAYS
    )


def _names(line: Record, candidate: Record) -> bool:
    """The line's description has a reference of the candidate."""
    extracted = {value.lower() for value in line.get("references", [])}
    for reference in candidate["references"]:
        if len(reference) < MIN_REFERENCE_LENGTH:
            continue
        if reference.lower() in extracted or re.search(
            rf"(?<![A-Za-z0-9]){re.escape(reference)}(?![A-Za-z0-9])",
            line["description"],
            re.IGNORECASE,
        ):
            return True
    return False


def _amount(line: Record) -> int:
    return line["creditPaise"] or line["debitPaise"]


def _of_type(candidates: Sequence[Record], *types: str) -> List[Record]:
    return [c for c in candidates if c["type"] in types and not c["claimed"]]


def _reference_match(line: Record, candidates: Sequence[Record]) -> List[Record]:
    """The targets the line names whose amounts add up to it."""
    amount = _amount(line)
    if line["creditPaise"]:
        for settlement in _of_type(candidates, SETTLEMENT):
            if (
                settlement["amountPaise"] == amount
                and _near(settlement["date"], line["date"])
                and _names(line, settlement)
            ):
                return [settlement]
    kind = OFFLINE_ATTEMPT if line["creditPaise"] else REFUND
    named = [c for c in _of_type(candidates, kind) if _names(line, c)]
    total = sum(candidate["amountPaise"] for candidate in named)
    return named if total == amount and len(named) <= MAX_TARGETS else []


def _suggestions(line: Record, candidates: Sequence[Record]) -> List[Record]:
    """Targets of the same amount within the date window."""
    types = (SETTLEMENT, OFFLINE_ATTEMPT) if line["creditPaise"] else (REFUND,)
    return [
        candidate
        for candidate in _of_type(candidates, *types)
        if candidate["amountPaise"] == _amount(line)
        and _near(candidate["date"], line["date"])
    ][:MAX_SUGGESTIONS]


def match(lines: List[Record], candidates: List[Record]) -> None:
    """Set ``matchStatus``, ``targets`` and ``suggestions`` on each line.

    A matched candidate is marked ``claimed``, so no later line takes it.
    """
    for line in lines:
        targets = _reference_match(line, candidates)
        for target in targets:
            target["claimed"] = True
        line["targets"] = targets
        line["matchStatus"] = MATCHED if targets else UNMATCHED
        line["suggestions"] = []
    for line in lines:
        if line["matchStatus"] == UNMATCHED:
            line["suggestions"] = _suggestions(line, candidates)
            if line["suggestions"]:
                line["matchStatus"] = SUGGESTED
