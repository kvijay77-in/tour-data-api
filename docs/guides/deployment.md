# Deployment Guide
_Last updated: 2026-12-16_

[← Back to README](../README.md)

This guide covers how deployments run (GitHub Actions and terminal), Cognito setup, and the dev/test/prod environments. The one-time AWS access setup is in the [AWS Deploy Access Setup guide](aws-deploy-access-setup.md). For local development, see the [Development Guide](development.md).

## Table of Contents

- [Overview](#overview)
- [One-Time Setup: AWS Deploy Access](#one-time-setup-aws-deploy-access)
- [Deploying via GitHub Actions](#deploying-via-github-actions)
- [Deploying from Terminal](#deploying-from-terminal)
- [Environments Explained](#environments-explained)
- [What Happens When You Deploy](#what-happens-when-you-deploy)
- [After Deployment: Provisioning a Tour](#after-deployment-provisioning-a-tour)
- [After Deployment: Notification Push Setup](#after-deployment-notification-push-setup)
- [After Deployment: Getting Your API URL](#after-deployment-getting-your-api-url)
- [AWS Resources Reference](#aws-resources-reference)
- [Advanced: Using an existing management Cognito pool](#advanced-using-an-existing-management-cognito-pool)
- [FAQ](#faq)
- [Troubleshooting](#troubleshooting)
- [AWS credentials and region](#aws-credentials-and-region)
- [Cognito pools, test users, and groups](#cognito-pools-test-users-and-groups)

---

## Overview

Deploying means publishing the application to Amazon Web Services (AWS) so your apps can connect to it over the internet.

Deployments use **least-privilege, short-lived AWS credentials** only — no static access keys:

| Environment | How it is deployed | Credentials |
|---|---|---|
| **dev** | GitHub Actions run on any branch except `develop` and `main`, or a terminal (`make deploy-dev`) | GitHub OIDC role (any branch except `develop` and `main`) or terminal deploy role |
| **test** | GitHub Actions run on branch `develop` **only** | GitHub OIDC role (branch `develop` only) |
| **prod** | GitHub Actions run on branch `main` **only** | GitHub OIDC role (branch `main` only), in the separate prod AWS account |

The GitHub workflow is **manual** (*Run workflow*): there is no automatic deployment on merge, and the environment is not chosen by hand — it follows the branch. `develop` is reserved for user testing (test) and `main` for production; developers deploy their feature branches to dev. Test and production cannot be deployed from a terminal: `make deploy-env ENV=test|prod` refuses to run unless `CI=true`, which GitHub Actions sets automatically (this is a safeguard against mistakes; the real enforcement is the OIDC role trust policy and the absence of a terminal role for test and prod).

Dev is a single stack shared by all developers: the last branch deployed is what runs there. Coordinate dev deployments within the team.

The workflow and the Makefile share the same commands, so what runs in CI can be reproduced locally:

| Workflow step | Make target |
|---|---|
| Install dependencies | `make install-dev` |
| Linters | `make lint`, `make format-check` |
| Unit tests | `make test-ci` |
| Coverage summary (job summary) | `python -m coverage report` |
| Install SAM CLI (latest version) | `make install-sam` |
| Validate / build | `make validate`, `make build` |
| Build, deploy and seed | `make deploy-env ENV=<dev\|test\|prod>` |

---

## One-Time Setup: AWS Deploy Access

An AWS administrator performs the setup once per AWS account (non-prod and prod), following the [AWS Deploy Access Setup guide](aws-deploy-access-setup.md). It creates, per environment, a CloudFormation stack (`tour-data-api-deploy-access-<env>`) with the deploy roles, their permissions, a permissions boundary for Lambda roles, and the SAM artifacts bucket. It also covers the GitHub branches, the OIDC provider and the verification checks.

After the setup, the repository needs only these GitHub Actions secrets (role ARNs from the stack outputs):

| Secret | Used for |
|---|---|
| `AWS_DEPLOY_ROLE_ARN_DEV` | Deployments of any branch except `develop` and `main` to dev |
| `AWS_DEPLOY_ROLE_ARN_TEST` | Deployments of branch `develop` to test |
| `AWS_DEPLOY_ROLE_ARN_PROD` | Deployments of branch `main` to prod |

`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, their `_PROD` variants and `AWS_DEPLOY_ROLE_ARN` are no longer used and should be deleted.

---

## Deploying via GitHub Actions

### Step-by-Step

1. Go to your GitHub repository → **Actions** tab
2. In the left sidebar, click **CI/CD Pipeline**
3. Click **Run workflow**
4. Select the **branch** to deploy — there are no other options:
   - `main` → deploys to **prod**
   - `develop` → deploys to **test**
   - any other branch → deploys to **dev**
   - a tag is rejected in the first job with a clear message
5. Click the green **Run workflow** button to start

### Monitoring Progress

The pipeline runs these stages:

| Stage | What It Does | Duration |
|---|---|---|
| **Resolve environment** | Maps the branch to the environment and deploy role, rejects tags | seconds |
| **Run Tests** | Code quality checks, linting, and automated unit tests | ~1-2 min |
| **Build Application** | Validates the SAM template and builds the code | ~1-2 min |
| **Deploy to [env]** | Builds, deploys to AWS, seeds `AppConfig`/`NotificationRule` defaults, prints the API endpoints | ~3-5 min |

Deployments to the same environment never overlap (a second run waits for the first). A green checkmark (✓) means success. A red X means something went wrong — see [Troubleshooting](#troubleshooting).

After a successful deployment, the API endpoints appear in the job summary and the *Show API endpoints* step. See [Getting Your API URL](#after-deployment-getting-your-api-url).

---

## Deploying from Terminal

For **dev** only. Test is deployed only through GitHub Actions on `develop`, and production only through GitHub Actions on `main`.

Terminal deployments use the least-privilege *terminal deploy role* created by the setup ([profile configuration](aws-deploy-access-setup.md#step-5-terminal-profile)) — not an administrator profile:

```bash
# Dev: build, deploy, seed AppConfig and NotificationRule
AWS_PROFILE=tour-data-api-dev-deploy make deploy-dev
```

`make deploy` is an alias of `make deploy-dev`. The make targets look up your account ID and pass the stack's SAM artifacts bucket. If you run SAM directly, pass the bucket yourself (the config no longer uses `resolve_s3`):

```bash
sam build
sam deploy --config-env default --s3-bucket tour-data-api-sam-dev-<account-id>
```

> **Prerequisites**: the dev deploy-access stack exists and your AWS CLI profile assumes its terminal role. See [AWS credentials and region](#aws-credentials-and-region). Deleting a stack (`make delete`) needs administrator credentials; the deploy roles cannot delete.

### Nested stack check

`make deploy*` (terminal and GitHub Actions) first compares the nested stacks of the deployed stack with `template.yaml`, and stops if the deployment would remove one. This typically happens when a branch without that nested stack is deployed over one that has it. Merge the branch that defines it, then deploy again.

Without this check CloudFormation tries to delete the nested stack. The deploy roles cannot, so the update still reports success, the nested stack is left orphaned, and the next deployment that defines it fails with "already exists" errors. An administrator then has to delete the orphaned stack.

To remove a nested stack on purpose, deploy to dev from a terminal with administrator credentials, which can delete it:

```bash
ALLOW_NESTED_STACK_REMOVAL=true make deploy-dev
```

Deleting the nested stack also deletes its data, unless its resources are retained. Test and prod are deployed only through GitHub Actions, which has no override: there, the removal needs an administrator and a deliberate change to the workflow.

Running `sam deploy` or `make sync` directly skips the check.

---

## Payments nested stack

`sam build` and `sam deploy` handle the nested `PaymentsStack` together with the main stack; there is nothing to deploy separately. `samconfig.toml` passes `CAPABILITY_AUTO_EXPAND` (required for nested stacks) and sets `PaymentAllowedModes` per environment:

| Environment | `PaymentAllowedModes` |
|---|---|
| dev, test | `MOCK,SANDBOX` |
| prod | `LIVE` (any other value fails the deployment) |

`PaymentCallbackReservedConcurrency` sets the reserved concurrency of the public callback function (default `10`; `0` reserves none). `samconfig.toml` sets it to `0` for dev only, because that account's Lambda quota (10 concurrent executions) is too low to reserve any. Remove the override once the quota is raised to 20 or more.

> **Before the first deployment that includes `PaymentsStack`:** update the deploy-access stack of that environment ([Step 3](aws-deploy-access-setup.md#step-3-deploy-access-stacks)). Without it the deployment is denied, and a partly created nested stack can only be removed by an administrator.

After the deployment, `make deploy-env` also runs `scripts/seed_payment_secrets.py` for dev and test. It creates the mock gateway's signing secret `/<env>/payments/mock/callback-secret` (SSM SecureString) once, never overwrites or prints it, skips stacks that do not allow `MOCK`, and refuses prod. Run it by hand after a plain `sam deploy`:

```bash
make seed-payment-secrets STACK_NAME=dev
```

The `AppConfig` seed adds `PAYMENT/SETTINGS` (payments off; mode `MOCK` in dev and test, `LIVE` in prod) and `BANK_CSV_FORMAT/DEFAULT`, insert-only.

To prepare for payments:

1. Re-provision each provisioned tour once with `PUT /v1/tours/{tourId}/provision` to create its `Payment-{tourId}` table.
2. Give the apps the new `payments-api-endpoint` parameters ([Client app configuration](../design/client-configuration.md)).
3. An `ADMINISTRATOR` switches payments on (`PUT /v1/payments/settings`) and enables each tour (`PUT /v1/tours/{tourId}/payments/enabled`). In `MOCK` mode a rider payment then completes through the mock gateway's callback.

The stack output `PaymentCallbackEndpoint` is the base URL a gateway provider posts to (`/v1/payments/callbacks/{provider}`); enter it in the provider's dashboard when a real provider is added. The callback function reserves 10 concurrent executions per environment (`PaymentCallbackReservedConcurrency`), and AWS refuses the deployment when that would leave the account less than its minimum of 10 unreserved concurrent executions. A new account has a quota of 10, so request an increase to 20 or more (*Service Quotas > Lambda > Concurrent executions*); until then set the parameter to `0`. Check *Lambda > Account settings* in a new account.

```mermaid
flowchart LR
    A[deploy-access stack<br/>up to date] --> B[make deploy-env<br/>main stack + PaymentsStack]
    B --> C[seeds: AppConfig,<br/>notification rules, mock secret]
    C --> D[re-provision tours]
    D --> E[switch payments on]
    B -. real provider only .-> F[credentials access stack<br/>and administrator guide]
    F --> E
```

For a real provider, deploy the [credentials access stack](aws-deploy-access-setup.md#step-9-payment-credentials-access) and give the Administrator the [Payment gateway credentials](payments-gateway-credentials.md) guide. `PaymentsStack` also creates seven CloudWatch [alarms](../design/payments.md#security-and-operations). Like the other alarms of the platform, they have no notification action, so check them in CloudWatch.

---

## Environments Explained

Three independent environments, each with their own AWS resources, databases, and API URL. Changes to one environment do **not** affect the others. Dev and test share the non-prod AWS account; prod is in a separate account.

| Environment | Stack Name | Purpose |
|---|---|---|
| **dev** | `dev` | Development and experimentation, deployed from feature branches. Dev app builds are made by developers (`expo-dev-client` or their own builds) |
| **test** | `test` | User testing and pre-production verification, deployed from `develop`. The app builds published to the stores use test or prod |
| **prod** | `prod` | Live production system used during tours |

Each environment gets its own API URL:
- Dev: `https://<id>.execute-api.<region>.amazonaws.com/dev/`
- Test: `https://<id>.execute-api.<region>.amazonaws.com/test/`
- Prod: `https://<id>.execute-api.<region>.amazonaws.com/prod/`

> **Recommendation**: Always deploy and verify in **dev** or **test** before deploying to **prod**.

---

## AWS credentials and region

Use AWS IAM Identity Center (SSO) or another approved short-lived credential mechanism when available. AWS CLI and SAM CLI use the same active credentials:

```bash
aws configure sso
aws sso login --profile <profile-name>
aws sts get-caller-identity --profile <profile-name>
```

For temporary credentials from an assumed role, set the returned `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, and `AWS_SESSION_TOKEN` in the current shell. Do not commit credentials or place secrets directly in command history. GitHub deployments use OIDC rather than long-lived keys. For terminal deployments of dev, use the profile that assumes the terminal deploy role ([setup](aws-deploy-access-setup.md#step-5-terminal-profile)); administrator credentials are only needed for the one-time setup and for deleting stacks.

The AWS region is pinned to `ap-south-1` in `samconfig.toml` (all config-envs) and in the GitHub Actions workflow (`AWS_REGION`). Verify the active account before deployment.

## Management web CORS

The `ManagementWebAllowedOrigins` parameter (comma-separated origins) restricts CORS on the management HTTP API and the artifacts bucket. Set it per config-env in `samconfig.toml` `parameter_overrides` (`[default]` is the dev stack, plus `[test]` and `[prod]`). Empty keeps the wildcard policy.

- The hosting stack `tour-mgmt-web-<env>` is owned and deployed by `tour-mgmt-app`.
- Redeploy the backend only when the site URL changes (for example, the hosting stack is recreated).
- Dev allows the deployed Dev site origin and `http://localhost:8081` (Expo web dev). Test keeps the wildcard.
- Prod allows https origins only, no localhost.

### Dev verification

After `make deploy-dev`, the changeset must modify only `TourDataApi` and `ArtifactsBucket` (no replacement). Verify with `curl`:

- API preflight (`OPTIONS`) with the site origin, `Access-Control-Request-Method: GET`, and request headers `authorization,content-type,if-none-match` returns that origin in `access-control-allow-origin`; an unlisted origin returns none.
- An authorized `GET` with the site origin exposes `etag` in `access-control-expose-headers`.
- Artifacts bucket preflight with request method `PUT` and header `content-type` is allowed.
- RiderApi preflight is unchanged (wildcard).

Verified 2026-10-07 (dev): all five checks passed (allowed-origin preflight, disallowed-origin preflight, `etag` exposed on an authorized GET, artifacts bucket `PUT` preflight, RiderApi wildcard unchanged).

### TODO Items

#### Hardcoded Origins and Region

Origins are hardcoded in `samconfig.toml` by owner decision (2026-10-07), an exception to the no-hardcoding rule. TODO: move them to a GitHub Environment variable.

The region (`ap-south-1`) is likewise hardcoded in `samconfig.toml` and `ci-cd.yml`. TODO: move it to a GitHub Environment variable.

#### Prod management web CORS

Deferred until the Mgmt App production deployment, which is scheduled only after full user testing succeeds. Then:

1. Get the Prod site origin (https only, no localhost) from the `tour-mgmt-web-prod` hosting stack.
2. In `samconfig.toml` `[prod.deploy.parameters]`, add `ManagementWebAllowedOrigins=\"<Prod site origin>\"` to `parameter_overrides`.
3. Run the CI/CD workflow on `main` (production is deployed from GitHub Actions only). The changeset must modify only `TourDataApi` and `ArtifactsBucket`.
4. Repeat the [Dev verification](#dev-verification) checks against prod and record the date and results here.

## Cognito pools, test users, and groups

The backend template owns both Cognito pools:

- **Management pool** (`{stack}-mgmt-users`): used by management APIs. By default, SAM creates the pool and app client. `CognitoUserPoolArn` and `CognitoAppClientId` can instead point the management API at an existing pool/client.
- **Rider pool** (`{stack}-rider-users`): created and managed by this backend for the Rider API. It has its own app client and the `RIDER` group. Self-registered riders are added to `RIDER` automatically by the pool's PostConfirmation trigger (on sign-up confirmation and forgot-password confirmation); users created with `AdminCreateUser` are not.

Pools, app clients and groups have `DeletionPolicy: Retain`: removing them from the template or deleting the stack leaves them, and their users, in place. Removing a pool is a manual administrator step. Do not rename their logical IDs (`MgmtUserPool`, `RiderUserPool` and so on): CloudFormation would create new, empty pools. The 10 shared DynamoDB tables and the two application buckets are retained in the same way.

When the management pool is created by this stack, it creates `ADMINISTRATOR`, `SUPER_USER`, `HOTEL_STAFF`, `GUEST`, and the initial pit-stop groups `PS_1_USER` through `PS_5_USER`. If you configure an existing management pool, its groups must be managed outside this template. Backend authorization accepts valid `PS_<n>_USER` names even when the numeric suffix is not one of the initial groups. Exact permission mappings are in [RBAC](../design/rbac.md).

After deployment, retrieve the pool and app client IDs from these CloudFormation outputs:

| Purpose | Pool ID output | App client ID output |
|---|---|---|
| Management | `CognitoUserPoolIdOutput` | `CognitoAppClientIdOutput` |
| Rider | `CognitoRiderUserPoolIdOutput` | `CognitoRiderAppClientIdOutput` |

The management outputs are omitted when an existing management pool and app client are configured; use the supplied IDs instead. The rider pool and client are always created by this backend. Create a management test user and set a permanent password:

```bash
aws cognito-idp admin-create-user \
  --user-pool-id <management-pool-id> \
  --username <test-user> \
  --user-attributes Name=email,Value=<test-user-email> \
  --message-action SUPPRESS

read -r -s -p "Test-user password: " TEST_USER_PASSWORD
printf '\n'
aws cognito-idp admin-set-user-password \
  --user-pool-id <management-pool-id> \
  --username <test-user> \
  --password "$TEST_USER_PASSWORD" \
  --permanent
unset TEST_USER_PASSWORD
```

Assign the management user to the appropriate group:

```bash
aws cognito-idp admin-add-user-to-group \
  --user-pool-id <management-pool-id> \
  --username <test-user> \
  --group-name ADMINISTRATOR
```

The rider pool's corresponding group is `RIDER`:

```bash
aws cognito-idp admin-add-user-to-group \
  --user-pool-id <rider-pool-id> \
  --username <test-user> \
  --group-name RIDER
```

**Existing riders:** the trigger only acts on confirmations made after it is deployed. After the first deployment to each environment, add the already confirmed riders (including any store-reviewer account) once, using the `admin-add-user-to-group` command above for each username. Riders receive the group in their next token (sign in again, or the next token refresh).

If the `AddRiderToGroupFailureAlarm` alarm fires, find the pool ID and username in the `AddRiderToGroupFunction` ERROR log and add the user with the same command.

Use the matching pool's app client to obtain an ID token for API testing. The app client must allow `USER_PASSWORD_AUTH`; this backend's generated app clients do. For a management test user, set `MANAGEMENT_APP_CLIENT_ID` to the `CognitoAppClientIdOutput` value (or the supplied client ID), then run:

```bash
read -r -p "Test username: " TEST_USER
read -r -s -p "Test password: " TEST_USER_PASSWORD
printf '\n'
ID_TOKEN=$(aws cognito-idp initiate-auth \
  --auth-flow USER_PASSWORD_AUTH \
  --client-id "$MANAGEMENT_APP_CLIENT_ID" \
  --auth-parameters "USERNAME=$TEST_USER,PASSWORD=$TEST_USER_PASSWORD" \
  --query 'AuthenticationResult.IdToken' \
  --output text)
unset TEST_USER_PASSWORD
```

Send the ID token in the `Authorization` header when calling the API. Do not create a separate rider user pool in an app repository.

---

## What Happens When You Deploy

### Stage 1: Tests (~1-2 min)

Runs automated checks. If any test fails, deployment **stops** and nothing changes in your live system.
- Code quality checks (linting)
- Code formatting verification
- Automated unit tests

### Stage 2: Build (~1-2 min)

Packages the application code:
- Validates the infrastructure configuration
- Bundles the Lambda functions with their dependencies
- Prepares packages for upload to AWS

### Stage 3: Deploy to AWS (~3-5 min)

Creates or updates all required resources in your AWS account, then seeds the `AppConfig` and `NotificationRule` defaults (and, in dev and test, the mock payment secret) and prints the API endpoints.

**First deployment creates:**

| Resource | Count | Purpose |
|---|---|---|
| API Gateway (HTTP API) | 5 | Management, rider, the two payments APIs and the payment callback API |
| Cognito User Pools + App Clients | 2 | Management and rider authentication (both managed by this backend) |
| Lambda Functions | Multiple | Business logic for each API endpoint |
| Lambda Layers | 2 | Shared utilities (all functions); payment modules (created by `PaymentsStack`) |
| Nested stack | 1 | `PaymentsStack` ([Architecture](../design/architecture.md#payments-stack)) |
| DynamoDB Tables (shared) | 10 | RiderProfile, RiderTours, RiderCognitoUser, TourMaster, AppConfig, NotificationRule, RiderNotification, MgmtNotification, RiderPushDevice, MgmtPushDevice |
| DynamoDB Tables (payments) | 2 | PaymentLookup, PaymentReconciliation |
| S3 Buckets | 3 | Private rider photos, tour artifacts/uploads, and payment statements/reports |
| EventBridge Scheduler schedules | 2 | Payment status poller (every minute) and settlement fetch (every hour), created by `PaymentsStack` |
| SQS Queue (DLQ) | 1 | Push sender event-source failure destination |
| CloudWatch alarms (payments) | 7 | Callback, poller, refund, settlement and bank upload failures, created by `PaymentsStack` |
| SSM Parameters | 10 | Public app connection values under `/tour-data-api/<env>/mgmt/` and `/rider/` ([Client app configuration](../design/client-configuration.md)) |
| IAM Roles | Multiple | Security permissions per function |
| CloudWatch Log Groups | Multiple | Monitoring and debugging logs |
| JWT Authorizer | 1 | Validates user login tokens |

**Tour-specific tables** (created at runtime when a tour is provisioned via the CLI script, `PUT /v1/tours`, or `POST /v1/tours` with `"provisioning": true`):
- `TourRider-{tourId}` — Rider enrollment
- `Ride-{tourId}` — Daily rides and routes
- `CheckIn-{tourId}` — Check-in records
- `User-{tourId}` — Staff accounts
- `Notification-{tourId}` — Tour notifications
- `NotificationArchive-{tourId}` — Archived/read tour notifications
- `Artifacts-{tourId}` — Tour and ride artifact metadata
- `Event-{tourId}` — Event definitions
- `EventOccurrence-{tourId}` — Event occurrences
- `EventActivityLogs-{tourId}` — Event activity records
- `EventRegistration-{tourId}` — Event occurrence registrations
- `Hotel-{tourId}` — Hotel master data
- `RoomAllocation-{tourId}` — Per-night rider room allocations
- `TourApplicant-{tourId}` — Tour registration applicants
- `Payment-{tourId}` — Payment orders, attempts, refunds, reversals and timeline

When a tour is archived, these tables can be exported and deleted to save costs.

**Subsequent deployments**: Only changed resources are updated. Databases and stored data are **never deleted** during updates.

---

## After Deployment: Provisioning a Tour

After the stack is deployed, tour-specific tables must be created before the tour can be used. There are two methods:

### Method 1: CLI Script (Deployment Method)

Use the provisioning script to create a tour and its tables directly from the command line. This is ideal for initial setup or automated deployment pipelines.

```bash
# Using Make target
make provision-tour \
  TOUR_ID=TOT-2026 \
  TOUR_NAME="Tour of Tamilnadu 2026" \
  START_DATE=2026-02-10 \
  END_DATE=2026-02-17 \
  RIDE_COUNT=8

# Using Python script directly (more options available)
python scripts/provision_tour.py \
  --stack-name dev \
  --tour-id TOT-2026 \
  --name "Tour of Tamilnadu 2026" \
  --start-date 2026-02-10 \
  --end-date 2026-02-17 \
  --ride-count 8 \
  --description "Season 2: Chera Nadu II" \
  --environment dev
```

For production environments:
```bash
make provision-tour \
  STACK_NAME=prod \
  TOUR_ID=TOT-2026 \
  TOUR_NAME="Tour of Tamilnadu 2026" \
  START_DATE=2026-02-10 \
  END_DATE=2026-02-17 \
  RIDE_COUNT=8 \
  ENV=prod
```

The script creates the Tour record in the shared TourMaster table and provisions 15 tour-specific DynamoDB tables (TourRider, Ride, CheckIn, User, Notification, NotificationArchive, Artifacts, Event, EventOccurrence, EventActivityLogs, EventRegistration, Hotel, RoomAllocation, TourApplicant, Payment).

It also looks up the stack's `PushSenderFunction` and connects the `Notification-{tourId}` table stream to it so tour notifications are pushed. Your AWS credentials need `cloudformation:DescribeStackResource`, `lambda:ListEventSourceMappings` and `lambda:CreateEventSourceMapping`. If the lookup fails, the script prints a warning; fix it later with `PUT /v1/tours/{tourId}/provision` (see [Notification Push Setup → step 6](#6-connect-existing-tours-to-push-sender)).

### Method 2: API Endpoint (Runtime Method)

External applications (such as the Check-In App) can create tours programmatically via the API:

```bash
curl -X POST https://<api-url>/v1/tours \
  -H "Authorization: Bearer <jwt-token>" \
  -H "Content-Type: application/json" \
  -d '{
    "tourId": "TOT-2026",
    "name": "Tour of Tamilnadu 2026",
    "startDate": "2026-02-10",
    "endDate": "2026-02-17",
    "rideCount": 8,
    "description": "Season 2: Chera Nadu II"
  }'
```

By default, `POST /v1/tours` creates only the TourMaster record. To provision the 15 tour-specific DynamoDB tables in the same request, include `"provisioning": true`. The `provisioning` request attribute is not stored in TourMaster.

```bash
curl -X POST https://<api-url>/v1/tours \
  -H "Authorization: Bearer <jwt-token>" \
  -H "Content-Type: application/json" \
  -d '{
    "tourId": "TOT-2026",
    "name": "Tour of Tamilnadu 2026",
    "startDate": "2026-02-10",
    "endDate": "2026-02-17",
    "rideCount": 8,
    "description": "Season 2: Chera Nadu II",
    "provisioning": true
  }'
```

When API provisioning is requested, it uses the same shared provisioning logic as the CLI method.

To update an existing TourMaster item, use `PUT /v1/tours`. By default, `provisioning` is `false`, so only the TourMaster item is updated. Sending `"provisioning": true` provisions tour tables only when `provisionedAt` is absent, then records that timestamp. Repeat provisioning through this endpoint is rejected. To create missing or newly defined table types after the tour has been provisioned, use `PUT /v1/tours/{tourId}/provision`; it reruns provisioning without changing TourMaster or `provisionedAt`.

> **Note**: The API method is designed for use by external apps like the Check-In App. The actual integration from these apps is out of scope for this project — this API capability is provided for their use.

---

## After Deployment: Notification Push Setup

Notification inbox storage works immediately after deployment, but **push delivery** requires extra configuration because Expo access tokens are stored in SSM SecureString parameters.

### 1) Set Expo access tokens in SSM (required for push send)

Use the bootstrap script (or Make target) to create/update both SecureString parameters expected by push sender:

```bash
# Recommended: provide tokens via env vars to avoid shell history leaks
export EXPO_RIDER_ACCESS_TOKEN="your-rider-expo-access-token"
export EXPO_MGMT_ACCESS_TOKEN="your-mgmt-expo-access-token"

make setup-notification-push STACK_NAME=dev OVERWRITE=true
```

Equivalent direct script usage:

```bash
python scripts/setup_notification_push.py \
  --stack-name dev \
  --overwrite
```

Default parameter paths (when not overridden in SAM parameters):
- `/${stackName}/push/expo-token/rider`
- `/${stackName}/push/expo-token/mgmt`

> If you use custom SSM paths in deployment overrides (`ExpoTokenParamRider`, `ExpoTokenParamMgmt`), the value must start with `/` (e.g. `/shared/expo/rider`), and you must pass matching `--rider-param-path` and `--mgmt-param-path` during bootstrap.

> All Make targets in this section default to `REGION=ap-south-1`. If your stack is in another region, add `REGION=<your-region>`.

> **Rotating a token:** the push sender caches the token value in memory. After updating SSM with `OVERWRITE=true`, redeploy (or update any `PushSenderFunction` configuration) so warm instances pick up the new value.

### 2) Seed notification defaults (required for complete framework behavior)

`make deploy`, `make deploy-dev` and the GitHub Actions pipeline already run both seeds automatically after the deploy. Run them manually only when deploying with plain `sam deploy`. Both seeds are safe to re-run. The `AppConfig` seed is insert-only. The `NotificationRule` seed keeps existing rules unless the seed carries a newer `version` of a rule, which then overwrites the stored rule. The deploy roles may only `GetItem`/`PutItem` on `AppConfig` and `NotificationRule` for this purpose; seeding other tables needs different credentials.

```bash
make seed-app-config STACK_NAME=dev
make seed-notification-rules STACK_NAME=dev
```

Or run both through bootstrap:

```bash
make setup-notification-push STACK_NAME=dev SEED_APP_CONFIG=true SEED_RULES=true
```

### 3) Expo setup (mobile delivery gateway)

In Expo account/projects used by `tour-rider-app` and `tour-mgmt-app`:
1. Enable Push Notifications for both apps.
2. Create an Expo access token (Account settings → Access tokens; a robot user token is recommended). Access tokens are account-scoped, not project-scoped — if both apps are owned by the same Expo account, the same token can be used for both SSM parameters.
3. Provide those token values to backend SSM parameters above.

### 4) Apple setup (APNs for iOS)

In Apple Developer + Expo/EAS for each iOS app:
1. Enable Push Notifications capability for app bundle ID.
2. Create APNs auth key/certificate (recommended: auth key).
3. Upload/configure credentials in Expo/EAS for the corresponding iOS project.
4. Build and install app with push entitlements enabled.

### 5) Google setup (FCM for Android)

In Firebase/Google Cloud + Expo/EAS for each Android app:
1. Create/select Firebase project for the app and register the Android package name.
2. Add the generated `google-services.json` to the app project config.
3. Create an FCM V1 service account key (JSON) and upload it to EAS for the Android app (the legacy FCM server key is deprecated).
4. Build and install app with updated push config.

### 6) Connect existing tours to push sender

Each `Notification-{tourId}` table needs its own stream connection to `PushSenderFunction`. Tours provisioned through the API or CLI after this setup are connected automatically. Tours provisioned earlier (or where provisioning logged a push sender mapping warning) store notifications in the inbox but do not push. Fix each such tour once:

```bash
curl -X PUT https://<api-url>/v1/tours/<tourId>/provision \
  -H "Authorization: Bearer <jwt-token>"
```

This skips existing tables and creates the missing stream connection. Verify with:

```bash
aws lambda list-event-source-mappings \
  --function-name <PushSenderFunction physical name> \
  --query "EventSourceMappings[].EventSourceArn"
```

### 7) Runtime verification checklist

1. Register a device token using `POST /v1/notifications/devices`.
2. Send a test announcement with `POST /v1/notifications`.
3. Verify:
   - inbox item in `RiderNotification`/`MgmtNotification`/`Notification-{tourId}`,
   - push sender Lambda logs,
   - delivered push on device.
4. If missing, verify SSM parameter names and values, then check `PushSenderDlq` and associated CloudWatch alarm.

---

## After Deployment: Getting Your API URL

### From GitHub Actions

1. Open the completed workflow run
2. The `ApiEndpoint` and `RiderApiEndpoint` values are listed in the run's summary, and in the **Show API endpoints** step of the **Deploy to [environment]** job

### From Terminal

```bash
# Dev
aws cloudformation describe-stacks \
  --stack-name dev \
  --query "Stacks[0].Outputs[?OutputKey=='ApiEndpoint'].OutputValue" \
  --output text

# Test
aws cloudformation describe-stacks \
  --stack-name test \
  --query "Stacks[0].Outputs[?OutputKey=='ApiEndpoint'].OutputValue" \
  --output text

# Prod
aws cloudformation describe-stacks \
  --stack-name prod \
  --query "Stacks[0].Outputs[?OutputKey=='ApiEndpoint'].OutputValue" \
  --output text
```

### For the app repositories

The management and rider app pipelines do not need these values copied by hand. Each deployment publishes the API URLs, Cognito pool and app client IDs, and region to SSM, and the app repositories read them through read-only roles. See [Client app configuration](../design/client-configuration.md) and [AWS Deploy Access Setup, Step 8](aws-deploy-access-setup.md#step-8-client-app-config-read-access). To list them:

```bash
aws ssm get-parameters-by-path --path /tour-data-api/dev --recursive \
  --query "Parameters[].[Name,Value]" --output table
```

### Verify

```bash
curl <api-url>/v1/tours
```

An "Unauthorized" response means the API is running and the route requires authentication. See [Cognito pools, test users, and groups](#cognito-pools-test-users-and-groups) for test setup.

---

## AWS Resources Reference

Detailed inventory of everything deployment creates in your AWS account.

### Lambda Functions

| Function | Endpoint | Purpose |
|---|---|---|
| GetActiveTourFunction | `GET /v1/tours/active` | Get all currently active tours |
| GetTourFunction | `GET /v1/tours/{tourId}` | Get tour details |
| ListToursFunction | `GET /v1/tours` | List all tours |
| CreateTourFunction | `POST /v1/tours` | Create tour and optionally provision tables |
| UpdateTourFunction | `PUT /v1/tours` | Update tour and optionally provision it for the first time |
| ProvisionTourFunction | `PUT /v1/tours/{tourId}/provision` | Re-provision missing tour tables without updating TourMaster |
| ArchiveTourFunction | `POST /v1/tours/{tourId}/archive` | Archive completed tour |
| GetRiderProfileFunction | `GET /v1/riders/profile/{profileId}` | Get rider profile |
| ListRiderTourParticipationsFunction | `GET /v1/profile/{profileId}/tours` | List rider participation details across all tours for a profile |
| GetRiderTourParticipationFunction | `GET /v1/profile/{profileId}/tours/{tourId}` | Get rider participation details for one tour |
| UpdateRiderProfileFunction | `PUT /v1/riders/profile/{profileId}` | Update rider profile |
| GetTourRidersFunction | `GET /v1/tours/{tourId}/riders` | List tour riders |
| GetTourRiderNamesFunction | `GET /v1/tours/{tourId}/riders/names` | List tour riders with riderId and name only |
| GetTourRiderByIdFunction | `GET /v1/tours/{tourId}/riders/{riderId}` | Get specific tour rider |
| GetTodaysRideFunction | `GET /v1/tours/{tourId}/rides/today` | Get today's ride |
| GetRideFunction | `GET /v1/tours/{tourId}/rides/{rideId}` | Get ride details |
| ListRidesFunction | `GET /v1/tours/{tourId}/rides` | List all rides |
| CreateRideFunction | `POST /v1/tours/{tourId}/rides` | Create a ride |
| UpdateRideFunction | `PUT /v1/tours/{tourId}/rides/{rideId}` | Update ride details |
| OpenRideFunction | `POST /v1/tours/{tourId}/rides/open` | Open today's ride |
| StartRideFunction | `POST /v1/tours/{tourId}/rides/start` | Start today's ride |
| CloseRideFunction | `POST /v1/tours/{tourId}/rides/{rideId}/close` | Close a ride |
| CreateCheckInFunction | `POST /v1/tours/{tourId}/checkins` | Record check-in |
| GetRideCheckInsFunction | `GET /v1/tours/{tourId}/rides/{rideId}/checkins` | Get ride check-ins |
| GetDashboardDataFunction | `GET /v1/tours/{tourId}/rides/{rideId}/dashboard` | Live dashboard data |
| GetCurrentUserFunction | `GET /v1/users/me` | Current user info |
| ListTourUsersFunction | `GET /v1/tours/{tourId}/users` | List tour staff |

### Database Tables

**Shared tables (created during deployment):**

| Table | Full Table Name | Stores | Persists Across Tours? |
|---|---|---|---|
| RiderProfile | `dev-RiderProfile` | Rider personal info (name, email, emergency contacts) | Yes |
| RiderTours | `dev-RiderTours` | Rider participation lifecycle keyed by profileId + tourId | Yes |
| RiderCognitoUser | `dev-RiderCognitoUser` | Mapping from Cognito username to profileId | Yes |
| TourMaster | `dev-TourMaster` | Tour details (name, dates, status) | Yes |
| AppConfig | `dev-AppConfig` | Shared app configuration values | Yes |
| NotificationRule | `dev-NotificationRule` | Notification rule definitions | Yes |
| RiderNotification | `dev-RiderNotification` | Rider inbox notifications + read-state | Yes |
| MgmtNotification | `dev-MgmtNotification` | Management inbox notifications + read-state | Yes |
| RiderPushDevice | `dev-RiderPushDevice` | Rider device push tokens | Yes |
| MgmtPushDevice | `dev-MgmtPushDevice` | Management device push tokens (+ group fan-out index items) | Yes |

**Tour-specific tables (created per tour via API):**

| Table Pattern | Stores | Example |
|---|---|---|
| TourRider-{tourId} | Rider enrollment | `dev-TourRider-TOT-2026` |
| Ride-{tourId} | Ride schedule and routes | `dev-Ride-TOT-2026` |
| CheckIn-{tourId} | Check-in records | `dev-CheckIn-TOT-2026` |
| User-{tourId} | Staff accounts | `dev-User-TOT-2026` |
| Notification-{tourId} | Tour-scope notification inbox | `dev-Notification-TOT-2026` |
| NotificationArchive-{tourId} | Archived/read tour notifications | `dev-NotificationArchive-TOT-2026` |
| Artifacts-{tourId} | Artifact metadata | `dev-Artifacts-TOT-2026` |
| Event-{tourId} | Event definitions | `dev-Event-TOT-2026` |
| EventOccurrence-{tourId} | Event occurrences | `dev-EventOccurrence-TOT-2026` |
| EventActivityLogs-{tourId} | Event activity logs | `dev-EventActivityLogs-TOT-2026` |
| Hotel-{tourId} | Hotel inventory and metadata | `dev-Hotel-TOT-2026` |
| RoomAllocation-{tourId} | Rider room allocations | `dev-RoomAllocation-TOT-2026` |

---

## Advanced: Using an existing management Cognito pool

The management API can use an existing management Cognito User Pool and App Client instead of creating those two resources. The Rider API pool remains managed by this backend. Configure the management pool and app client in `parameter_overrides` in `samconfig.toml`:

```toml
parameter_overrides = "Environment=dev CognitoUserPoolArn=arn:aws:cognito-idp:us-east-1:123456789012:userpool/us-east-1_AbCdEfGhI CognitoAppClientId=1a2b3c4d5e6f7g8h9i0j"
```

When `CognitoUserPoolArn` is provided, SAM does not create the management pool or its app client. The rider pool and client are still created by this stack. The existing pool must carry the tags `Project=tour-data-api` and `Environment=<env>`: the Lambda permissions boundary only allows user administration on pools tagged with their own environment.

---

## FAQ

**Q: How long does a deployment take?**
A: About 5-10 minutes total (tests + build + deploy). The first deployment takes slightly longer because everything is created from scratch.

**Q: Will deployment affect my existing data?**
A: No. Deployments only update application code and infrastructure configuration. Tour data, rider profiles, and check-in records are preserved.

**Q: Can I roll back if something goes wrong?**
A: Yes. AWS CloudFormation tracks every deployment. If a deployment fails partway through, it automatically rolls back to the previous working state.

**Q: How much does it cost to run?**
A: Costs depend on API usage, data retention, and AWS region. See the [Infrastructure Guide](infrastructure.md) for cost drivers and monitoring guidance.

**Q: Can I deploy to multiple environments simultaneously?**
A: Yes. Each environment is independent. You can deploy to `dev` and `prod` at the same time without them affecting each other.

**Q: Do I need to deploy every time I create a new tour?**
A: No. Tour creation happens through the API (`POST /v1/tours`) or the CLI provisioning script (`make provision-tour`) — once the system is deployed, you create tours without redeploying. Deployment is only needed when the application code changes.

---

## Troubleshooting

### Deployment Failed at "Run Tests"

An automated test encountered an error.

1. Click on the failed job in GitHub Actions
2. Read the error message — it identifies what failed
3. If code was recently changed, review those changes
4. Run tests locally to reproduce: `make test`

### Deployment Failed at "Build"

The configuration (template.yaml) has an error.

1. Check the error details in the failed job
2. Run locally: `sam validate --lint`
3. Common cause: syntax errors in configuration files

### Deployment Failed at "Deploy"

AWS couldn't create or update a resource.

1. Check the error message in the deploy output
2. Common causes:
   - **Missing permissions (`AccessDenied`)**: the deploy role is deliberately limited. See [Troubleshooting in the AWS Deploy Access Setup guide](aws-deploy-access-setup.md#troubleshooting); a new table, resource type or Lambda permission usually needs a deploy-access stack update first
   - **Cannot assume the role**: the role ARN secret is wrong or missing (`AWS_DEPLOY_ROLE_ARN_DEV`, `_TEST` or `_PROD`), or the role's deploy-access stack was not updated for the branch mapping (`GitHubBranch`)
   - **Resource limit**: Hit an AWS service limit — contact AWS support
   - **Region mismatch**: Region in `samconfig.toml` doesn't match AWS configuration
   - **Rollback failed, or left resources behind**: deploy roles cannot delete tables, buckets, the dead-letter queue or event source mappings, and tables and buckets are retained. An administrator must continue the rollback, or delete the left-over resources before the next deployment (see the setup guide's known limits and troubleshooting)

### "Unauthorized" Error When Calling the API

The API is working but requires authentication. Get an ID token from the appropriate Cognito pool and include it in your request. See [Cognito pools, test users, and groups](#cognito-pools-test-users-and-groups).

### Notifications Saved but Push Not Delivered

1. Confirm Expo access tokens exist in SSM (`/${stack}/push/expo-token/rider` and `/mgmt`, or your custom paths).
2. Confirm stack parameters `ExpoTokenParamRider` and `ExpoTokenParamMgmt` match actual SSM parameter names (if customized).
3. Check `PushSenderFunction` logs and `PushSenderDlq` for failed stream batches.
4. Verify Expo project credentials are complete for both iOS (APNs) and Android (FCM) builds.
5. For tour notifications only: confirm the tour's `Notification-{tourId}` stream is connected to `PushSenderFunction` (see [step 6](#6-connect-existing-tours-to-push-sender)).

### "Stack already exists" Error

This is normal — subsequent deployments update the existing stack. To start completely fresh:

```bash
# Recommended: use make delete (cleans up tour tables + deletes stack)
make delete

# Or manually: first clean tour-specific tables, then delete the stack
python scripts/cleanup_tour_tables.py --stack-name dev --confirm
sam delete --stack-name dev
```

> **Note:** `sam delete` only removes CloudFormation-managed resources. Tour-specific DynamoDB
> tables (TourRider, Ride, CheckIn, User) are created at runtime and must be cleaned up
> separately. The `make delete` target handles both steps automatically.
>
> To preview which tour tables exist without deleting them:
> ```bash
> python scripts/cleanup_tour_tables.py --stack-name dev
> ```

---

GitHub Actions authenticates with OIDC only; static AWS access keys are not used. Do not attach broad administrator policies to the deploy roles just to make a deployment succeed — extend the specific permission in `cloudformation/deploy-access.yaml` instead ([how](aws-deploy-access-setup.md#keeping-the-policies-in-sync)).

---

## Related Documentation

- [AWS Deploy Access Setup](aws-deploy-access-setup.md) — One-time manual setup of deploy roles, OIDC, secrets and verification
- [Development Guide](development.md) — Local development, testing, deploying dev environment
- [Infrastructure Guide](infrastructure.md) — Resource ownership, tagging, monitoring, and cost management

---

[← Documentation index](../README.md)


## Deployment note: rider profile config seed
Run the AppConfig seed step (`scripts/seed_app_config.py`) so `RIDER_PROFILE_SECTION`, `RIDER_PROFILE_ATTRIBUTE`, and `LOV` defaults are present before using rider profile APIs.

### Seed script options (`scripts/seed_app_config.py`)
By default every seed item is insert-only: existing rows are never overwritten.

| Option | Behavior |
|---|---|
| `--config-type TYPE` | Seed only items of this `configType` (case-sensitive). Unknown type is an error. |
| `--config-id ID[,ID...]` | Seed only these `configId` values (comma-separated, no spaces). Requires `--config-type`; any ID with no match is an error and nothing runs. |
| `--force-profile-config` | Overwrite existing rows. Allowed only for `RIDER_PROFILE_SECTION`, `RIDER_PROFILE_ATTRIBUTE` and `LOV`; combining it with any other `--config-type` is an error. |
| `--dry-run` | Read-only check (`GetItem`); prints `Would insert`, `Would keep existing` or `Would overwrite` per item and writes nothing. |

Example: `python scripts/seed_app_config.py --table-name dev-AppConfig --config-type LOV --config-id COUNTRY,STATE --force-profile-config --dry-run`

## Deployment note: tour registration

The [tour registration](../design/tour-registration.md) release needs these steps after deploying:

1. Run both seeds (automatic with `make deploy*` and CI). The `AppConfig` seed adds `ID_SEQUENCE/DEFAULT` (`P1…P999`, `R1…R999`). The `NotificationRule` seed adds the applicant rules and upgrades `REGISTRATION_STATUS_CHANGED` to version 2.
2. Re-provision each provisioned tour once with `PUT /v1/tours/{tourId}/provision` to create its `TourApplicant-{tourId}` table.
3. Review event self-service settings. Self-service now follows the gate model: an occurrence or override `true` no longer re-enables an activity set to `false`.
4. `POST /v1/tours/{tourId}/riders` (`RegisterTourRiderFunction`) is removed; riders apply through an `APPLICANT` event instead.
5. Optionally run `scripts/smoke/tour_registration_smoke.py` against the dev stack (see `scripts/smoke/README.md`).
