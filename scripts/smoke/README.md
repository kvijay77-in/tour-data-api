# Smoke tests

Manual end-to-end checks against a deployed **non-production** stack. They are
not part of CI.

## Tour registration (`tour_registration_smoke.py`)

Runs the whole registration workflow through the real HTTP APIs:

1. Creates an APPLICANT-scope event `EVT-SMK<random>` and an occurrence that
   covers today, and starts it.
2. Two riders pre-register (self-service); their pre-registration IDs are checked.
3. Staff confirms rider A, wait-lists rider B and then confirms B.
4. Staff marks both tour fees paid.
5. Each rider picks the other as roommate; the mutual match is checked.
6. Rider A opts in to an add-on.
7. A self-service attempt on a staff-only activity must fail with `STAFF_ONLY_ACTIVITY`.
8. Staff allocates a Rider ID to A automatically and to B manually.
9. The occurrence is completed and the tour must no longer be listed as open
   for registration.

### Prerequisites

- A provisioned tour in `OPEN` status (pass it with `--tour-id`).
- `scripts/seed_app_config.py` and `scripts/seed_notification_rules.py` have run.
- One ADMINISTRATOR user in the management pool and two rider users whose
  logins are linked to rider profiles. The riders must not yet be applicants
  or riders of the tour.
- AWS credentials that can read `/tour-data-api/<stack>/*` SSM parameters and
  call Cognito `InitiateAuth`.

API URLs and app client IDs are read from the stack's SSM client configuration
parameters (see `docs/design/client-configuration.md`). Credentials come only
from environment variables:

```bash
export SMOKE_MGMT_USERNAME=... SMOKE_MGMT_PASSWORD=...
export SMOKE_RIDER_A_USERNAME=... SMOKE_RIDER_A_PASSWORD=...
export SMOKE_RIDER_B_USERNAME=... SMOKE_RIDER_B_PASSWORD=...
python scripts/smoke/tour_registration_smoke.py --stack-name dev --tour-id TOT-2027
```

The script prints a PASS/FAIL line per check and exits non-zero on failure. It
refuses to run when the stack name or `ENVIRONMENT` contains `prod`.

### Cleaning up

There is no API to delete events, so smoke data stays under the printed
`EVT-SMK…` event ID. The two applicants, their `RiderTours` rows and the
allocated riders also remain. To remove them, run the simulator's registration
clean for the tour (this removes **all** applicants of the tour):

```bash
python scripts/simulate/generate_data.py \
    --scenario scripts/simulate/scenarios/tour_registration.yaml --clean-only
```

(set `tour.tour_id` and `event.event_id` in a copy of the scenario first), or
re-provision a throw-away tour. The scenario takes payments, so this works only
on a `MOCK` stack and also deletes the tour's payment data; see
[Tour registration payments](../simulate/README.md#tour-registration-payments).
