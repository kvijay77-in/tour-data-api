"""S3 ``Object Created`` of a bank statement: validate the file and match its lines.

An error is raised, so the failure destination records it on the upload.
"""

import sys
from urllib.parse import unquote_plus

from logger import get_logger

from foundation import bank_uploads

sys.path.insert(0, "/opt/python")

logger = get_logger(__name__)


def lambda_handler(event, context):
    key = unquote_plus(event.get("detail", {}).get("object", {}).get("key", ""))
    upload_id = bank_uploads.upload_id_of_key(key)
    if not upload_id:
        logger.error("Not a bank upload: key=%r", key)
        return {"processed": False}
    bank_uploads.process(upload_id)
    return {"processed": True}
