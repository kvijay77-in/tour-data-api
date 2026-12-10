#!/usr/bin/env python3
"""End-to-end smoke test of the tour registration workflow against a deployed stack.

Runs the full pre-register -> decision -> fee -> roommate/add-on -> Rider ID
flow through the real HTTP APIs. Manual use only (never CI, never prod).

API URLs and Cognito app client IDs come from the stack's SSM client
configuration parameters (/tour-data-api/<stack>/<app>/...). Credentials come
from environment variables only:

  SMOKE_MGMT_USERNAME / SMOKE_MGMT_PASSWORD       ADMINISTRATOR user (mgmt pool)
  SMOKE_RIDER_A_USERNAME / SMOKE_RIDER_A_PASSWORD rider with a linked profile
  SMOKE_RIDER_B_USERNAME / SMOKE_RIDER_B_PASSWORD second rider with a linked profile

Both riders must not be applicants or riders of the tour yet.

Usage:
  python scripts/smoke/tour_registration_smoke.py --stack-name dev --tour-id TOT-2027
"""

import argparse
import json
import os
import secrets
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import boto3

ENV_VARS = (
    "SMOKE_MGMT_USERNAME",
    "SMOKE_MGMT_PASSWORD",
    "SMOKE_RIDER_A_USERNAME",
    "SMOKE_RIDER_A_PASSWORD",
    "SMOKE_RIDER_B_USERNAME",
    "SMOKE_RIDER_B_PASSWORD",
)
TIMEOUT_SECONDS = 30


class SmokeFailure(Exception):
    """A smoke step did not produce the expected result."""


class Api:
    """Tiny JSON client for one HTTP API with a bearer token."""

    def __init__(self, base_url, token):
        self.base_url = base_url.rstrip("/")
        self.token = token

    def call(self, method, path, body=None, expect=(200, 201)):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                status, payload = response.status, response.read()
        except urllib.error.HTTPError as exc:
            status, payload = exc.code, exc.read()
        parsed = json.loads(payload or b"{}")
        if status not in expect:
            raise SmokeFailure(f"{method} {path} -> {status}: {parsed.get('error')}")
        return status, parsed


def _ssm_values(ssm, stack_name, app):
    prefix = f"/tour-data-api/{stack_name}/{app}/"
    names = [f"{prefix}api-endpoint", f"{prefix}cognito-app-client-id"]
    response = ssm.get_parameters(Names=names)
    values = {
        item["Name"][len(prefix) :]: item["Value"] for item in response["Parameters"]
    }
    missing = [name for name in names if name[len(prefix) :] not in values]
    if missing:
        raise SmokeFailure(f"Missing SSM parameters: {missing}")
    return values


def _token(cognito, client_id, username, password):
    result = cognito.initiate_auth(
        ClientId=client_id,
        AuthFlow="USER_PASSWORD_AUTH",
        AuthParameters={"USERNAME": username, "PASSWORD": password},
    )
    token = (result.get("AuthenticationResult") or {}).get("IdToken")
    if not token:
        raise SmokeFailure(
            f"No IdToken for {username} (challenge: {result.get('ChallengeName')})"
        )
    return token


def _check(condition, message, results):
    results.append(("PASS" if condition else "FAIL", message))
    if not condition:
        raise SmokeFailure(message)


def run(args):
    if (
        "prod" in args.stack_name.lower()
        or "prod" in os.environ.get("ENVIRONMENT", "").lower()
    ):
        raise SmokeFailure("Refusing to run against a production stack")
    missing = [name for name in ENV_VARS if not os.environ.get(name)]
    if missing:
        raise SmokeFailure(f"Set environment variables: {', '.join(missing)}")

    session = boto3.session.Session(region_name=args.region)
    ssm = session.client("ssm")
    cognito = session.client("cognito-idp")
    mgmt_cfg = _ssm_values(ssm, args.stack_name, "mgmt")
    rider_cfg = _ssm_values(ssm, args.stack_name, "rider")
    staff = Api(
        mgmt_cfg["api-endpoint"],
        _token(
            cognito,
            mgmt_cfg["cognito-app-client-id"],
            os.environ["SMOKE_MGMT_USERNAME"],
            os.environ["SMOKE_MGMT_PASSWORD"],
        ),
    )
    rider_a = Api(
        rider_cfg["api-endpoint"],
        _token(
            cognito,
            rider_cfg["cognito-app-client-id"],
            os.environ["SMOKE_RIDER_A_USERNAME"],
            os.environ["SMOKE_RIDER_A_PASSWORD"],
        ),
    )
    rider_b = Api(
        rider_cfg["api-endpoint"],
        _token(
            cognito,
            rider_cfg["cognito-app-client-id"],
            os.environ["SMOKE_RIDER_B_USERNAME"],
            os.environ["SMOKE_RIDER_B_PASSWORD"],
        ),
    )

    tour = args.tour_id
    today = datetime.now(timezone.utc).date()
    event_id = f"EVT-SMK{secrets.token_hex(3).upper()}"
    base = f"/v1/tours/{tour}/events/{event_id}"
    results = []

    def stamp():
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")[:-4] + "Z"

    staff.call(
        "POST",
        f"/v1/tours/{tour}/events",
        {
            "eventId": event_id,
            "eventName": "Smoke registration",
            "eventType": "SINGLE",
            "location": "Smoke",
            "participantScope": "APPLICANT",
            "startDate": today.isoformat(),
            "endDate": (today + timedelta(days=2)).isoformat(),
            "selfServiceAllowed": True,
            "sequenceEnforced": False,
            "defaultAllowedTypeCodes": [],
            "activities": [
                {
                    "activityId": "ACT-001",
                    "name": "Pre-register",
                    "sequenceNo": 0,
                    "effect": "CREATE_PARTICIPANT",
                    "selfServiceAllowed": True,
                },
                {
                    "activityId": "ACT-002",
                    "name": "Decision",
                    "sequenceNo": 1,
                    "effect": "SET_STATUS",
                    "eligibleStatuses": [
                        "PRE_REGISTERED",
                        "WAIT_LISTED",
                        "NOT_ACCEPTED",
                    ],
                    "decisionOptions": [
                        {
                            "value": "ACCEPT",
                            "label": "Confirm",
                            "targetStatus": "CONFIRMED",
                        },
                        {
                            "value": "WAITLIST",
                            "label": "Wait-list",
                            "targetStatus": "WAIT_LISTED",
                        },
                    ],
                },
                {
                    "activityId": "ACT-003",
                    "name": "Fee",
                    "sequenceNo": 2,
                    "effect": "SET_STATUS",
                    "eligibleStatuses": ["CONFIRMED"],
                    "decisionOptions": [
                        {
                            "value": "PAID",
                            "label": "Paid",
                            "targetStatus": "TOUR_FEE_PAID",
                        }
                    ],
                },
                {
                    "activityId": "ACT-004",
                    "name": "Add-ons",
                    "sequenceNo": 3,
                    "effect": "CAPTURE_INPUT",
                    "selfServiceAllowed": True,
                    "eligibleStatuses": ["TOUR_FEE_PAID"],
                    "inputFields": [
                        {
                            "key": "addons",
                            "label": "Add-ons",
                            "type": "MULTI_SELECT",
                            "options": [
                                {"value": "SINGLE_OCCUPANCY", "label": "Single"}
                            ],
                        }
                    ],
                },
                {
                    "activityId": "ACT-005",
                    "name": "Roommate",
                    "sequenceNo": 4,
                    "effect": "CAPTURE_INPUT",
                    "selfServiceAllowed": True,
                    "eligibleStatuses": ["TOUR_FEE_PAID"],
                    "inputFields": [
                        {
                            "key": "roommate",
                            "label": "Roommate",
                            "type": "PARTICIPANT_REF",
                            "required": True,
                            "refAllowedStatuses": ["TOUR_FEE_PAID", "REGISTERED"],
                        }
                    ],
                },
                {
                    "activityId": "ACT-007",
                    "name": "Allocate",
                    "sequenceNo": 5,
                    "effect": "ALLOCATE_RIDER_ID",
                    "eligibleStatuses": ["TOUR_FEE_PAID"],
                },
            ],
        },
    )
    _, occurrence = staff.call(
        "POST",
        f"{base}/occurrences",
        {
            "startDate": today.isoformat(),
            "endDate": (today + timedelta(days=1)).isoformat(),
            "seq": 1,
        },
    )
    occurrence_id = occurrence["data"]["occurrenceId"]
    occ = f"{base}/occurrences/{occurrence_id.replace('#', '%23')}"
    staff.call("POST", f"{occ}/start", {})
    results.append(("PASS", f"Created and started {occurrence_id}"))

    def self_record(api, activity_id, **extra):
        return api.call(
            "POST",
            f"{occ}/self-records",
            {"activityId": activity_id, "timestamp": stamp(), **extra},
            expect=(201, 403),
        )

    def staff_record(activity_id, participant_id, **extra):
        return staff.call(
            "POST",
            f"{occ}/records",
            {
                "activityId": activity_id,
                "participantId": participant_id,
                "method": "MANUAL",
                "timestamp": stamp(),
                **extra,
            },
        )

    _, a = self_record(rider_a, "ACT-001")
    _, b = self_record(rider_b, "ACT-001")
    a_id, b_id = a["data"]["participantId"], b["data"]["participantId"]
    _check(a_id != b_id, f"Pre-registration IDs issued: {a_id}, {b_id}", results)

    staff_record("ACT-002", a_id, decision="ACCEPT")
    staff_record("ACT-002", b_id, decision="WAITLIST")
    staff_record("ACT-002", b_id, decision="ACCEPT")
    staff_record("ACT-003", a_id, decision="PAID")
    staff_record("ACT-003", b_id, decision="PAID")
    results.append(
        ("PASS", "Decisions (incl. wait-list -> confirmed) and fees recorded")
    )

    self_record(rider_a, "ACT-005", inputs={"roommate": b_id})
    self_record(rider_b, "ACT-005", inputs={"roommate": a_id})
    _, listing = staff.call("GET", f"/v1/tours/{tour}/applicants")
    refs = {
        item["preRegistrationId"]: item.get("participantRefs") or []
        for item in listing["data"]["items"]
    }
    _check(
        any(ref.get("mutual") for ref in refs.get(a_id, [])),
        "Mutual roommate match",
        results,
    )
    self_record(rider_a, "ACT-004", inputs={"addons": ["SINGLE_OCCUPANCY"]})

    status, denied = self_record(rider_a, "ACT-002", outcome="COMPLETED")
    _check(
        status == 403 and denied["error"]["code"] == "STAFF_ONLY_ACTIVITY",
        "Self-service on a staff-only activity is rejected",
        results,
    )

    _, auto = staff_record("ACT-007", a_id)
    auto_id = auto["data"]["allocatedRiderId"]
    _, riders = staff.call("GET", f"/v1/tours/{tour}/riders")
    used = {rider["riderId"] for rider in riders["data"]["riders"]}
    prefix = "".join(ch for ch in auto_id if ch.isalpha())
    manual = next(
        f"{prefix}{n}" for n in range(900, 1000) if f"{prefix}{n}" not in used
    )
    staff_record("ACT-007", b_id, manualRiderId=manual)
    _, mine = rider_a.call("GET", f"/v1/tours/{tour}/applicants/me")
    _, applicant_b = staff.call("GET", f"/v1/tours/{tour}/applicants/{b_id}")
    _, tours_a = rider_a.call("GET", f"/v1/profile/{mine['data']['profileId']}/tours")
    link = next(row for row in tours_a["data"]["tours"] if row["tourId"] == tour)
    _check(
        mine["data"]["riderId"] == auto_id
        and applicant_b["data"]["riderId"] == manual
        and link["riderId"] == auto_id
        and link["preRegistrationId"] == a_id,
        f"Rider IDs allocated and linked: {auto_id} (auto), {manual} (manual)",
        results,
    )

    staff.call("POST", f"{occ}/complete", {"force": True})
    _, open_tours = rider_a.call("GET", "/v1/tours/registration-open")
    still_open = any(item["tourId"] == tour for item in open_tours["data"]["tours"])
    _check(
        not still_open or args.allow_other_open,
        "registrationOpen cleared after completion",
        results,
    )
    return results, event_id


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--stack-name", required=True)
    parser.add_argument("--tour-id", required=True, help="Provisioned PLANNING tour")
    parser.add_argument("--region", default=os.environ.get("AWS_REGION"))
    parser.add_argument(
        "--allow-other-open",
        action="store_true",
        help="Do not fail if another APPLICANT occurrence keeps the tour open",
    )
    args = parser.parse_args()
    results = []
    try:
        results, event_id = run(args)
        print(f"Smoke data left under event {event_id} (see scripts/smoke/README.md)")
    except SmokeFailure as exc:
        results.append(("FAIL", str(exc)))
    for outcome, message in results:
        print(f"[{outcome}] {message}")
    failed = any(outcome == "FAIL" for outcome, _ in results)
    print("RESULT:", "FAIL" if failed else "PASS")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
