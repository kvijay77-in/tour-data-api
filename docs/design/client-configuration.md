# Client app configuration handover
_Last updated: 2026-12-15_

## Purpose

The management app (`tour-mgmt-app`) and the rider app (`tour-rider-app`) need connection values that only exist after this backend is deployed: the API base URL, the Cognito user pool ID, the Cognito app client ID and the region. The backend publishes these values to AWS Systems Manager (SSM) Parameter Store in the same account as the stack. The app repositories read them from their own GitHub Actions pipelines and configure their EAS build environments. No values are copied by hand.

The values are public client configuration. They are bundled into the app binaries as `EXPO_PUBLIC_*` variables and must never include secrets.

## Flow

```mermaid
flowchart LR
    subgraph NONPROD[Non-prod AWS account]
      TS[test stack] --> TP["SSM /tour-data-api/test/(mgmt, rider)/*"]
      DN[dev PaymentsStack] -->|payments-api-endpoint| DP
    end
    subgraph PROD[Prod AWS account]
      PS[prod stack] --> PP["SSM /tour-data-api/prod/(mgmt, rider)/*"]
      PN[prod PaymentsStack] -->|payments-api-endpoint| PP
    end
    TP -->|read-only role, develop + main| APP[App repo GitHub Actions]
    PP -->|read-only role, main only| APP
    APP -->|EXPO_TOKEN| EAS[EAS environments]
```

- `template.yaml` creates the parameters (`ClientConfig*Param` resources), so they are created, updated and deleted with the stack and always match it. The payments parameters are created the same way by the nested stack, `stacks/payments/template.yaml`.
- The app repository owns the mapping from parameters to its `EXPO_PUBLIC_*` variables and EAS environments, including the Production app's reviewer routing to test. The backend does not know Expo variable names.

## Parameter contract

Path: `/tour-data-api/<env>/<app>/<name>`, where `<env>` is the stack name (`dev`, `test`, `prod`) and `<app>` is `mgmt` or `rider`. Standard tier, type `String`.

| Name | `mgmt` value | `rider` value |
|---|---|---|
| `region` | Stack region | Stack region |
| `api-endpoint` | Management HTTP API base URL (`ApiEndpoint` output) | Rider HTTP API base URL (`RiderApiEndpoint` output) |
| `cognito-user-pool-id` | Management pool ID (auto-created, or taken from `CognitoUserPoolArn`) | Rider pool ID |
| `cognito-app-client-id` | Management app client ID (auto-created, or `CognitoAppClientId`) | Rider app client ID |
| `payments-api-endpoint` | Payments management API base URL | Payments rider API base URL |

`payments-api-endpoint` is the base URL for the [payment endpoints](api-reference.md#payments); the Cognito values are the same as for the other APIs. It is published by the payments nested stack and is absent from environments not yet deployed with it, so apps must treat a missing value as payments off.

Contract rules:

- Paths and names are stable. Renaming or removing a parameter is a breaking change for the app repositories and must be agreed with them first.
- Adding a parameter is non-breaking. Add it under the relevant `<app>` folder.
- Values are public. Secrets (for example Expo push tokens under `/<env>/push/`) are never published under `/tour-data-api/`.
- The `dev` stack also publishes its parameters. App pipelines do not build for dev (developers use `expo-dev-client` or their own builds), so its read roles are optional.

## Access model

| Role | Account | Reads | Trusted GitHub refs |
|---|---|---|---|
| `tour-data-api-mgmt-config-read-test` | Non-prod | `/tour-data-api/test/mgmt/*` | `tour-mgmt-app` `develop`, `main` |
| `tour-data-api-mgmt-config-read-prod` | Prod | `/tour-data-api/prod/mgmt/*` | `tour-mgmt-app` `main` |
| `tour-data-api-rider-config-read-test` | Non-prod | `/tour-data-api/test/rider/*` | `tour-rider-app` `develop`, `main` |
| `tour-data-api-rider-config-read-prod` | Prod | `/tour-data-api/prod/rider/*` | `tour-rider-app` `main` |
| `tour-data-api-<app>-config-read-dev` (optional) | Non-prod | `/tour-data-api/dev/<app>/*` | app repository `develop`, `main` |

- The roles come from `cloudformation/consumer-read-access.yaml`, deployed manually by an administrator ([AWS Deploy Access Setup, Step 8](../guides/aws-deploy-access-setup.md#step-8-client-app-config-read-access)).
- The test roles also trust `main` because each app's Production package routes the store reviewer account to the test backend, so the Production build needs test values.
- The roles allow only `ssm:GetParameter`, `ssm:GetParameters` and `ssm:GetParametersByPath` on their folder. The deploy roles in `deploy-access.yaml` can write only under `/tour-data-api/<env>/`.
- Trust uses exact `sub` matches, so app workflow jobs that assume these roles must not set a GitHub `environment:`.

## Operational notes

- The values change only when the underlying resource is replaced (stack recreation, or a Cognito/API change that requires replacement). `EXPO_PUBLIC_*` values are fixed at build time, so installed apps keep the old values until a new build is released.
- A test change affects both store packages: the package built from `develop`, and the Production package's reviewer routing.
- Standard SSM parameters have no storage charge. Reads by the app pipelines use the standard throughput at no additional charge.

## Related

- [Architecture](architecture.md)
- [AWS Deploy Access Setup](../guides/aws-deploy-access-setup.md)
- [Deployment](../guides/deployment.md)
