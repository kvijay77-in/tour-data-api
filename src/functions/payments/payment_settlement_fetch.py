"""Scheduled every hour: fetch the day's gateway settlements, once.

A failure is raised, so it counts as a function error and the next hour tries again.
"""

import sys

from logger import get_logger

from foundation import settlements

sys.path.insert(0, "/opt/python")

logger = get_logger(__name__)


def lambda_handler(event, context):
    fetched = settlements.run()
    if fetched:
        logger.info("Payment settlements fetched")
    return {"fetched": fetched}
