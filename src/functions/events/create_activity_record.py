import sys

from rbac import Permission, require_permission
from event_engine import create_activity_record, event_scope_for_path
from models import ParticipantScope

sys.path.insert(0, "/opt/python")


def lambda_handler(event, context):
    # APPLICANT-scope (tour registration) records are applicant decisions, so they
    # need APPLICANT_MANAGE; EVENT_SCAN alone (pit-stop, hotel staff) is not enough.
    required = (
        Permission.APPLICANT_MANAGE
        if event_scope_for_path(event) == ParticipantScope.APPLICANT.value
        else Permission.EVENT_SCAN
    )
    deny = require_permission(event, required)
    if deny:
        return deny
    return create_activity_record(event)
