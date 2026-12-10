"""Tours open for registration (Rider API).

GET /v1/tours/registration-open
"""

import sys

from dynamodb_utils import query_items
from handler_utils import api_handler
from models import TourStatus
from rbac import Permission, require_permission
from response import success_response

sys.path.insert(0, "/opt/python")

SUMMARY_FIELDS = (
    "tourId",
    "name",
    "description",
    "startDate",
    "endDate",
    "status",
    "registrationEventId",
)


@api_handler("Failed to list tours open for registration")
def lambda_handler(event, context):
    deny = require_permission(event, Permission.READ)
    if deny:
        return deny

    items = query_items(
        table_name_env="TOUR_MASTER_TABLE",
        key_condition_expression="#status = :status",
        expression_values={":status": TourStatus.PLANNING.value},
        expression_names={"#status": "status"},
        index_name="StatusIndex",
    )
    tours = [
        {field: item[field] for field in SUMMARY_FIELDS if item.get(field) is not None}
        for item in items
        if item.get("registrationOpen") is True and item.get("provisionedAt")
    ]
    tours.sort(key=lambda tour: (tour.get("startDate") or "", tour["tourId"]))
    return success_response({"tours": tours, "count": len(tours)})
