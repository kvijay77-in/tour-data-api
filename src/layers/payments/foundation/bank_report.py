"""The reconciliation report of the bank statement lines of a period."""

import csv
import io
from typing import Any, Dict

from validation import ValidationError

from foundation import bank_lines, paging
from foundation.bank_matching import MATCHED, SUGGESTED, UNMATCHED
from foundation.csv_format import cell, rupees

FORMATS = ("json", "csv")
CSV_COLUMNS = (
    "lineId",
    "uploadId",
    "row",
    "date",
    "type",
    "description",
    "debit",
    "credit",
    "extractedRef",
    "matchStatus",
    "matchedTo",
)
_GROUPS = {
    MATCHED: "matched",
    bank_lines.MANUAL: "matched",
    UNMATCHED: "unmatched",
    SUGGESTED: "unmatched",
    bank_lines.IGNORED: "ignored",
}

Record = Dict[str, Any]


def filters_of(query: Dict[str, str]) -> Dict[str, str]:
    """The required ``from`` and ``to``, and the ``format`` (``json`` or ``csv``)."""
    found = bank_lines.date_range(query)
    if set(found) != {"from", "to"}:
        raise ValidationError("from and to are required")
    found["format"] = query.get("format") or "json"
    if found["format"] not in FORMATS:
        raise ValidationError("format must be json or csv")
    return found


def _empty() -> Dict[str, Any]:
    return {
        name: {"count": 0, "amountPaise": 0}
        for name in ("matched", "unmatched", "ignored")
    }


def report(first: str, last: str) -> Dict[str, Any]:
    """Totals of the lines by transaction date.

    ``shortPaise`` is what matched lines brought less than their targets (for a debit:
    paid out less), ``excessPaise`` what they had more.
    """
    totals = {"credits": _empty(), "debits": _empty()}
    short = excess = 0
    for line in bank_lines.find_lines({"from": first, "to": last}):
        credit = int(line["creditPaise"])
        amount = credit or int(line["debitPaise"])
        group = totals["credits" if credit else "debits"][_GROUPS[line["matchStatus"]]]
        group["count"] += 1
        group["amountPaise"] += amount
        if line["matchStatus"] in bank_lines.HAS_MATCH:
            difference = amount - int(line.get("expectedPaise", amount))
            short += max(-difference, 0)
            excess += max(difference, 0)
    return {
        "from": first,
        "to": last,
        **totals,
        "shortPaise": short,
        "excessPaise": excess,
    }


def export_csv(first: str, last: str) -> str:
    """One row for each line of the period, the latest first, amounts in rupees."""
    lines = bank_lines.find_lines({"from": first, "to": last})
    keyed = [{**line, "createdAt": line["date"]} for line in lines]
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(CSV_COLUMNS)
    for line in paging.newest_first(keyed, "lineId"):
        row = {
            **bank_lines.view(line),
            "debit": rupees(line["debitPaise"]),
            "credit": rupees(line["creditPaise"]),
            "matchedTo": " ".join(
                f"{target['type']}:{target['id']}" for target in line["matchedTo"]
            ),
        }
        writer.writerow([cell(row.get(column)) for column in CSV_COLUMNS])
    return buffer.getvalue()
