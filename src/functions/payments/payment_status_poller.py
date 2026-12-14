"""Scheduled every minute: check payments and refunds whose callback did not arrive.

A cycle runs only when ``pollIntervalMinutes`` has passed since the last one.
"""

import sys

from logger import get_logger

from foundation import poller

sys.path.insert(0, "/opt/python")

logger = get_logger(__name__)


def lambda_handler(event, context):
    checked = poller.run()
    if checked:
        logger.info("Payment status poll: checked=%d", checked)
    return {"checked": checked}
