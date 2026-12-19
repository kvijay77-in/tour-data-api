# Architecture
_Last updated: 2026-12-14_

## Purpose and ownership

`tour-data-api` is the serverless backend for the Cycling Tour Management Platform. It is the source of truth for API contracts, authorization, data storage, and AWS infrastructure for the entire platform. This includes both the management and rider Amazon Cognito user pools and the AWS resources used by the management and rider apps.

Deployments are isolated by AWS account and environment. The backend exposes authenticated API Gateway **HTTP APIs**; Lambda functions implement the business logic, DynamoDB stores structured data, and S3 stores private files.

## Request and event flow

```mermaid
flowchart LR
    MA[Management app] -->|JWT| MGMT[Management Cognito user pool]
    RA[Rider app] -->|JWT| RIDER[Rider Cognito user pool]
    MA --> API[API Gateway HTTP APIs]
    RA --> API
    MGMT --> API
    RIDER --> API
    API --> L[Python Lambda functions]
    L --> D[(DynamoDB)]
    L --> S3[(Private S3 buckets)]
    S3 --> EB[EventBridge]
    EB --> P[Asynchronous processors]
    D -->|DynamoDB Streams| N[Notification push sender]
    N --> EX[Expo Push Service]
    subgraph PS[PaymentsStack, nested]
        PL[PaymentsLayer]
    end
    PL -.->|layer| L
```

The API Gateway JWT authorizers validate tokens from the corresponding Cognito pool. Lambda handlers enforce application permissions from `src/layers/common/rbac.py`; the authoritative group-to-permission mapping is in [RBAC](rbac.md). Lambda execution roles grant access to only the AWS resources required by each handler.

Management web hosting is owned by `tour-mgmt-app`; the backend only provides CORS through the `ManagementWebAllowedOrigins` parameter.

The stack publishes the apps' public connection values (API URL, Cognito pool and app client IDs, region) to SSM Parameter Store, and the app build pipelines read them through read-only roles. See [Client app configuration](client-configuration.md).

S3 presigned URLs are used for private file uploads and downloads. S3 object-created events can trigger asynchronous processing, such as hotel allocation CSV validation. Notification inbox writes can invoke the push sender through DynamoDB Streams.

## Data organization

The backend uses shared tables for platform-wide records and provisions a separate group of operational tables for each tour. See [Data model](data-model.md) for the table inventory and [API reference](api-reference.md) for the HTTP contracts.

## Payments stack

The main stack is close to CloudFormation's limit of 500 resources, so payments is a **nested stack**: the `PaymentsStack` resource in `template.yaml` deploys [`stacks/payments/template.yaml`](../../stacks/payments/template.yaml), which has its own resource budget. Later features of this size follow the same pattern.

```mermaid
flowchart LR
    subgraph MAIN[Main stack]
        CL[CommonLayer]
        SHARED[(Shared tables, Cognito pools)]
        ARCH[ArchiveTourFunction]
    end
    subgraph PAY[PaymentsStack]
        PL[PaymentsLayer: foundation, integration, gateway]
        APIS[PaymentsRiderApi, PaymentsMgmtApi] --> FN[Payment functions]
        CB[PaymentCallbackApi<br/>signature, no JWT] --> FN
        SCH[EventBridge Scheduler<br/>poller, settlement fetch] --> FN
        FN --> PT[(PaymentLookup,<br/>PaymentReconciliation)]
        PB[(Payments data bucket)]
        PB -->|bank CSV: EventBridge| FN
    end
    FN --> SHARED
    MAIN -->|parameters: stack name, CommonLayer,<br/>table names, pool IDs, allowed modes| PAY
    PL -->|output PaymentsLayerArn| ARCH
```

- **One-way dependency:** the main stack passes values into the nested stack and reads only its outputs. Payment code imports the common layer; the common layer never imports payment code.
- **Archive guard:** `ArchiveTourFunction` is the one main-stack function that attaches `PaymentsLayer`, to refuse archiving a tour with unfinished payments ([Tour archive](payments.md#tour-archive)).
- **Naming:** payment functions get `STACK_NAME` = the main stack name, so tour table names and IAM patterns are the same in both stacks.
- **Modes:** the `PaymentAllowedModes` parameter fixes the gateway modes per environment. CloudFormation rules allow only `LIVE` in prod and reject `LIVE` elsewhere.
- **Design:** see [Payments design](payments.md).
- **APIs and data:** the nested stack has its own rider and management HTTP APIs (`PaymentsRiderApi`, `PaymentsMgmtApi`), each validating the JWT of the matching Cognito pool, the `PaymentLookup` and `PaymentReconciliation` tables, a private data bucket and the two `payments-api-endpoint` client parameters. `PaymentCallbackApi` is public and authenticated by the gateway's signature; it is throttled and its function has a reserved concurrency of 10 (parameter `PaymentCallbackReservedConcurrency`, set to 0 in dev until the account's Lambda quota allows it). EventBridge Scheduler invokes the status poller every minute and the settlement fetch every hour, with one role that may only invoke those two functions; see [Status poller and settlements](payments.md#status-poller-and-settlements). A bank statement uploaded to the data bucket is processed through an EventBridge `Object Created` rule, with a failure destination; see [Bank statement reconciliation](payments.md#bank-statement-reconciliation).

## Implementation

- `template.yaml` is the primary AWS SAM/CloudFormation definition; `stacks/` holds its nested stacks.
- `src/functions/` contains Lambda handlers organized by domain.
- `src/layers/common/` contains shared Python modules, including `checkin_service`, `event_engine`, `event_registration`, `event_self_service`, `handler_utils`, `notification_service`, `ownership`, `profile_schema`, `rbac`, `rider_identity`, `self_checkin_rules`, `self_service_policy`, and `tour_provisioning`.
- API Gateway handlers use the `api_handler` decorator from `handler_utils` as their outermost error boundary. Handlers catch only the exceptions they can map to a specific response (for example `ValidationError` to 400); any other exception is logged with its type and traceback and returned as the standard `INTERNAL_ERROR` (500) envelope. A handler that must act on every failure (for example, writing a failure audit record) does so in its own `except Exception` block and then re-raises.
- `samconfig.toml`, `Makefile`, `scripts/`, `.github/workflows/ci-cd.yml`, and `.github/workflows/ci-checks.yml` support environment configuration, local development, provisioning, and deployment.
- AWS service calls use the Python SDK (`boto3`), not the JavaScript AWS SDK.

## Related design

- [API reference](api-reference.md)
- [Data model](data-model.md)
- [RBAC](rbac.md)
- [Events and hotel logistics](events.md)
- [Notifications](notifications.md)
- [Tour artifacts](artifacts.md)
- [Rider profile schema](rider-profile-schema.md)
- [Dashboard API](dashboard-api.md)
- [Client app configuration](client-configuration.md)
- [Payments](payments.md)
