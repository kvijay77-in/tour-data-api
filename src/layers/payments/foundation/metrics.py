"""CloudWatch metrics of the payment feature, written as embedded metric format logs.

No API call or permission is needed: CloudWatch reads the metric from the log line.
"""

import json
import os
import time

NAMESPACE = "tour-data-api/Payments"
CALLBACK_SIGNATURE_FAILURE = "PaymentCallbackSignatureFailure"
PENDING_OLDER_THAN_30M = "PaymentsPendingOlderThan30m"
UNKNOWN_ATTEMPTS = "PaymentsUnknownAttempts"
REFUND_FAILURE = "PaymentRefundFailure"


def count(name: str, value: int = 1) -> None:
    """Add to a count metric of this stack."""
    # The log line must be the JSON document alone, so it bypasses the logger's format.
    print(
        json.dumps(
            {
                "_aws": {
                    "Timestamp": int(time.time() * 1000),
                    "CloudWatchMetrics": [
                        {
                            "Namespace": NAMESPACE,
                            "Dimensions": [["Stack"]],
                            "Metrics": [{"Name": name, "Unit": "Count"}],
                        }
                    ],
                },
                "Stack": os.environ.get("STACK_NAME", "unknown"),
                name: value,
            }
        ),
        flush=True,
    )
