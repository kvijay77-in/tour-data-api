# Development Guide
_Last updated: 2026-12-15_

[← Back to README](../README.md)

Complete guide for setting up your development environment, deploying to the dev AWS environment, local testing, and daily development workflows.

## Table of Contents

- [Prerequisites](#prerequisites)
- [Initial Setup](#initial-setup)
- [Deploy to Dev Environment](#deploy-to-dev-environment)
- [Unit Testing](#unit-testing)
- [Code Quality](#code-quality)
- [Useful Commands](#useful-commands)
- [Troubleshooting](#troubleshooting)
- [Support](#support)
- [Advanced: Local Lambda Debugging](#advanced-local-lambda-debugging)

---

## Prerequisites

| Tool | Version | Purpose | Install Guide |
|------|---------|---------|---------------|
| **Python** | 3.11+ | Runtime for Lambda functions | [python.org](https://www.python.org/downloads/) |
| **AWS CLI** | v2 | Interact with AWS services | [Install guide](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html) |
| **SAM CLI** | Latest | Build and deploy SAM applications | [Install guide](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html) |
| **Git** | Any | Version control | [git-scm.com](https://git-scm.com/) |
| **Make** | Any | Optional — shortcut commands | Pre-installed on Linux/Mac |

---

## Initial Setup

### 1. Clone the Repository

```bash
git clone <repository-url>
cd tour-data-api
```

### 2. Set Up Virtual Environment

```bash
python3 -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate
```

The Lambda runtime defaults to Python 3.14; the SAM template also allows Python 3.11, 3.12, and 3.13.

### 3. Install Development Dependencies

```bash
make install-dev
```

This installs `requirements-dev.txt`, `scripts/requirements.txt` and the common and payments layer requirements: local development tools (pytest, moto, pylint, black, boto3). These are **not** deployed to AWS — they are for local development only. Black and pylint are intentionally **not version-pinned**, so newer formatting or lint findings surface early. `make install-sam` installs or upgrades to the latest SAM CLI, and `make install` runs both.

### 4. Run Preflight Check

Verify all tools and configuration are in place:

```bash
make check-config
```

This checks for AWS CLI, SAM CLI, Python, and valid AWS credentials. Fix any reported issues before continuing.

### 5. Configure AWS Credentials

Your terminal needs permission to access your AWS account. Verify:

```bash
aws sts get-caller-identity
```

If you see your account ID, you're all set. If you get an error, follow [AWS credentials and region](deployment.md#aws-credentials-and-region) in the Deployment Guide.

---

## Deploy to Dev Environment

Deploy the application to your AWS dev environment. This creates all AWS resources (API Gateway, Lambda functions, DynamoDB tables, Cognito User Pool, S3 bucket).

Dev is deployed from your feature branch: from a terminal (below), or with the **CI/CD Pipeline** workflow run on that branch (any branch except `develop` and `main`; see the [Deployment Guide](deployment.md#deploying-via-github-actions)). Dev is one stack shared by the team, so the last branch deployed is what runs there. `develop` deploys to test (user testing) and `main` to prod, from GitHub Actions only.

To test the apps against dev, use `expo-dev-client` or your own build (Android first; iPhones registered in Expo for direct installation). The app builds published to the stores point to test or prod.

### Build

```bash
sam build
# or
make build
```

### Deploy

```bash
AWS_PROFILE=tour-data-api-dev-deploy make deploy   # alias of make deploy-dev
```

`make deploy` builds, runs `sam deploy --config-env default --s3-bucket tour-data-api-sam-dev-<account-id>`, and seeds the `AppConfig` and `NotificationRule` defaults. It uses the least-privilege terminal deploy role for dev; the one-time AWS setup is in the [AWS Deploy Access Setup guide](aws-deploy-access-setup.md). Plain `sam deploy` now needs `--s3-bucket` (the config no longer uses `resolve_s3`).

SAM shows a summary of resources to be created/updated and asks for confirmation. Type `y` to proceed.

> **First deployment** creates everything from scratch and takes slightly longer (~5-10 min). Subsequent deployments only update what changed.

### Verify Deployment

After deployment completes, note the outputs:

- **API URL**: Your API endpoint (e.g., `https://<api-id>.execute-api.<region>.amazonaws.com/dev/`)
- **Cognito User Pool ID**: Auto-created user authentication pool
- **Cognito App Client ID**: Client ID for your applications

Retrieve the API URL anytime:

```bash
aws cloudformation describe-stacks \
  --stack-name dev \
  --query "Stacks[0].Outputs[?OutputKey=='ApiEndpoint'].OutputValue" \
  --output text
```

Test the deployment:

```bash
curl <api-url>/v1/tours
```

> **Note**: Most endpoints require JWT authentication. An "Unauthorized" response confirms the API is running correctly. See [Cognito pools, test users, and groups](deployment.md#cognito-pools-test-users-and-groups) for setting up a test user.

---

## Unit Testing

Unit tests use **pytest** with **moto** (AWS service mocking). No AWS credentials or deployed resources needed.

### How It Works

- **moto** creates in-memory mock DynamoDB tables
- Tests run entirely locally — no AWS costs
- Production code remains clean (no test logic mixed in)
- Fixtures in `tests/conftest.py` set up the mock environment
- Test data in `tests/fixtures/mock_data.py`

See [tests/test_lambda_functions.py](../../tests/test_lambda_functions.py) for examples.

### Run All Tests

```bash
pytest
# or
make test
```

### Test Coverage

```bash
pytest --cov=src --cov-report=html
# or
make test-coverage

# Open htmlcov/index.html in your browser to view the report
```

In GitHub Actions, the **CI Checks** (pull requests to `develop` or `main`, and pushes to `develop`) and **CI/CD Pipeline** workflows show the total coverage and a per-file table in the job summary. Coverage is not uploaded to an external service.

### Layer imports

Lambda layers are mounted flat at `/opt/python`, so layer modules are imported by top-level name (`event_engine`, `foundation`, `integration`, `gateway`). `tests/conftest.py` adds `src/layers/common` and `src/layers/payments` to `sys.path`; new tests need no `sys.path` code of their own. Pylint gets the same paths (and `src/functions/payments`) from the `init-hook` in `pyproject.toml`.

### Payments Tests

```bash
pytest tests/test_payments_*.py -v
```

`test_payments_layer_packaging.py` needs the layer requirements installed (`make install-dev`). Settings, merchant and credential-status tests run against moto (`AppConfig`, `TourMaster` and SSM). Configuration is cached for 60 seconds, so tests call `foundation.settings.clear_cache()`. Secrets are cached for 5 minutes (`integration.secrets.clear_cache()`). `test_payments_integration.py` puts a fake `gateway.mock.adapter` module in `sys.modules`; `test_payments_mock_gateway.py` uses the real one, with moto for `PaymentLookup` and a stubbed `urlopen` for callbacks.

### Driving the Mock Gateway

In dev and test, `POST /v1/payments/mock/simulate` on either payments API decides how a mock payment ends; the outcomes are listed under [Mock gateway](../design/payments.md#mock-gateway). It needs an existing order and `mock` attempt, created with the rider order API. Outcomes with a callback are posted to the deployed `PaymentCallbackApi`, so they pass the real signature check. In tests, `test_payments_callbacks.py` routes the stubbed `urlopen` to the callback handler.

### Run Specific Tests

```bash
# Specific test file
pytest tests/test_validation.py

# Specific test function
pytest tests/test_validation.py::test_validate_checkin_success -v

# Tests matching a pattern
pytest -k "checkin" -v
```

### Test Verbosity

```bash
pytest -v      # Verbose output
pytest -vv     # Extra verbose (show print statements)
pytest -l      # Show local variables on failure
```

---

## Code Quality

### Linting

`make lint` runs pylint over `src` and `scripts` (the `PY_PATHS` variable in the Makefile), then `sam validate --lint` on `template.yaml` and `stacks/payments/template.yaml`. All pylint settings live in `pyproject.toml`; do not pass `--disable` flags on the command line. Run it from the repository root, because the `init-hook` paths in `pyproject.toml` are relative.

```bash
make lint                               # Lint src and scripts
```

### Code Formatting

```bash
make format                 # Format src and scripts with Black (rewrites files)
make format-check           # Check only, no changes (used by CI)
```

### Before Committing

Run these in your branch before raising a PR to `develop`. The CI pipeline runs the same targets.

```bash
make format
make check                  # lint + format-check + test
```

### Coding Conventions

#### Date and Time Standards

All date/time values in the project follow **ISO 8601** format. Use these shared helpers from `src/layers/common/models.py`:

| Helper | Format | Example |
|--------|--------|---------|
| `utc_now_iso()` | `YYYY-MM-DDTHH:MM:SSZ` | `2026-03-01T17:00:00Z` |
| `utc_today_iso()` | `YYYY-MM-DD` | `2026-03-01` |

```python
from models import utc_now_iso, utc_today_iso

now = utc_now_iso()    # '2026-03-01T17:00:00Z'
today = utc_today_iso()  # '2026-03-01'
```

**Do NOT use** the deprecated `datetime.utcnow()` or naive `date.today()`:

```python
# WRONG — deprecated in Python 3.12+, scheduled for removal
from datetime import datetime
now = datetime.utcnow().isoformat() + 'Z'

# WRONG — uses local timezone, not UTC
from datetime import date
today = date.today().isoformat()

# CORRECT — timezone-aware, uses datetime.now(timezone.utc) internally
from models import utc_now_iso, utc_today_iso
now = utc_now_iso()
today = utc_today_iso()
```

Timestamps use whole-second precision (no microseconds) for consistency across all API responses, DynamoDB records, and dataclass defaults. All datetime values must include the `Z` (UTC) suffix — non-UTC offsets are rejected by `validate_iso_datetime()`.

#### Input Validation for Date/Time Fields

| Validator | Accepts | Example |
|-----------|---------|---------|
| `validate_iso_date(value)` | `YYYY-MM-DD` | `2026-03-01` |
| `validate_iso_datetime(value)` | ISO 8601 with `Z` suffix | `2026-03-01T17:00:00Z` |
| `validate_time_hhmm(value)` | `HH:MM` (24-hour) | `06:30` |

All validators are in `src/layers/common/validation.py` and raise `ValidationError` on invalid input.

---

## Useful Commands

| Command | Description |
|---------|-------------|
| `make help` | Show all available targets |
| `make install` | Install the latest AWS SAM CLI and development dependencies |
| `make install-dev` | Install `requirements-dev.txt`, script and layer dependencies |
| `make install-sam` | Install or upgrade to the latest AWS SAM CLI |
| `make build` | Build the SAM application |
| `make validate` | Validate the SAM templates (main and payments nested stack) |
| `make deploy` | Alias of `make deploy-dev` |
| `make deploy-dev` | Build, deploy to development and seed defaults (terminal deploy role) |
| `make deploy-env ENV=dev\|test\|prod` | Generic build, deploy and seed used by the targets above and by CI. `ENV=test` and `ENV=prod` are refused unless `CI=true` (set by GitHub Actions) |
| `make local-api` | Start API locally |
| `make sync` | Sync code changes to AWS (fast iteration) |
| `make test` | Run all unit tests |
| `make test-coverage` | Run tests with coverage report |
| `make test-ci` | Run tests with XML coverage report (used by CI) |
| `make lint` | Lint `src` and `scripts` with pylint (rules in `pyproject.toml`) |
| `make format` | Format `src` and `scripts` with Black |
| `make format-check` | Check Black formatting without changing files (used by CI) |
| `make check` | Run lint, format-check and test |
| `make logs FUNCTION=X` | View CloudWatch logs |
| `make logs-function FUNCTION=X` | Tail logs for a specific function |
| `make logs-tail FUNCTION=X` | Alias for logs-function |
| `make invoke FUNCTION=X EVENT=Y` | Invoke a function locally |
| `make package` | Package application for deployment |
| `make clean` | Clean build artifacts |
| `make delete` | Delete stack and tour-specific DynamoDB tables (needs admin credentials) |
| `make cleanup-tour-tables` | Dry run — list tour-specific tables |
| `make cleanup-tour-tables CONFIRM=true` | Delete tour-specific DynamoDB tables |
| `make provision-tour TOUR_ID=X ...` | Provision a new tour with DynamoDB tables |
| `make check-config` | Run preflight checks |
| `make dev-test-setup` | Export env vars for dev API testing |
| `make all` | Run full pipeline: validate, build, test, deploy |

> **Note**: Commands that accept `STACK_NAME` (e.g., `delete`, `cleanup-tour-tables`, `provision-tour`) default to `dev`. Override with `STACK_NAME=test`.

> **Note**: Test (branch `develop`) and production (branch `main`) are deployed only from GitHub Actions. See the [Deployment Guide](deployment.md).

---

## Troubleshooting

### SAM Build Fails

```bash
# Clear cache and rebuild
make clean && make build

# Verify Python version (3.11+ required)
python --version

# Ensure virtual environment is activated
source .venv/bin/activate

# Reinstall dependencies
pip install -r requirements-dev.txt
```

### Deployment Fails

```bash
# Validate template syntax
make validate

# Check AWS credentials
aws sts get-caller-identity

# View CloudFormation events for details
aws cloudformation describe-stack-events --stack-name dev

# Check stack status
aws cloudformation describe-stacks --stack-name dev
```

**Common causes**:
- **Insufficient IAM permissions**: Ensure your AWS user has rights to create Lambda, DynamoDB, API Gateway, S3, Cognito, and IAM roles
- **S3 bucket conflicts**: SAM creates deployment buckets; name conflicts can cause failures
- **Parameter errors**: Check `samconfig.toml` for correct values
- **Resource limits**: Verify you haven't hit AWS service limits

### Lambda Function Errors

```bash
# View recent logs
make logs FUNCTION=YourFunctionName

# Tail logs in real-time
make logs-tail FUNCTION=YourFunctionName

# Test locally
sam local invoke YourFunctionName -e events/your-event.json

# Run unit tests
pytest tests/test_lambda_functions.py -v
```

**Debugging tips**:
- Check CloudWatch Logs for detailed error messages
- Verify function has correct IAM permissions for DynamoDB/S3 access
- Test with sample events in `events/` directory
- Use `print()` statements (output appears in CloudWatch Logs)
- Verify request payload matches expected schema

### DynamoDB Issues

```bash
# List all tables (shared + tour-specific)
aws dynamodb list-tables

# Describe a table
aws dynamodb describe-table --table-name dev-RiderProfile

# Scan a table (dev only, use carefully)
aws dynamodb scan --table-name dev-RiderProfile --limit 10

# Get a specific item
aws dynamodb get-item \
  --table-name dev-RiderProfile \
  --key '{"profileId": {"S": "abc-123-uuid"}}'

# Scan a tour-specific table
aws dynamodb scan --table-name dev-Ride-TOT-2026 --limit 10
```

**Common causes**:
- **Table not found**: Shared tables require `sam deploy`; tour-specific tables require creating a tour via `POST /v1/tours`
- **Access denied**: Check Lambda execution role has DynamoDB permissions
- **Validation errors**: Verify data matches table schema (partition keys, GSIs)
- **Throttling**: On-demand billing is the default; check if provisioned capacity was mistakenly set

### API Gateway Issues

**403 Forbidden / 401 Unauthorized**:
- Verify JWT token is valid and not expired
- Check `Authorization: Bearer <token>` header is present
- Verify Cognito User Pool is configured correctly

**502 Bad Gateway**:
- Check Lambda function logs for errors
- Verify function returns proper response format
- Ensure Lambda timeout is sufficient (default 30s)

---

## Support

1. **Check documentation** in `docs/` folder
2. **CloudWatch Logs** for detailed error messages
3. **SAM template** — review `template.yaml` configuration
4. **AWS Console** — inspect resources directly
5. **GitHub Issues** — create an issue with:
   - Error messages and logs
   - Steps to reproduce
   - Environment details (OS, Python version, SAM version)

### Useful Resources

- [AWS SAM Troubleshooting](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/sam-cli-troubleshooting.html)
- [AWS Lambda Troubleshooting](https://docs.aws.amazon.com/lambda/latest/dg/lambda-troubleshooting.html)
- [DynamoDB Troubleshooting](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Programming.Errors.html)
- [Pytest Documentation](https://docs.pytest.org/)
- [Moto Documentation](https://docs.getmoto.org/)

---

## Advanced: Local Lambda Debugging

> **Optional.** This section is for developers who want to run Lambda functions on their local machine. It requires [Docker](https://www.docker.com/get-started). For most workflows, unit tests (pytest + moto) and the deployed dev API are sufficient.

### Local API with AWS Resources

`sam local start-api` runs Lambda functions locally (via Docker) but connects to **real AWS resources** (DynamoDB, S3). Data changes affect your dev environment.

**Requires**: Docker installed and running, AWS credentials configured, dev environment deployed.

```bash
sam local start-api
# or
make local-api

# API available at http://localhost:3000
```

Example requests:

```bash
curl http://localhost:3000/v1/tours/active
curl http://localhost:3000/v1/tours/TOT-2026/rides
```

### Testing Individual Lambda Functions

```bash
sam local invoke GetActiveTourFunction -e events/get-active-tour.json

# Or with Make
make invoke FUNCTION=GetActiveTourFunction EVENT=events/get-active-tour.json
```

### Troubleshooting Local API

**`sam local start-api` fails to start**:

```bash
# Ensure Docker is running
docker ps

# Build first
sam build

# Check for port conflicts
lsof -i :3000

# Use a different port
sam local start-api --port 3001
```

**Local API can't connect to AWS**:

```bash
aws sts get-caller-identity
aws dynamodb list-tables
```

---

[← Back to README](../README.md)
