"""Failure destination of ``process_bank_upload``: a timeout or a crash."""

import sys
from urllib.parse import unquote_plus

from logger import get_logger

from foundation import bank_uploads

sys.path.insert(0, "/opt/python")

logger = get_logger(__name__)


def lambda_handler(event, context):
    detail = (event.get("requestPayload") or {}).get("detail") or {}
    key = unquote_plus((detail.get("object") or {}).get("key", ""))
    upload_id = bank_uploads.upload_id_of_key(key)
    if not upload_id:
        logger.error("Failure without a bank upload: key=%r", key)
        return {"recorded": False}
    error = str((event.get("responsePayload") or {}).get("errorMessage", ""))
    code = "PROCESSING_TIMEOUT" if "timed out" in error else "PROCESSING_ERROR"
    logger.error("Bank upload failed: uploadId=%s code=%s", upload_id, code)
    bank_uploads.fail(upload_id, code)
    return {"recorded": True}
