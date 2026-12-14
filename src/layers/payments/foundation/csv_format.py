"""Cells of the CSV files the payment APIs return."""

from typing import Any

# A spreadsheet runs a cell that starts with one of these as a formula.
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def cell(value: Any) -> str:
    """The value as text that no spreadsheet runs."""
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(_FORMULA_STARTS) else text


def rupees(paise: Any) -> str:
    """Paise as rupees, such as ``1500.00``."""
    amount = int(paise or 0)
    return f"{amount // 100}.{amount % 100:02d}"
