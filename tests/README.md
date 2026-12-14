# Test suite
_Last updated: 2026-12-14_

The backend test suite uses pytest and moto to exercise Lambda handlers and shared modules with mocked AWS services. Tests do not require deployed AWS resources or AWS credentials.

## Run tests

From the repository root, after creating and activating the project virtual environment and installing `requirements-dev.txt` (see the [Development Guide](../docs/guides/development.md)):

```bash
source .venv/bin/activate
pytest tests/ -v
```

Or run the Make target:

```bash
make test
```

## Run targeted tests

Run only what you changed. Activate the virtual environment first (`source .venv/bin/activate`).

| Goal | Command |
|---|---|
| One test file | `pytest tests/test_rbac.py -v` |
| Several test files | `pytest tests/test_rbac.py tests/test_validation.py -v` |
| One test function | `pytest tests/test_rbac.py::test_name -v` |
| One test class | `pytest tests/test_rbac.py::TestClassName -v` |
| One method in a class | `pytest tests/test_rbac.py::TestClassName::test_name -v` |
| Tests matching a keyword | `pytest tests/ -k "checkin and not cancel" -v` |
| Re-run only last failures | `pytest tests/ --lf -v` |
| Stop at first failure | `pytest tests/test_rbac.py -x -v` |
| Show print output | `pytest tests/test_rbac.py -s -v` |

To find test names without running them:

```bash
pytest tests/test_rbac.py --collect-only -q
```

Use the [test organization](#test-organization) table to choose the file that covers the area you changed.

## Coverage

The GitHub Actions workflows run the test suite with coverage reporting and show the result in the job summary. To generate a local HTML coverage report:

```bash
pytest tests/ --cov=src --cov-report=html --cov-report=term
```

## Test organization

| Test file | Coverage |
|---|---|
| `test_lambda_functions.py` | Tour APIs, provisioning, and shared DynamoDB utilities |
| `test_tour_archive.py` | Stopping and resuming a tour archive when an export fails; the payments guard and the retention tag |
| `test_validation.py` | Shared validation helpers |
| `test_rbac.py` | Permission resolution and handler authorization |
| `test_checkin_enhancements.py` | Check-in rules, Rider self-service, ownership, and cancellation safety |
| `test_rider_app_apis.py` | Rider-facing profile and tour APIs |
| `test_rider_exit_apis.py` | Rider exit and baggage custody APIs |
| `test_rider_profile_ownership.py` | Rider profile ownership checks |
| `test_rider_profile_definitions_version_api.py` | Profile definition version behavior |
| `test_profile_schema.py` | Configuration-driven profile schema validation |
| `test_admin_profile_config_api.py` | Administrator profile definition APIs |
| `test_profile_attribute_download_access.py` | Profile file download authorization |
| `test_config_api.py` | Shared configuration read API |
| `test_seed_app_config_profile.py` | Profile configuration seed behavior |
| `test_event_engine_apis.py` | Events, registration, Rider self-records, dates and windows, hotel, and tour-user APIs |
| `test_event_engine_payments.py` | Payment activities: definition rules, lock, record and cancel rules, eligibility dry run, completion items |
| `test_applicant_workflow.py` | Tour registration: applicant lifecycle, effects, transactions, ID allocation, applicant APIs, bootstrap |
| `test_id_sequence.py` | ID sequence formats, overrides, locking, exhaustion, and manual Rider IDs |
| `test_personal_code_admin.py` | ADMINISTRATOR personal-code search and update |
| `test_usermgmt_apis.py` | User management APIs |
| `test_hotel_upload_processor.py` | Hotel allocation upload processing and failure handling |
| `test_notification_framework.py` | Notification inbox, rules, devices, and delivery behavior |
| `test_artifacts_apis.py` | Artifact upload, delete, and manifest APIs |
| `test_tour_provisioning.py` | Runtime tour table provisioning |
| `test_self_service_policy.py` | Ride self-service precedence and the event gate model (including staff-only effects) |
| `test_self_service_routes.py` | SAM route and API assignment checks |
| `test_payments_layer_packaging.py` | No dependency or Lambda runtime package collides with `foundation`, `integration` or `gateway`; the common layer does not import them |
| `test_payments_stack_template.py` | Payments nested stack: function policy and tag rules, mock condition, parameter wiring, payment mode rules, API routes, `AppConfig` partition limit, alarms, JSON log format, credentials access policy |
| `test_payments_settings.py` | Payment settings, switch and cache, merchant validation, credential status, per-tour enable, and their APIs |
| `test_payments_orders.py` | Rider orders and attempts: order rules, guard and lock, idempotency, rate limit, attempt reuse and replacement, gateway failures, listing and ownership |
| `test_payments_callbacks.py` | Callback endpoint: body limit, provider and signature checks, base64 bodies, replays, retry on write failure, mock outcomes end to end |
| `test_payments_event_bridge.py` | Completion bridge: record and applicant status in one transaction, duplicates, overpayments, late and unapplied cases, failures, concurrent changes, notifications |
| `test_payments_offline_requests.py` | Offline payments (record rules, late flag, online attempt in progress, idempotency) and payment requests (validation, repeats, expiry watch, cancel) |
| `test_payments_mgmt_reads.py` | Management summary, order list filters, search and paging, order details and CSV export |
| `test_payments_refunds.py` | Gateway and outside refunds (amount and mode rules, failure, retry, concurrency, idempotency, failure metric), bank reversals and disputes |
| `test_payments_poller.py` | Status poller: lock and interval, backoff, lost callbacks, refunds, poll limit, session and request expiry, metrics |
| `test_payments_settlements.py` | Daily settlement fetch, line matching and mock fees, unknown, mismatched and missing cases, reads |
| `test_payments_exceptions.py` | Exceptions raised once, listed with unmatched bank lines by permission, filtered, paged and resolved |
| `test_payments_notifications.py` | Payment rules end to end to the inboxes, request and exception alerts, one alert per event, due reminders (recipients, validation, cap) |
| `test_payments_bank_upload.py` | Bank CSV formats, parsing and whole-file rejection, duplicate files and lines, match rules, match/unmatch/ignore, report totals and CSV escaping |
| `test_payments_models.py` | `Payment` table items and sparse indexes |
| `test_payments_mock_gateway.py` | Mock gateway: sessions, every outcome, signature round trip, refunds, settlement maths, prod refusal, simulate endpoint ownership and mode checks |
| `test_payments_logging.py` | No VPA, signature or secret field in a payment log call; the logger adds no handler in Lambda's JSON format |
| `test_payments_integration.py` | Adapter registry and prod refusal, secret cache and rotation, callback signature checks, normalised models |
| `test_seed_payment_secrets.py` | Mock gateway secret: created once, never printed, refused for prod |

Shared fixtures are in `conftest.py`; reusable test data is in `fixtures/mock_data.py`. AWS interactions in tests use moto's `mock_aws` context.

See the [Development Guide](../docs/guides/development.md) for environment setup, linting, formatting, and test commands.
