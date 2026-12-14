"""Bank statement CSV: formats, parsing, uploads, matching, line actions and the report."""

# pylint: disable=unused-argument  # fixtures set up the world

import hashlib
import importlib.util
from urllib.parse import quote

import boto3
import pytest

from foundation import bank_csv, bank_matching, bank_uploads, notify
from foundation.defaults import BANK_CSV_FORMAT_DEFAULT

# pylint: disable-next=unused-import  # _world and _bridge are fixtures
from tests.test_payments_event_bridge import _attempts, _bridge
from tests.test_payments_offline_requests import _activity_body, _handler, offline
from tests.test_payments_refunds import _refund, _stored

# pylint: disable-next=unused-import  # _world is the "world" fixture
from tests.test_payments_orders import FUNCTIONS, TOUR, _call, _world

FORMATS = _handler("list_bank_formats")
PUT_FORMAT = _handler("put_bank_format")
PRESIGN = _handler("presign_bank_upload")
UPLOADS = _handler("list_bank_uploads")
UPLOAD = _handler("get_bank_upload")
LINES = _handler("list_bank_lines")
MATCH = _handler("match_bank_line")
UNMATCH = _handler("unmatch_bank_line")
IGNORE = _handler("ignore_bank_line")
EXCEPTIONS = _handler("list_payment_exceptions")
BUCKET = "o-payments-data"
HEADER = "date,transaction type,description,debit amount,credit amount\n"
ADMIN = "ADMINISTRATOR"
SETTLEMENT_UTR = "512345678901"
REPORT_DAYS = {"from": "2026-03-01", "to": "2026-03-31"}


def _module(name):
    spec = importlib.util.spec_from_file_location(name, FUNCTIONS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PROCESS = _module("process_bank_upload").lambda_handler
FAILURE = _module("process_bank_upload_failure").lambda_handler
REPORT = _module("get_reconciliation_report").lambda_handler


@pytest.fixture(name="bank")
def _bank(bridge, monkeypatch):
    monkeypatch.setenv("PAYMENTS_DATA_BUCKET", BUCKET)
    monkeypatch.setattr(bank_uploads, "_clients", {})
    boto3.client("s3").create_bucket(Bucket=BUCKET)
    return bridge


def _api(handler, path=None, body=None, query=None, groups=ADMIN):
    return _call(handler, "staff", path, body, query=query, groups=groups)


def _event(upload_id):
    return {"detail": {"object": {"key": quote(f"bank-uploads/{upload_id}.csv")}}}


def _presign(content, format_id="DEFAULT"):
    body = {
        "formatId": format_id,
        "fileName": "march.csv",
        "sha256": hashlib.sha256(content).hexdigest(),
    }
    return _api(PRESIGN, body=body)


def _upload(text, format_id="DEFAULT"):
    """Upload and process a file; the upload as the API returns it."""
    content = text if isinstance(text, bytes) else text.encode()
    status, data = _presign(content, format_id)
    assert status == 200, data
    boto3.client("s3").put_object(
        Bucket=BUCKET, Key=f"bank-uploads/{data['uploadId']}.csv", Body=content
    )
    PROCESS(_event(data["uploadId"]), None)
    return _api(UPLOAD, {"uploadId": data["uploadId"]})[1]


def _statement(*rows):
    return HEADER + "".join(f"{row}\n" for row in rows)


def _lines(upload=None, **query):
    if upload:
        query["uploadId"] = upload["uploadId"]
    status, data = _api(LINES, query=query or None)
    assert status == 200, data
    return {line["row"]: line for line in data["lines"]}


def _settlement(world, net=146460, day="2026-03-10", key="stl_one"):
    world.Table("o-reconciliation").put_item(
        Item={
            "pk": f"SETTLEMENT#{key}",
            "sk": "META",
            "gsi1pk": "SETTLEMENT#UNMATCHED",
            "gsi1sk": day,
            "settlementId": key,
            "providerRef": "mock_stl_20260310",
            "utr": SETTLEMENT_UTR,
            "date": day,
            "netPaise": net,
            "bankMatchStatus": "UNMATCHED",
        }
    )


def _bank_status(world, key="stl_one"):
    return world.Table("o-reconciliation").get_item(
        Key={"pk": f"SETTLEMENT#{key}", "sk": "META"}
    )["Item"]["bankMatchStatus"]


def _transfer(reference="NEFTREF001", participant="R1"):
    """A bank transfer of 1,500.00 paid on 2026-03-05; its match target."""
    body = _activity_body(participant)
    body.update(method="BANK_TRANSFER", reference=reference)
    status, data = offline(body)
    assert status == 201, data
    return {
        "type": "OFFLINE_ATTEMPT",
        "tourId": TOUR,
        "orderId": data["order"]["orderId"],
        "id": data["order"]["latestAttempt"]["attemptId"],
    }


def _action(handler, line_id, body=None):
    return _api(handler, {"lineId": line_id}, body)


# ----------------------------------------------------------------------------
# Parsing
# ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, paise",
    [
        ("", 0),
        ("1500", 150000),
        ("1500.5", 150050),
        ("1,500.00", 150000),
        ("12,34,567.89", 123456789),
        ("1,234,567", 123456700),
        ("0.07", 7),
    ],
)
def test_amounts_are_read_as_paise(text, paise):
    assert bank_csv.parse_paise(text, ".") == paise


@pytest.mark.parametrize("text", ["1,5", "-20", "1.234", "abc", "1.500,00"])
def test_an_unclear_amount_is_rejected(text):
    with pytest.raises(Exception, match="amount"):
        bank_csv.parse_paise(text, ".")


def test_another_format_maps_its_columns_and_separators():
    fmt = {
        **BANK_CSV_FORMAT_DEFAULT,
        "headers": {
            "date": "Txn Date",
            "type": "Mode",
            "description": "Narration",
            "debit": "Withdrawal",
            "credit": "Deposit",
        },
        "headerRowIndex": 1,
        "delimiter": ";",
        "decimalSeparator": ",",
        "dateFormats": ["DD MMM YY"],
    }
    text = (
        "Statement of account\n"
        "Txn Date;Mode;Narration;Withdrawal;Deposit;Balance\n"
        "06 Dec 26;UPI;UTR 412345678901;;1.500,25;9\n"
    )

    (row,) = bank_csv.parse(text.encode(), fmt).rows

    assert (row["date"], row["creditPaise"], row["extractedRef"]) == (
        "2026-12-06",
        150025,
        "412345678901",
    )


@pytest.mark.parametrize(
    "content, code",
    [
        (b"", "EMPTY_FILE"),
        (HEADER.encode(), "EMPTY_FILE"),
        (b"date,description\n", "INVALID_HEADER"),
        (b"\xff\xfe\x00", "INVALID_ENCODING"),
        ((HEADER + "31/02/2026,UPI,x,,10\n").encode(), "INVALID_DATE"),
        ((HEADER + "01/03/2026,UPI,x,10,10\n").encode(), "INVALID_AMOUNT"),
        ((HEADER + "01/03/2026,UPI,a,b,,10\n").encode(), "MALFORMED_ROW"),
        ((HEADER + '01/03/2026,UPI,"x,,10\n').encode(), "MALFORMED_ROW"),
    ],
)
def test_a_bad_file_is_rejected(content, code):
    assert bank_csv.parse(content, BANK_CSV_FORMAT_DEFAULT).errors[0]["code"] == code


def test_one_bad_row_rejects_the_whole_file(bank):
    upload = _upload(
        _statement("01/03/2026,UPI,a,,10", "bad,UPI,b,,10", "01/03/2026,UPI,c,,x")
    )

    assert (upload["status"], upload["errorCount"]) == ("REJECTED", 2)
    assert [(e["row"], e["code"]) for e in upload["rowErrors"]] == [
        (2, "INVALID_DATE"),
        (3, "INVALID_AMOUNT"),
    ]
    assert not _lines()


def test_a_file_over_the_limit_is_rejected(bank):
    fmt = {**BANK_CSV_FORMAT_DEFAULT, "maxFileBytes": 10}
    assert _api(PUT_FORMAT, {"formatId": "SMALL"}, fmt)[0] == 200

    upload = _upload(_statement("01/03/2026,UPI,a,,10"), "SMALL")

    assert upload["rowErrors"][0]["code"] == "FILE_TOO_LARGE"


# ----------------------------------------------------------------------------
# Formats and uploads
# ----------------------------------------------------------------------------


def test_formats_are_listed_created_and_marked_edited(bank):
    (default,) = _api(FORMATS)[1]["formats"]
    assert (default["formatId"], default["edited"]) == ("DEFAULT", False)

    status, data = _api(PUT_FORMAT, {"formatId": "DEFAULT"}, BANK_CSV_FORMAT_DEFAULT)
    assert status == 200 and data["format"]["edited"] is True
    _api(PUT_FORMAT, {"formatId": "AXIS"}, BANK_CSV_FORMAT_DEFAULT)

    formats = _api(FORMATS)[1]["formats"]
    assert [(f["formatId"], f["edited"]) for f in formats] == [
        ("AXIS", True),
        ("DEFAULT", True),
    ]
    assert _api(FORMATS, groups="SUPER_USER")[0] == 403


@pytest.mark.parametrize(
    "change",
    [
        {"headers": {"date": "date"}},
        {"delimiter": ",,"},
        {"dateFormats": ["DD/DD/YYYY"]},
        {"decimalSeparator": " "},
        {"referencePatterns": {"utr": "(", "settlementId": {}}},
        {"maxFileBytes": 5242881},
        {"headerRowIndex": -1},
        {"extra": 1},
    ],
)
def test_an_invalid_format_is_rejected(bank, change):
    body = {**BANK_CSV_FORMAT_DEFAULT, **change}
    result = _api(PUT_FORMAT, {"formatId": "AXIS"}, body)
    assert result == (400, "VALIDATION_ERROR")


def test_an_upload_url_is_given_for_a_known_format(bank):
    assert _presign(b"x", "NONE") == (404, "BANK_FORMAT_NOT_FOUND")

    status, data = _presign(b"x")

    assert status == 200 and f"bank-uploads/{data['uploadId']}.csv" in data["uploadUrl"]
    assert data["expiresAt"].endswith("Z")
    (entry,) = _api(UPLOADS)[1]["uploads"]
    assert entry["status"] == "PENDING" and "rowErrors" not in entry
    assert _api(UPLOAD, {"uploadId": "upl_NONE"}) == (404, "BANK_UPLOAD_NOT_FOUND")


def test_the_same_file_and_the_same_lines_are_not_imported_twice(bank, monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "bank_upload_processed", sent.append)
    # Two real payments can look the same within one file.
    first = _statement("01/03/2026,UPI,same,,10", "01/03/2026,UPI,same,,10")
    upload = _upload(first)
    assert upload["counts"] == {
        "rows": 2,
        "matched": 0,
        "suggested": 0,
        "unmatched": 2,
        "skipped": 0,
    }
    assert sent == [upload["uploadId"]]

    status, _ = _presign(first.encode())
    assert status == 409

    later = _upload(first + "02/03/2026,UPI,new,,20\n")
    assert (later["counts"]["skipped"], later["counts"]["unmatched"]) == (2, 1)
    assert len(_api(LINES)[1]["lines"]) == 3


def test_a_repeated_event_changes_nothing(bank):
    upload = _upload(_statement("01/03/2026,UPI,a,,10"))

    PROCESS(_event(upload["uploadId"]), None)

    assert _api(UPLOAD, {"uploadId": upload["uploadId"]})[1] == upload


@pytest.mark.parametrize(
    "error, code",
    [
        ("Task timed out after 900.00 seconds", "PROCESSING_TIMEOUT"),
        ("boom", "PROCESSING_ERROR"),
    ],
)
def test_the_failure_destination_marks_the_upload(bank, error, code):
    upload_id = _presign(b"x")[1]["uploadId"]

    FAILURE(
        {
            "requestPayload": _event(upload_id),
            "responsePayload": {"errorMessage": error},
        },
        None,
    )

    upload = _api(UPLOAD, {"uploadId": upload_id})[1]
    assert (upload["status"], upload["rowErrors"][0]["code"]) == ("FAILED", code)


# ----------------------------------------------------------------------------
# Matching
# ----------------------------------------------------------------------------


@pytest.mark.parametrize("reference", [SETTLEMENT_UTR, "MOCK_STL_20260310", "stl_one"])
def test_a_settlement_is_matched_by_reference_amount_and_date(bank, reference):
    _settlement(bank)

    upload = _upload(_statement(f"12/03/2026,NEFT,Payout {reference},,1464.60"))

    (line,) = _lines(upload).values()
    assert (line["matchStatus"], line["matchedTo"]) == (
        "MATCHED",
        [{"type": "SETTLEMENT", "id": "stl_one"}],
    )
    assert line["history"][0]["action"] == "AUTO_MATCHED"
    assert _bank_status(bank) == "MATCHED"


@pytest.mark.parametrize(
    "row, status",
    [
        # Amount differs.
        (f"12/03/2026,NEFT,{SETTLEMENT_UTR},,1464.00", "UNMATCHED"),
        # Outside the window.
        (f"14/03/2026,NEFT,{SETTLEMENT_UTR},,1464.60", "UNMATCHED"),
        # No reference: only suggested.
        ("08/03/2026,NEFT,payout,,1464.60", "SUGGESTED"),
    ],
)
def test_a_settlement_without_all_three_is_not_matched(bank, row, status):
    _settlement(bank)

    (line,) = _lines(_upload(_statement(row))).values()

    assert line["matchStatus"] == status and not line["matchedTo"]
    assert _bank_status(bank) == ("SUGGESTED" if status == "SUGGESTED" else "UNMATCHED")


def test_one_transfer_covers_several_offline_payments(bank):
    targets = [_transfer("NEFTREF001", "R1"), _transfer("NEFTREF001", "R2")]

    # Long after they were recorded: a reference needs no date window.
    (line,) = _lines(
        _upload(_statement("25/03/2026,NEFT,NEFT NEFTREF001,,3000"))
    ).values()

    assert line["matchStatus"] == "MATCHED"
    assert sorted(line["matchedTo"], key=lambda t: t["id"]) == sorted(
        targets, key=lambda t: t["id"]
    )


def test_a_reference_is_a_whole_word_of_enough_length(bank):
    _transfer("NEFTREF001")
    short = _transfer("42", "R2")

    rows = _lines(
        _upload(
            _statement(
                "25/03/2026,NEFT,XNEFTREF001X,,1500", "25/03/2026,NEFT,no 42,,1500"
            )
        )
    )

    assert short and {line["matchStatus"] for line in rows.values()} == {"UNMATCHED"}


def test_a_target_is_matched_by_one_line_only(bank):
    target = _transfer()

    rows = _lines(
        _upload(
            _statement(
                "05/03/2026,NEFT,A NEFTREF001,,1500",
                "05/03/2026,NEFT,B NEFTREF001,,1500",
                "06/03/2026,NEFT,unnamed,,1500",
            )
        )
    )

    assert rows[1]["matchedTo"] == [target]
    assert [rows[n]["matchStatus"] for n in (2, 3)] == ["UNMATCHED", "UNMATCHED"]


def test_cash_is_never_matched(bank):
    status, _ = offline(_activity_body())
    assert status == 201

    (line,) = _lines(_upload(_statement("05/03/2026,CASH,deposit,,1500"))).values()

    assert line["matchStatus"] == "UNMATCHED"


@pytest.mark.parametrize(
    "description, status", [("paid back UTR-REF-9", "MATCHED"), ("sent", "SUGGESTED")]
)
def test_a_debit_is_matched_to_an_outside_refund(bank, description, status):
    order_id = _transfer()["orderId"]
    body = {
        "amountPaise": 50000,
        "reason": "Downgrade",
        "mode": "OUTSIDE_GATEWAY",
        "reference": "UTR-REF-9",
    }
    assert _refund(order_id, body)[0] == 201
    refund = _stored(bank, order_id)
    day = refund["createdAt"][:10]

    (line,) = _lines(_upload(_statement(f"{day},NEFT,{description},500,"))).values()

    assert line["matchStatus"] == status
    found = line["matchedTo"] or line["suggestions"]
    assert [(t["type"], t["id"]) for t in found] == [("REFUND", refund["refundId"])]


def test_a_target_taken_meanwhile_leaves_the_line_unmatched(bank, monkeypatch):
    _settlement(bank)
    original = bank_matching.match

    def match_then_take(lines, candidates):
        original(lines, candidates)
        bank.Table("o-reconciliation").update_item(
            Key={"pk": "SETTLEMENT#stl_one", "sk": "META"},
            UpdateExpression="SET bankLineId = :other",
            ExpressionAttributeValues={":other": "upl_other-0001"},
        )

    monkeypatch.setattr(bank_matching, "match", match_then_take)

    upload = _upload(_statement(f"10/03/2026,NEFT,{SETTLEMENT_UTR},,1464.60"))

    assert upload["status"] == "COMPLETED" and upload["counts"]["unmatched"] == 1
    (line,) = _lines(upload).values()
    assert line["matchStatus"] == "UNMATCHED" and not line["matchedTo"]


# ----------------------------------------------------------------------------
# Line actions, exceptions and the report
# ----------------------------------------------------------------------------


def test_match_unmatch_and_ignore(bank):
    target = _transfer()
    _settlement(bank)
    rows = _lines(
        _upload(
            _statement(
                "05/03/2026,NEFT,from a rider,,1400",
                "10/03/2026,NEFT,payout,,1464.60",
                "10/03/2026,NEFT,charges,90,",
            )
        )
    )
    first, second, debit = (rows[n]["lineId"] for n in (1, 2, 3))

    status, data = _action(MATCH, first, {"targets": [target]})
    assert status == 200
    line = data["line"]
    assert (line["matchStatus"], line["matchedTo"]) == ("MANUAL", [target])
    assert _action(MATCH, first, {"targets": [target]}) == (
        409,
        "BANK_LINE_ALREADY_MATCHED",
    )
    # The target has a line already.
    assert _action(MATCH, second, {"targets": [target]}) == (
        409,
        "PAYMENT_STATE_CHANGED",
    )
    assert _action(IGNORE, first, {"reason": "x"}) == (409, "BANK_LINE_ALREADY_MATCHED")

    assert _bank_status(bank) == "SUGGESTED"
    status, data = _action(IGNORE, second, {"reason": "Not ours"})
    assert data["line"]["matchStatus"] == "IGNORED"
    assert _bank_status(bank) == "UNMATCHED"

    for line_id in (first, second):
        status, data = _action(UNMATCH, line_id)
        assert status == 200 and data["line"]["matchStatus"] == "UNMATCHED"
    assert [h["action"] for h in data["line"]["history"]] == [
        "SUGGESTED",
        "IGNORED",
        "UNMATCHED",
    ]
    assert _action(UNMATCH, debit) == (409, "PAYMENT_STATE_CHANGED")
    # Released: the target can be matched again.
    assert _action(MATCH, second, {"targets": [target]})[0] == 200


def test_match_requests_are_checked(bank):
    target = _transfer()
    rows = _lines(_upload(_statement("05/03/2026,NEFT,a,,1", "05/03/2026,NEFT,b,1,")))
    credit, debit = rows[1]["lineId"], rows[2]["lineId"]
    settlement = {"type": "SETTLEMENT", "id": "stl_none"}

    assert _action(MATCH, "nothing", {"targets": [target]}) == (
        404,
        "BANK_LINE_NOT_FOUND",
    )
    assert _action(MATCH, "upl_NONE-0001", {"targets": [target]})[0] == 404
    for body in (
        {"targets": []},
        {"targets": [target, target]},
        {"targets": [settlement, target]},
        {"targets": [{**settlement, "tourId": TOUR}]},
    ):
        assert _action(MATCH, credit, body) == (400, "VALIDATION_ERROR")
    assert _action(MATCH, debit, {"targets": [target]}) == (400, "VALIDATION_ERROR")
    assert _action(MATCH, credit, {"targets": [settlement]}) == (
        404,
        "SETTLEMENT_NOT_FOUND",
    )
    assert _action(MATCH, credit, {"targets": [{**target, "orderId": "ord_x"}]}) == (
        404,
        "PAYMENT_ORDER_NOT_FOUND",
    )
    assert _action(IGNORE, credit, {"reason": " "}) == (400, "VALIDATION_ERROR")


def test_unmatched_and_suggested_lines_are_exceptions(bank):
    _settlement(bank)
    rows = _lines(
        _upload(_statement("10/03/2026,NEFT,payout,,1464.60", "10/03/2026,NEFT,x,,1"))
    )

    status, data = _api(EXCEPTIONS)
    assert status == 200
    assert sorted(e["lineId"] for e in data["exceptions"]) == sorted(
        line["lineId"] for line in rows.values()
    )
    _action(IGNORE, rows[2]["lineId"], {"reason": "Not ours"})
    assert len(_api(EXCEPTIONS)[1]["exceptions"]) == 1


def test_lines_are_filtered_and_paged(bank):
    upload = _upload(_statement("01/03/2026,UPI,a,,1", "02/03/2026,UPI,b,,2"))

    assert not _lines(upload, status="MATCHED")
    assert list(_lines(**{"from": "2026-03-02"})) == [2]
    assert list(_lines(upload, to="2026-03-01")) == [1]
    data = _api(LINES, query={"limit": "1"})[1]
    assert [line["row"] for line in data["lines"]] == [2]
    rest = _api(LINES, query={"limit": "1", "nextToken": data["nextToken"]})[1]
    assert [line["row"] for line in rest["lines"]] == [1] and not rest["nextToken"]
    assert _api(LINES, query={"status": "OPEN"}) == (400, "VALIDATION_ERROR")
    assert _api(LINES, groups="SUPER_USER")[0] == 403


def test_the_report_totals_short_and_excess(bank):
    target = _transfer()
    rows = _lines(
        _upload(
            _statement(
                "05/03/2026,NEFT,short,,1400",
                "06/03/2026,NEFT,other,,3",
                "07/03/2026,NEFT,charges,90,",
                "01/04/2026,NEFT,next month,,7",
            )
        )
    )
    _action(MATCH, rows[1]["lineId"], {"targets": [target]})
    _action(IGNORE, rows[3]["lineId"], {"reason": "Bank charges"})

    status, data = _api(REPORT, query=REPORT_DAYS)

    none = {"count": 0, "amountPaise": 0}
    assert status == 200
    assert data["credits"] == {
        "matched": {"count": 1, "amountPaise": 140000},
        "unmatched": {"count": 1, "amountPaise": 300},
        "ignored": none,
    }
    assert data["debits"]["ignored"] == {"count": 1, "amountPaise": 9000}
    assert (data["shortPaise"], data["excessPaise"]) == (10000, 0)
    assert _api(REPORT, query={"from": "2026-03-01"}) == (400, "VALIDATION_ERROR")


def test_the_csv_report_escapes_formulas(bank):
    _upload(_statement('05/03/2026,=cmd,"=HYPERLINK(""x"")",,10'))
    event = {
        "requestContext": {
            "authorizer": {"jwt": {"claims": {"sub": "staff", "cognito:groups": ADMIN}}}
        },
        "queryStringParameters": {**REPORT_DAYS, "format": "csv"},
    }

    response = REPORT(event, None)

    assert response["headers"]["Content-Type"].startswith("text/csv")
    header, row = response["body"].splitlines()
    assert header.startswith("lineId,uploadId,row,date")
    assert "'=cmd" in row and "'=HYPERLINK" in row and ",0.00,10.00," in row
