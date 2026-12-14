"""Payment logs: one JSON object per line, and no VPA, signature or secret in them."""

import ast
import logging
import re
from pathlib import Path

import pytest

from logger import get_logger

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = ("src/layers/payments", "src/functions/payments")

_LOG_METHODS = {"debug", "info", "warning", "error", "exception", "critical", "log"}
_FORBIDDEN = re.compile(r"vpa|signature|secret", re.IGNORECASE)
# Objects that carry such a field; only named values of them may be logged.
_WHOLE_OBJECTS = {
    "attempt",
    "body",
    "event",
    "headers",
    "merchant",
    "order",
    "payload",
    "raw_body",
    "refund",
    "result",
    "session",
}


def _is_log_call(call):
    function = call.func
    if isinstance(function, ast.Name):
        return function.id in {"print", "log_audit", "log_event"}
    if not isinstance(function, ast.Attribute):
        return False
    if function.attr in {"log_audit", "log_event"}:
        return True
    target = function.value
    return (
        function.attr in _LOG_METHODS
        and isinstance(target, ast.Name)
        and target.id in {"logger", "logging"}
    )


def _names(node):
    """Identifiers and field keys an expression reads."""
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            yield child.id
        elif isinstance(child, ast.Attribute):
            yield child.attr
        elif isinstance(child, ast.keyword) and child.arg:
            yield child.arg
        elif isinstance(child, ast.Subscript) and isinstance(child.slice, ast.Constant):
            yield str(child.slice.value)
        elif isinstance(child, ast.Dict):
            for key in child.keys:
                if isinstance(key, ast.Constant):
                    yield str(key.value)
        elif isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute):
            if child.func.attr == "get" and child.args:
                if isinstance(child.args[0], ast.Constant):
                    yield str(child.args[0].value)


def _violations(source):
    found = []
    for call in ast.walk(ast.parse(source)):
        if not isinstance(call, ast.Call) or not _is_log_call(call):
            continue
        values = list(call.args) + [keyword.value for keyword in call.keywords]
        names = [keyword.arg for keyword in call.keywords if keyword.arg]
        for value in values:
            names += _names(value)
            # `name=%s` placeholders of the message itself.
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                names += re.findall(r"(\w+)=[%{]", value.value)
        inner = [
            node.value
            for value in values
            for node in ast.walk(value)
            if isinstance(node, ast.FormattedValue)
        ]
        whole = {
            value.id
            for value in values + inner
            if isinstance(value, ast.Name) and value.id in _WHOLE_OBJECTS
        }
        bad = {name for name in names if _FORBIDDEN.search(name)} | whole
        if bad:
            found.append((call.lineno, sorted(bad)))
    return found


def test_payment_log_calls_carry_no_sensitive_fields():
    files = [path for folder in FOLDERS for path in (ROOT / folder).rglob("*.py")]
    assert files
    found = {
        str(path.relative_to(ROOT)): violations
        for path in files
        if (violations := _violations(path.read_text()))
    }
    assert not found


@pytest.mark.parametrize(
    "source",
    [
        'logger.info("payer %s", attempt["maskedVpa"])',
        'logger.info("payer %s", merchant.get("payeeVpa"))',
        'logger.warning("rejected %s", signature)',
        'logger.error("x %s", event["headers"]["x-signature"])',
        'logger.error("secret=%s", value)',
        'logger.info(f"key {callback_secret}")',
        'logger.debug("got %s", headers)',
        'logger.info(f"order {order}")',
        'logger.info("x", extra={"vpa": value})',
        'audit.log_audit("SAVED", actor, payeeVpa=value)',
        "print(raw_body)",
        "log_event(logger, event)",
    ],
)
def test_the_scan_reports_a_sensitive_field(source):
    assert _violations(source)


@pytest.mark.parametrize(
    "source",
    [
        'logger.warning("Payment callback signature rejected: provider=%r", provider)',
        'logger.error("orderId=%s error=%s", order["orderId"], type(error).__name__)',
        'logger.info("reference=%r", event.providerOrderRef)',
    ],
)
def test_the_scan_allows_identifiers(source):
    assert not _violations(source)


@pytest.mark.parametrize("log_format, handlers", [("JSON", 0), ("Text", 1)])
def test_the_runtime_formats_json_logs_alone(monkeypatch, log_format, handlers):
    monkeypatch.setenv("AWS_LAMBDA_LOG_FORMAT", log_format)
    name = f"test_payments_logging.{log_format}"
    logging.getLogger(name).handlers.clear()

    assert len(get_logger(name).handlers) == handlers
