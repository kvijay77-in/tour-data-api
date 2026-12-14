"""Parsing of a bank statement CSV. The whole file is read before anything is applied.

Amounts in decimal rupees become integer paise through ``Decimal``, never a float.
"""

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

MAX_DESCRIPTION_LENGTH = 500
MAX_TYPE_LENGTH = 100
MAX_STORED_ERRORS = 200
MAX_PAISE = 10**14

_ISO_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})(T.*)?")
_DATE_CODES = (
    ("YYYY", "%Y"),
    ("YY", "%y"),
    ("MMM", "%b"),
    ("MM", "%m"),
    ("DD", "%d"),
)

Row = Dict[str, Any]


class _RowError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class ParsedStatement:
    """The rows of a file, or why it is rejected."""

    rows: List[Row] = field(default_factory=list)
    errors: List[Dict[str, Any]] = field(default_factory=list)
    error_count: int = 0

    def add_error(self, row: int, code: str, message: str) -> None:
        """``row`` 0 is the whole file. Only the first errors are kept."""
        self.error_count += 1
        if len(self.errors) < MAX_STORED_ERRORS:
            self.errors.append({"row": row, "code": code, "message": message})


def rejected(code: str, message: str) -> ParsedStatement:
    """A file that is rejected as a whole."""
    parsed = ParsedStatement()
    parsed.add_error(0, code, message)
    return parsed


def parse_date(text: str, date_formats: List[str]) -> str:
    """``YYYY-MM-DD`` of a date in one of the formats, or ISO 8601."""
    iso = _ISO_DATE.fullmatch(text)
    try:
        if iso:
            return date.fromisoformat(iso.group(1)).isoformat()
    except ValueError as error:
        raise _RowError("INVALID_DATE", "The date does not exist") from error
    for date_format in date_formats:
        pattern = date_format
        for token, code in _DATE_CODES:
            pattern = pattern.replace(token, code)
        try:
            return datetime.strptime(text, pattern).date().isoformat()
        except ValueError:
            continue
    raise _RowError("INVALID_DATE", "The date is not in a format of this mapping")


def parse_paise(text: str, decimal_separator: str) -> int:
    """Paise of an amount in rupees; blank is 0.

    Thousands separators are accepted only in their places, so an amount written with
    the other decimal separator is rejected instead of being read 100 times too large.
    """
    value = text.strip()
    if not value:
        return 0
    decimal = re.escape(decimal_separator)
    thousands = re.escape("," if decimal_separator == "." else ".")
    # Plain digits, Western groups (1,234,567) or Indian groups (12,34,567).
    whole = (
        rf"(?:\d+|\d{{1,3}}(?:{thousands}\d{{3}})+|"
        rf"\d{{1,2}}(?:{thousands}\d{{2}})*{thousands}\d{{3}})"
    )
    if not re.fullmatch(rf"{whole}(?:{decimal}\d{{1,2}})?", value):
        raise _RowError("INVALID_AMOUNT", "The amount is not a positive number")
    plain = value.replace("," if decimal_separator == "." else ".", "")
    paise = int(Decimal(plain.replace(decimal_separator, ".")) * 100)
    if paise > MAX_PAISE:
        raise _RowError("INVALID_AMOUNT", "The amount is too large")
    return paise


def references(description: str, patterns: Dict[str, Any]) -> List[str]:
    """The references the patterns find: settlement IDs first, then UTRs.

    A pattern with a group yields its first group, otherwise the whole match.
    """
    found: List[str] = []
    for pattern in [*patterns.get("settlementId", {}).values(), patterns["utr"]]:
        for match in re.finditer(pattern, description):
            value = match.group(1) if match.re.groups else match.group(0)
            if value and value not in found:
                found.append(value)
    return found


def _columns(header: List[str], names: Dict[str, str]) -> Optional[Dict[str, int]]:
    """``column -> position``, ``None`` when a column is missing."""
    cells = [cell.strip().lower() for cell in header]
    wanted = {column: name.strip().lower() for column, name in names.items()}
    if not all(name in cells for name in wanted.values()):
        return None
    return {column: cells.index(name) for column, name in wanted.items()}


def _row(cells: List[str], columns: Dict[str, int], fmt: Dict[str, Any]) -> Row:
    values = {column: cells[index].strip() for column, index in columns.items()}
    if len(values["description"]) > MAX_DESCRIPTION_LENGTH:
        raise _RowError("MALFORMED_ROW", "The description is too long")
    if len(values["type"]) > MAX_TYPE_LENGTH:
        raise _RowError("MALFORMED_ROW", "The transaction type is too long")
    day = parse_date(values["date"], fmt["dateFormats"])
    debit = parse_paise(values["debit"], fmt["decimalSeparator"])
    credit = parse_paise(values["credit"], fmt["decimalSeparator"])
    if bool(debit) == bool(credit):
        raise _RowError("INVALID_AMOUNT", "A row must have a debit or a credit")
    found = references(values["description"], fmt["referencePatterns"])
    return {
        "date": day,
        "type": values["type"],
        "description": values["description"],
        "debitPaise": debit,
        "creditPaise": credit,
        "extractedRef": found[0] if found else None,
        "references": found,
    }


def _records(text: str, delimiter: str) -> Tuple[List[List[str]], bool]:
    """``(records, whether all of the text could be read)``."""
    records: List[List[str]] = []
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    try:
        for record in reader:
            records.append(record)
    except csv.Error:
        return records, False
    return records, True


def parse(data: bytes, fmt: Dict[str, Any]) -> ParsedStatement:
    """Read a file with a format. ``row`` numbers count from the line after the header."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return rejected("INVALID_ENCODING", "The file is not UTF-8 text")
    if "\x00" in text:
        return rejected("INVALID_ENCODING", "The file is not UTF-8 text")

    records, complete = _records(text, fmt["delimiter"])
    index = fmt["headerRowIndex"]
    if len(records) <= index:
        if not complete:
            return rejected("MALFORMED_ROW", "The file is not valid CSV")
        return rejected("EMPTY_FILE", "The file has no rows")
    header = records[index]
    columns = _columns(header, fmt["headers"])
    if columns is None:
        return rejected("INVALID_HEADER", "The header row misses a column")

    parsed = ParsedStatement()
    for number, cells in enumerate(records[index + 1 :], start=1):
        if not any(cell.strip() for cell in cells):
            continue
        # A missing cell, or an unquoted delimiter that shifted the columns.
        if len(cells) <= max(columns.values()) or any(
            cell.strip() for cell in cells[len(header) :]
        ):
            parsed.add_error(number, "MALFORMED_ROW", "The number of cells is wrong")
            continue
        try:
            parsed.rows.append({"row": number, **_row(cells, columns, fmt)})
        except _RowError as error:
            parsed.add_error(number, error.code, error.message)

    if not complete:
        parsed.add_error(
            len(records) - index, "MALFORMED_ROW", "The file is not valid CSV"
        )
    if not parsed.rows and not parsed.errors:
        return rejected("EMPTY_FILE", "The file has no rows")
    return parsed
