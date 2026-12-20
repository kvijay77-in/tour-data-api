# Project structure
_Last updated: 2026-12-14_

The main source folders and application entry points are:

```text
tour-data-api/
├── .github/
│   ├── copilot-instructions.md
│   └── workflows/
│       ├── ci-cd.yml
│       └── ci-checks.yml
├── cloudformation/
│   ├── consumer-read-access.yaml
│   ├── deploy-access.yaml
│   ├── github-oidc.yaml
│   └── payments-credentials-access.yaml
├── docs/
│   ├── design/
│   ├── guides/
│   ├── misc/
│   └── requirements/
├── events/
├── scripts/
│   ├── simulate/
│   └── smoke/
├── src/
│   ├── functions/
│   │   ├── applicants/
│   │   ├── artifacts/
│   │   ├── checkins/
│   │   ├── config/
│   │   ├── events/
│   │   ├── hotels/
│   │   ├── notifications/
│   │   ├── riders/
│   │   ├── rides/
│   │   ├── tours/
│   │   └── users/
│   └── layers/
│       ├── common/
│       └── payments/       # payments layer
│           ├── foundation/
│           ├── integration/
│           └── gateway/
│               └── mock/
├── stacks/
│   └── payments/           # nested SAM template (PaymentsStack)
├── tests/
│   └── fixtures/
├── Makefile
├── pyproject.toml          # pylint settings (lint rules live here only)
├── README.md
├── requirements-dev.txt
├── samconfig.toml
└── template.yaml
```

## Source organization

- `src/functions/` groups Lambda handlers by API domain. `applicants/` holds the tour-registration applicant handlers; `riders/` also holds the ADMINISTRATOR personal-code handlers. `hotels/` also contains asynchronous hotel-upload processing handlers; `notifications/` contains inbox, rule, device, and push-sender handlers.
- `src/layers/common/` contains shared Python modules, including `applicant_events.py`, `applicant_service.py`, `checkin_service.py`, `event_effects.py`, `event_engine.py`, `event_registration.py`, `event_schedule.py`, `event_self_service.py`, `handler_utils.py`, `id_sequence.py`, `notification_service.py`, `ownership.py`, `personal_code_admin.py`, `profile_schema.py`, `rbac.py`, `rider_identity.py`, `self_checkin_rules.py`, `self_service_policy.py`, and `tour_provisioning.py`.
- `src/layers/payments/` holds the payment modules: `foundation` (business logic), `integration` (provider-independent gateway interface) and `gateway` (one sub-package per provider). They are top-level imports at runtime. Payment code may import `common`; `common` never imports payment code.
- `src/functions/payments/` holds the payment Lambda handlers (one per endpoint or job).
- `stacks/` holds nested stack templates. `stacks/payments/template.yaml` is deployed by the `PaymentsStack` resource in `template.yaml`, never on its own.
- `cloudformation/` holds the manually deployed AWS access stacks (not part of the SAM application): `github-oidc.yaml` (GitHub OIDC provider) and `deploy-access.yaml` (per-environment deploy roles, policies, SAM artifacts bucket, Lambda permissions boundary), `consumer-read-access.yaml` (per-app, per-environment read-only roles for the client app configuration parameters) and `payments-credentials-access.yaml` (per-environment policy to store, not read, the payment gateway credentials). See the [AWS Deploy Access Setup](aws-deploy-access-setup.md) guide.
- `template.yaml` defines the API Gateway HTTP APIs, Lambda functions, shared DynamoDB resources, both Cognito pools, S3 buckets, IAM roles, and event-driven processing infrastructure.
- `src/layers/common/tour_provisioning.py` defines tour-specific DynamoDB table schemas; `scripts/provision_tour.py` and the tour API use that shared table specification.
- `events/` contains sample payloads for local Lambda invocation. `scripts/simulate/` contains data-generation tools and scenario files. `scripts/smoke/` contains manual end-to-end smoke tests against a deployed non-production stack. `scripts/check_nested_stacks.py` runs before each `make` deployment (see the [nested stack check](deployment.md#nested-stack-check)).
- `tests/` contains pytest tests and shared fixtures. See [Testing](../../tests/README.md).
- `docs/` is organized by documentation type. `docs/README.md` is the documentation index; requirements, design, and guides are kept in their respective folders. `docs/misc/` contains historical reference material only.

The tree is based on the current repository layout. Update this page when an approved code or documentation structure change is made.
