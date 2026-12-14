#!/usr/bin/env python3
"""Seed default notification rules."""

import argparse
import os
from datetime import datetime, timezone
import boto3


def utc_now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


# (ruleId, category, title, message, screen, paramKeys) of the payment rules.
_ORDER_KEYS = ["tourId", "orderId"]
_RIDER_PAYMENT_RULES = [
    (
        "PAYMENT_SUCCEEDED",
        "PERSONAL",
        "Payment received",
        "Your payment of {amount} for {title} ({tourName}) was successful.",
        "PaymentReceipt",
    ),
    (
        "PAYMENT_FAILED",
        "ALERT",
        "Payment not completed",
        "Your payment of {amount} for {title} ({tourName}) did not go through.",
        "Payments",
    ),
    (
        "PAYMENT_REQUESTED",
        "PERSONAL",
        "Payment requested",
        "Please pay {amount} for {title} ({tourName}).",
        "Payments",
    ),
    (
        "PAYMENT_DUE_REMINDER",
        "ALERT",
        "Payment due",
        "You have a payment due for {tourName}.",
        "Payments",
    ),
    (
        "REFUND_PROCESSED",
        "PERSONAL",
        "Refund processed",
        "A refund of {refundAmount} for {title} ({tourName}) has been processed.",
        "PaymentReceipt",
    ),
    (
        "PAYMENT_REQUEST_CANCELLED",
        "PERSONAL",
        "Payment request cancelled",
        "You no longer need to pay {amount} for {title} ({tourName}).",
        "Payments",
    ),
]
_ADMIN_PAYMENT_RULES = [
    (
        "PAYMENT_EXCEPTION_RAISED",
        "SYSTEM",
        "Payment needs attention",
        "New {exceptionType} case ({tourName}).",
        "PaymentExceptions",
        ["tourId"],
    ),
    (
        "REFUND_FAILED",
        "ALERT",
        "Refund failed",
        "The refund of {refundAmount} for {title} ({tourName}) failed.",
        "PaymentOrderDetail",
        _ORDER_KEYS,
    ),
    (
        "PAYMENT_REVERSED",
        "ALERT",
        "Payment reversed",
        "{amount} paid for {title} ({tourName}) was taken back.",
        "PaymentOrderDetail",
        _ORDER_KEYS,
    ),
    (
        "BANK_UPLOAD_PROCESSED",
        "SYSTEM",
        "Bank statement processed",
        "A bank statement was processed. Review its matches.",
        "BankUploads",
        ["uploadId"],
    ),
]


def _payment_rules(now_iso: str):
    rows = [
        (
            rule_id,
            category,
            ["PROFILE#{profileId}"],
            title,
            message,
            screen,
            _ORDER_KEYS,
        )
        for rule_id, category, title, message, screen in _RIDER_PAYMENT_RULES
    ] + [
        (rule_id, category, ["GROUP#ADMINISTRATOR"], title, message, screen, keys)
        for rule_id, category, title, message, screen, keys in _ADMIN_PAYMENT_RULES
    ]
    return [
        {
            "ruleId": rule_id,
            "enabled": True,
            "category": category,
            "audiences": audiences,
            "titleTemplate": title,
            "messageTemplate": message,
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {"screen": screen, "paramKeys": list(keys)},
            "ttlHours": 168,
            # The reminder names its recipients itself.
            "allowOverride": rule_id == "PAYMENT_DUE_REMINDER",
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        }
        for rule_id, category, audiences, title, message, screen, keys in rows
    ]


def _default_rules(now_iso: str):
    return [
        {
            "ruleId": "ANNOUNCEMENT",
            "enabled": True,
            "category": "ANNOUNCEMENT",
            "audiences": ["ALL"],
            "titleTemplate": "{title}",
            "messageTemplate": "{message}",
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {"screen": "Notifications", "paramKeys": []},
            "ttlHours": 168,
            "allowOverride": True,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "RIDE_OPENED",
            "enabled": True,
            "category": "SYSTEM",
            "audiences": ["TOUR#{tourId}#ALL"],
            "titleTemplate": "Ride {rideId} is open",
            "messageTemplate": "Ride check-in is now open for tour {tourId}.",
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {"screen": "RideStatus", "paramKeys": ["tourId", "rideId"]},
            "ttlHours": 48,
            "allowOverride": False,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "RIDE_STARTED",
            "enabled": True,
            "category": "ALERT",
            "audiences": ["TOUR#{tourId}#ALL"],
            "titleTemplate": "Ride {rideId} started",
            "messageTemplate": "Ride has started. Proceed to your assigned check-in flow.",
            "push": True,
            "priority": "URGENT",
            "androidChannel": "urgent",
            "target": {"screen": "RideStatus", "paramKeys": ["tourId", "rideId"]},
            "ttlHours": 24,
            "allowOverride": False,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "RIDE_CLOSED",
            "enabled": True,
            "category": "SYSTEM",
            "audiences": ["TOUR#{tourId}#ALL"],
            "titleTemplate": "Ride {rideId} closed",
            "messageTemplate": "Ride check-in is now closed.",
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {"screen": "RideStatus", "paramKeys": ["tourId", "rideId"]},
            "ttlHours": 24,
            "allowOverride": False,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "PIT_STOP_OPENED",
            "enabled": True,
            "category": "SYSTEM",
            "audiences": ["TOUR#{tourId}#ALL"],
            "titleTemplate": "Pit stop {stageNumber} opened",
            "messageTemplate": "Pit stop {stageNumber} is open for ride {rideId}.",
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {
                "screen": "RideStatus",
                "paramKeys": ["tourId", "rideId", "stageNumber"],
            },
            "ttlHours": 24,
            "allowOverride": False,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "PIT_STOP_CLOSED",
            "enabled": True,
            "category": "SYSTEM",
            "audiences": ["TOUR#{tourId}#ALL"],
            "titleTemplate": "Pit stop {stageNumber} closed",
            "messageTemplate": "Pit stop {stageNumber} is now closed.",
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {
                "screen": "RideStatus",
                "paramKeys": ["tourId", "rideId", "stageNumber"],
            },
            "ttlHours": 24,
            "allowOverride": False,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "CHECKIN_CREATED",
            "enabled": True,
            "category": "PERSONAL",
            "audiences": ["TOUR#{tourId}#RIDER#{riderId}"],
            "titleTemplate": "Check-in recorded",
            "messageTemplate": "Your check-in for ride {rideId} has been recorded.",
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {
                "screen": "RiderCheckIns",
                "paramKeys": ["tourId", "rideId", "riderId"],
            },
            "ttlHours": 72,
            "allowOverride": False,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "CHECKIN_CANCELLED",
            "enabled": True,
            "category": "PERSONAL",
            "audiences": ["TOUR#{tourId}#RIDER#{riderId}"],
            "titleTemplate": "Check-in cancelled",
            "messageTemplate": "A check-in entry for ride {rideId} was cancelled.",
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {
                "screen": "RiderCheckIns",
                "paramKeys": ["tourId", "rideId", "riderId"],
            },
            "ttlHours": 72,
            "allowOverride": False,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "EVENT_COMPLETED_BY_RIDER",
            "enabled": True,
            "category": "PERSONAL",
            "audiences": ["TOUR#{tourId}#RIDER#{riderId}"],
            "titleTemplate": "Event completion recorded",
            "messageTemplate": "You have completed event {eventName}.",
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {
                "screen": "EventProgress",
                "paramKeys": ["tourId", "eventId", "occurrenceId"],
            },
            "ttlHours": 72,
            "allowOverride": False,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "RIDE_CHECKIN_REMINDER",
            "enabled": True,
            "category": "ALERT",
            "audiences": ["TOUR#{tourId}#RIDER#{riderId}"],
            "titleTemplate": "Ride check-in reminder",
            "messageTemplate": "Please complete your ride check-in for ride {rideId}.",
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {"screen": "RideStatus", "paramKeys": ["tourId", "rideId"]},
            "ttlHours": 24,
            "allowOverride": True,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "EVENT_CHECKIN_REMINDER",
            "enabled": True,
            "category": "ALERT",
            "audiences": ["TOUR#{tourId}#RIDER#{riderId}"],
            "titleTemplate": "Event check-in reminder",
            "messageTemplate": "Please complete your event check-in.",
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {
                "screen": "EventProgress",
                "paramKeys": ["tourId", "eventId", "occurrenceId"],
            },
            "ttlHours": 24,
            "allowOverride": True,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "RIDER_EXITED",
            "enabled": True,
            "category": "PERSONAL",
            "audiences": ["PROFILE#{profileId}"],
            "titleTemplate": "Tour status updated",
            "messageTemplate": "Your rider status for tour {tourId} is now {status}.",
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {"screen": "RiderTours", "paramKeys": ["tourId"]},
            "ttlHours": 168,
            "allowOverride": False,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "REGISTRATION_STATUS_CHANGED",
            "enabled": True,
            "category": "PERSONAL",
            "audiences": ["PROFILE#{profileId}"],
            "titleTemplate": "Registration status changed",
            "messageTemplate": (
                "Your registration {preRegistrationId} for {tourName} is now "
                "{statusLabel}."
            ),
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {"screen": "TourRegistration", "paramKeys": ["tourId"]},
            "ttlHours": 168,
            "allowOverride": False,
            # Version 2: tour registration workflow (re-seeded over version 1).
            "version": 2,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "APPLICANT_PRE_REGISTERED",
            "enabled": True,
            "category": "PERSONAL",
            "audiences": ["PROFILE#{profileId}"],
            "titleTemplate": "Pre-registration received",
            "messageTemplate": (
                "You are pre-registered for {tourName}. Your pre-registration ID is "
                "{preRegistrationId}."
            ),
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {"screen": "TourRegistration", "paramKeys": ["tourId"]},
            "ttlHours": 168,
            "allowOverride": False,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "APPLICANT_REVIEW_PENDING",
            "enabled": True,
            "category": "SYSTEM",
            "audiences": ["GROUP#ADMINISTRATOR", "GROUP#SUPER_USER"],
            "titleTemplate": "New tour applicant",
            "messageTemplate": (
                "{riderName} ({preRegistrationId}) pre-registered for {tourName} and is "
                "waiting for review."
            ),
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {"screen": "Applicants", "paramKeys": ["tourId"]},
            "ttlHours": 168,
            "allowOverride": False,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "RIDER_ID_ALLOCATED",
            "enabled": True,
            "category": "PERSONAL",
            "audiences": ["PROFILE#{profileId}"],
            "titleTemplate": "You are registered",
            "messageTemplate": (
                "You are registered for {tourName}. Your Rider ID is {riderId}."
            ),
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {"screen": "TourRegistration", "paramKeys": ["tourId"]},
            "ttlHours": 168,
            "allowOverride": False,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "APPLICANT_ACTIVITY_OPEN",
            "enabled": True,
            "category": "ANNOUNCEMENT",
            "audiences": ["PROFILE#{profileId}"],
            "titleTemplate": "{activityName} is open",
            "messageTemplate": (
                "{activityName} for {tourName} is open until {closesOn}."
            ),
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {"screen": "TourRegistration", "paramKeys": ["tourId"]},
            "ttlHours": 168,
            "allowOverride": True,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "APPLICANT_ACTIVITY_REMINDER",
            "enabled": True,
            "category": "ALERT",
            "audiences": ["PROFILE#{profileId}"],
            "titleTemplate": "Reminder: {activityName}",
            "messageTemplate": (
                "Please complete {activityName} for {tourName} by {closesOn}."
            ),
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {"screen": "TourRegistration", "paramKeys": ["tourId"]},
            "ttlHours": 168,
            "allowOverride": True,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "APPLICANT_ADDON_SELECTED",
            "enabled": True,
            "category": "PERSONAL",
            "audiences": ["PROFILE#{profileId}"],
            "titleTemplate": "Add-on selection received",
            "messageTemplate": (
                "We received your {activityName} selection for {tourName}. The organizers "
                "will share payment details."
            ),
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {"screen": "TourRegistration", "paramKeys": ["tourId"]},
            "ttlHours": 168,
            "allowOverride": True,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        {
            "ruleId": "HOTEL_ALLOCATION_PUBLISHED",
            "enabled": True,
            "category": "SYSTEM",
            "audiences": ["TOUR#{tourId}#APP#RIDER"],
            "titleTemplate": "Hotel allocation updated",
            "messageTemplate": "Hotel stay allocation for tour {tourId} has been updated.",
            "push": True,
            "priority": "NORMAL",
            "androidChannel": "general",
            "target": {"screen": "HotelStays", "paramKeys": ["tourId"]},
            "ttlHours": 168,
            "allowOverride": False,
            "version": 1,
            "updatedAt": now_iso,
            "updatedBy": "seed-script",
        },
        *_payment_rules(now_iso),
    ]


def main():
    parser = argparse.ArgumentParser(description="Seed default notification rule rows")
    parser.add_argument(
        "--table-name", required=True, help="NotificationRule table name"
    )
    parser.add_argument("--region", default=os.environ.get("AWS_REGION", "ap-south-1"))
    args = parser.parse_args()

    table = boto3.resource("dynamodb", region_name=args.region).Table(args.table_name)

    rules = _default_rules(utc_now_iso())
    seeded = 0
    skipped = 0
    for rule in rules:
        rule_id = rule["ruleId"]
        existing = table.get_item(Key={"ruleId": rule_id}).get("Item")
        # Existing rules are kept unless the seed carries a newer version.
        if existing and int(existing.get("version") or 1) >= int(rule["version"]):
            skipped += 1
            print(f"{rule_id} already exists; skipping")
            continue
        table.put_item(Item=rule)
        seeded += 1
        print(f"{'Updated' if existing else 'Seeded'} {rule_id}")

    print(f"Done. Seeded={seeded}, Skipped={skipped}, Total={len(rules)}")


if __name__ == "__main__":
    main()
