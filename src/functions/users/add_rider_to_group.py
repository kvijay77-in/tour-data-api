"""
Add a self-registered rider to the rider pool's RIDER group.

Trigger: Cognito PostConfirmation of the rider user pool.

Cognito expects the trigger event back, not an API response, so this handler does
not use ``api_handler``. A failure must not fail the confirmation: it is logged,
counted for the alarm, and the event is returned all the same.
"""

import json
import os
import time
from typing import Any, Dict

import boto3
from botocore.config import Config

from logger import get_logger
from rider_identity import RIDER_GROUP

logger = get_logger(__name__)

# ConfirmForgotPassword repairs a rider who was missed at sign-up.
TRIGGER_SOURCES = (
    "PostConfirmation_ConfirmSignUp",
    "PostConfirmation_ConfirmForgotPassword",
)
METRIC_NAMESPACE = "tour-data-api/Users"
FAILURE_METRIC = "RiderGroupAssignmentFailure"

# Cognito waits at most 5 seconds for the trigger, so fail fast enough to still answer.
cognito = boto3.client(
    "cognito-idp",
    config=Config(connect_timeout=1, read_timeout=1, retries={"total_max_attempts": 2}),
)


def _count_failure() -> None:
    """Count a failure as a CloudWatch metric (embedded metric format log line)."""
    # The log line must be the JSON document alone, so it bypasses the logger's format.
    print(
        json.dumps(
            {
                "_aws": {
                    "Timestamp": int(time.time() * 1000),
                    "CloudWatchMetrics": [
                        {
                            "Namespace": METRIC_NAMESPACE,
                            "Dimensions": [["Stack"]],
                            "Metrics": [{"Name": FAILURE_METRIC, "Unit": "Count"}],
                        }
                    ],
                },
                "Stack": os.environ.get("STACK_NAME", "unknown"),
                FAILURE_METRIC: 1,
            }
        ),
        flush=True,
    )


def lambda_handler(event: Dict[str, Any], _context: Any) -> Dict[str, Any]:
    """Add the confirmed user to RIDER and return the event unchanged."""
    # The event carries the rider's email: never log it whole.
    if event.get("triggerSource") not in TRIGGER_SOURCES:
        return event

    user_pool_id = event.get("userPoolId")
    username = event.get("userName")
    try:
        cognito.admin_add_user_to_group(
            UserPoolId=user_pool_id, Username=username, GroupName=RIDER_GROUP
        )
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.error(
            "Failed to add user to %s group: userPoolId=%s username=%s error=%s",
            RIDER_GROUP,
            user_pool_id,
            username,
            type(exc).__name__,
        )
        _count_failure()
    return event
