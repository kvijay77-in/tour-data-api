"""Audited writes of payment configuration and audit log lines.

Audit lines carry identifiers and field names only, never configuration values that may
identify a person or an account.
"""

from typing import Any, Dict, Optional

from botocore.exceptions import ClientError

from dynamodb_utils import put_item
from logger import get_logger
from models import utc_now_iso

from foundation.errors import PaymentError

logger = get_logger(__name__)

CONFIG_TYPE = "PAYMENT"
HISTORY_LIMIT = 20


def log_audit(action: str, actor: str, **details: Any) -> None:
    """Write one audit line."""
    fields = " ".join(f"{key}={value}" for key, value in sorted(details.items()))
    logger.info("payment_audit action=%s actor=%s %s", action, actor, fields)


def save_config(
    config_id: str,
    current: Optional[Dict[str, Any]],
    config: Dict[str, Any],
    actor: str,
    config_type: str = CONFIG_TYPE,
    description: Optional[str] = None,
) -> Dict[str, Any]:
    """Write a new ``<config_type>/<config_id>`` value and keep the previous one in
    ``history``.

    ``current`` is the item the change was built from. The write fails with
    ``409 PAYMENT_STATE_CHANGED`` when somebody else changed it in the meantime.
    """
    current = current or {}
    version = int(current.get("version", 0))
    history = list(current.get("history", []))
    if current:
        history.append(
            {
                key: current[key]
                for key in ("config", "version", "updatedAt", "updatedBy")
                if key in current
            }
        )
    item = {
        "configType": config_type,
        "configId": config_id,
        "enabled": True,
        "description": description or f"Payment {config_id.lower()}",
        "version": version + 1,
        "updatedAt": utc_now_iso(),
        "updatedBy": actor,
        "config": config,
        "history": history[-HISTORY_LIMIT:],
    }

    try:
        if current:
            put_item(
                "APP_CONFIG_TABLE",
                item,
                condition_expression="#version = :version",
                expression_values={":version": version},
                expression_names={"#version": "version"},
            )
        else:
            put_item(
                "APP_CONFIG_TABLE",
                item,
                condition_expression="attribute_not_exists(configType)",
            )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        raise PaymentError(
            "PAYMENT_STATE_CHANGED",
            "The configuration was changed by someone else; reload and try again",
        ) from error

    previous = current.get("config", {})
    changed = sorted(key for key in config if config[key] != previous.get(key))
    log_audit(
        f"{config_id}_UPDATED",
        actor,
        configType=config_type,
        fields=",".join(changed) or "none",
        version=item["version"],
    )
    return item
