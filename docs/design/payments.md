# Payments design
_Last updated: 2026-12-13_

[← Architecture](architecture.md)

Backend design of the Payment feature. Requirements: [Payments requirements](../requirements/payments.md). HTTP contracts: [API reference](api-reference.md#payments).

> **Status:** the contract, data model, state machines and switch rules on this page are agreed for implementation. Built so far: the nested stack with its rider and management APIs, the shared tables and data bucket, the `Payment` tour table, and the [setup APIs](#setup-apis-and-configuration-storage). Nothing takes a payment yet. Sections listed in [Still to be written](#still-to-be-written) are added by the phases that build them.

## Modules and deployment

Payment code is in its own Lambda layer (`src/layers/payments/`) and nested stack (`PaymentsStack`, see [Architecture](architecture.md#payments-stack)).

| Module | Holds | Depends on |
|---|---|---|
| `foundation` | Business logic, switch, orders and state machines, Event Engine bridge, reconciliation | `integration`, common layer |
| `integration` | `GatewayPort` interface, provider registry, normalised models, secrets, callback verification | `gateway` adapters through the registry |
| `gateway/<provider>` | One adapter per provider; `gateway/mock` first | `integration` models |

The common layer never imports payment code. `foundation` never depends on a provider.

```mermaid
flowchart LR
    RA[Rider app] -->|rider JWT| RAPI[PaymentsRiderApi]
    MA[Management app] -->|management JWT| MAPI[PaymentsMgmtApi]
    GW[Gateway provider] -->|signed webhook| CB[PaymentCallbackApi]
    RAPI & MAPI & CB --> F[foundation]
    JOBS[Scheduler: poller, settlement fetch] --> F
    F --> I[integration] --> G[gateway adapter] --> GW
    F --> C[common layer: Event Engine, notifications]
    F --> D[(Payment-tourId, PaymentLookup,<br/>PaymentReconciliation)]
    F --> S3[(Payments data bucket)]
```

## Switch and modes

```mermaid
flowchart TD
    P[Stack parameter PaymentAllowedModes<br/>dev, test: MOCK, SANDBOX · prod: LIVE] --> V{mode allowed?}
    C[AppConfig PAYMENT/SETTINGS<br/>enabled, mode] --> V
    V --> E{enabled AND mode allowed<br/>AND tour.paymentsEnabled}
    T[TourMaster.paymentsEnabled] --> E
    E -->|yes| NEW[New online payments and requests]
    E -->|no| BLOCK[409 PAYMENTS_DISABLED<br/>apps hide Pay]
    ALWAYS[Callbacks, status checks, refunds,<br/>reconciliation, offline payments] -.->|never blocked| F[(Foundation)]
```

- **Deploy time:** CloudFormation rules allow only `LIVE` in prod and reject `LIVE` elsewhere. The mock provider also refuses to load in prod.
- **Run time:** an ADMINISTRATOR sets `enabled` and `mode`, and enables each tour (default off). Settings are cached for 60 seconds. Changes are audited.
- **Open attempts:** an attempt keeps the provider and mode it was created with, so switching mode never orphans it.
- **Providers:** `SANDBOX` and `LIVE` use the provider named in `PAYMENT/MERCHANT`. Without an adapter or credentials they return `503 PAYMENT_PROVIDER_NOT_CONFIGURED`.

## Data model

Amounts are integers in paise. Times are ISO 8601 UTC. Payment records are kept for 8 years.

| Store | Keys and indexes | Content |
|---|---|---|
| `Payment-{tourId}` (tour table) | PK `orderId`, SK `sk`: `ORDER`, `ATTEMPT#<attemptId>`, `REFUND#<refundId>`, `REVERSAL#<id>`, `EVT#<ts>#<seq>`. Guard items: PK `GUARD#<occurrenceId>#<activityId>#<participantId>`, SK `GUARD`. Sparse GSIs on `ORDER` items only: `ParticipantIndex` (`participantId`, `createdAt`), `StatusIndex` (`status`, `updatedAt`), `ActivityIndex` (`activityKey`, `participantId`) | Orders, attempts, refunds, reversals, timeline. The guard allows one order per participant, activity and occurrence |
| `PaymentLookup` (shared) | PK `refKey`; sparse GSI `PendingIndex` (`pendingShard`, `nextCheckAt`); TTL `expiresAt` | `PORDER#`, `PTXN#`, `PREFUND#`, `UTR#`, `SETTLEREF#` references to `tourId`, `orderId` (8 years); `WATCH#` poller items; `CBEVT#` callback replay guard (30 days); `IDEM#` idempotency (24 hours); `RATE#` rate limit; `JOB#` locks; `MOCK#` mock state (30 days) |
| `PaymentReconciliation` (shared) | PK `pk`, SK `sk`; GSI `TypeStatusIndex` (`gsi1pk` = `<TYPE>#<status>`, `gsi1sk`); TTL `expiresAt` | Settlements and lines, bank uploads and lines, file and line hashes, exceptions (with `tourId`/`orderId` when tour-related, so one list survives tour archive) |
| `AppConfig` | `PAYMENT/SETTINGS`, `PAYMENT/MERCHANT`, `BANK_CSV_FORMAT/<formatId>` | See below |
| `TourMaster` | `paymentsEnabled` (default `false`) | Per-tour enable |
| `Event-{tourId}` | Activity `payment` block; definition `paymentLockedAt` | Payment configuration; locked by the first order |
| `EventActivityLogs-{tourId}` | `method` `PAYMENT` or `MANUAL`, `paymentOrderId`, `lateCompletion` | Records written by a payment |
| SSM SecureString `/<stack>/payments/<provider>/<name>` | `api-key-id`, `api-key-secret`, `callback-secret`, `callback-secret-previous` | Credentials (mock: `callback-secret` only) |
| Payments data bucket `<stack>-payments-data-<account>` | `bank-uploads/<uploadId>.csv`, `settlement-reports/<provider>/<date>.json` | Private, encrypted, 8-year lifecycle |

```mermaid
erDiagram
    ORDER ||--o{ ATTEMPT : "paid by"
    ORDER ||--o{ REFUND : has
    ORDER ||--o{ REVERSAL : has
    ORDER ||--|{ TIMELINE : records
    ATTEMPT ||--o{ REFUND : "refunded from"
    ATTEMPT }o--o| SETTLEMENT : "settled in"
    SETTLEMENT }o--o| BANK_LINE : "matched to"
```

Identifiers (`ord_`, `att_`, `rfd_`, `exc_`, `upl_`, `stl_`) are time-ordered and ULID-like, generated with the standard library.

The `Payment-{tourId}` records are defined in `foundation/models.py`. The indexes must hold orders only, so attempts, refunds and reversals store their status as `attemptStatus`, `refundStatus` and `reversalStatus`.

### Configuration

`PAYMENT/SETTINGS` (seeded insert-only):

| Field | Default |
|---|---|
| `enabled` | `false` |
| `mode` | `MOCK` (dev, test), `LIVE` (prod) |
| `maxAmountPaise` | `50000000` |
| `sessionTtlMinutes` | `15` |
| `pollIntervalMinutes` | `5` |
| `pollBackoffMinutes` | `[1, 2, 5, 10, 30, 60, 120, 240, 480, 720]`, then every 720 |
| `pollLimitHours` | `48` |
| `settlementFetchHourIst` | `10` |
| `settlementMissingAfterDays` | `3` |
| `riderRateLimit` | `{ "count": 10, "windowMinutes": 5 }` |
| `mock` | `{ "feeBps": 200, "taxBps": 1800, "refundDelaySeconds": 60 }` |

`PAYMENT/MERCHANT` (not seeded): `merchantId`, `displayName`, `payeeVpa`, `settlementAccountMasked`, `provider`, `contactName`, `contactEmail`, `contactPhone`, `updatedAt`, `updatedBy`.

`BANK_CSV_FORMAT/DEFAULT` (seeded, never overwritten once edited): column headers `date`, `transaction type`, `description`, `debit amount`, `credit amount`; header row 0; delimiter `,`; dates `DD/MM/YYYY` or `YYYY-MM-DD`; decimal separator `.`; reference patterns for UTR and settlement ID; maximum 5 MB.

## Setup APIs and configuration storage

| Handler (`src/functions/payments/`) | Route | API | Access |
|---|---|---|---|
| `get_payment_config` | `GET /v1/payments/config` | Rider, Mgmt | Signed in |
| `get_payment_settings`, `put_payment_settings` | `GET`/`PUT /v1/payments/settings` | Mgmt | `PAYMENT_MANAGE` |
| `get_payment_merchant`, `put_payment_merchant` | `GET`/`PUT /v1/payments/merchant` | Mgmt | `PAYMENT_MANAGE` |
| `set_tour_payments_enabled` | `PUT /v1/tours/{tourId}/payments/enabled` | Mgmt | `PAYMENT_MANAGE` |

- **Storage:** `AppConfig` items `PAYMENT/SETTINGS` and `PAYMENT/MERCHANT` hold the values in `config`, with `version`, `updatedAt`, `updatedBy` and the last 20 previous values in `history[]`. A save is conditional on the version it was built from.
- **Audit:** every change writes a `payment_audit` log line with the actor and the names of the changed fields, never their values.
- **Privacy:** `GET /v1/config` never returns the `PAYMENT` or `BANK_CSV_FORMAT` types. Function roles read and write only the `PAYMENT` partition of `AppConfig`.
- **Credential status:** `integration/secrets.py` lists parameter names with `ssm:DescribeParameters` and never reads a value. The provider is `mock` in `MOCK` mode, otherwise the merchant's `provider`; `mock` needs `callback-secret`, a real provider `api-key-id`, `api-key-secret` and `callback-secret`.
- **Mock secret:** `scripts/seed_payment_secrets.py` creates it once in dev and test and never prints or overwrites it.

## State machines

Every status change is a conditional update on the expected current status. For an API call a conflict is `409 PAYMENT_STATE_CHANGED`; for a callback or status check it means the change is already applied.

### Order

```mermaid
stateDiagram-v2
    direction LR
    [*] --> OPEN: order created
    OPEN --> IN_PROGRESS: attempt started
    IN_PROGRESS --> OPEN: attempt failed or expired
    IN_PROGRESS --> PAID: attempt SUCCESS
    IN_PROGRESS --> EXPIRED: request expired
    OPEN --> PAID: offline payment
    OPEN --> EXPIRED: window closed or request expiry
    OPEN --> CANCELLED: request cancelled
    PAID --> REVERSED: reversal or lost chargeback
```

`displayStatus` is derived, never stored: a `PAID` order shows `PARTLY_REFUNDED` or `REFUNDED` from `refundedPaise`.

### Attempt

Only one attempt per order can be in progress.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> INITIATED
    INITIATED --> PENDING: session created
    INITIATED --> FAILED: provider call failed
    PENDING --> SUCCESS
    PENDING --> FAILED
    PENDING --> EXPIRED: session timeout
    PENDING --> UNKNOWN: poll limit reached
    UNKNOWN --> SUCCESS
    UNKNOWN --> FAILED
    FAILED --> SUCCESS: late success
    EXPIRED --> SUCCESS: late success
    SUCCESS --> REVERSED: bank reversal
    [*] --> SUCCESS: offline payment
```

**Late and extra successes are always recorded,** because the money has been taken. This includes a success for an attempt already marked `FAILED` or `EXPIRED`. When the order is already `PAID`, `EXPIRED` or `CANCELLED`, its status does not change: the amount is added to `paidPaise`, the order is flagged `DUPLICATE` or `OVERPAID`, and an exception is raised. Nothing is refunded automatically.

### Refund and reversal

```mermaid
stateDiagram-v2
    direction LR
    [*] --> REQUESTED: gateway refund
    REQUESTED --> PENDING
    PENDING --> SUCCESS
    PENDING --> FAILED
    FAILED --> PENDING: retry
    [*] --> SUCCESS: outside the gateway
```

A refund belongs to one successful attempt; `refundedPaise` changes only on `SUCCESS`. A refund never changes the activity record or the applicant status. A reversal or dispute is `OPEN`, `WON`, `LOST` or `REVERSED`; a lost or reversed one moves a paid order to `REVERSED`.

## Activity payment flow

```mermaid
sequenceDiagram
    autonumber
    participant App as Rider app
    participant API as PaymentsRiderApi
    participant F as foundation
    participant C as common (event_engine)
    participant I as integration and gateway
    participant CB as PaymentCallbackApi
    App->>API: create order (Idempotency-Key)
    API->>F: switch, rate limit, idempotency
    F->>C: eligibility check, no writes
    F->>F: guard, order, timeline, lock the activity payment
    F->>I: create session
    I-->>F: session
    F-->>App: order and session
    I-)CB: signed callback
    CB->>F: verified, normalised event
    F->>C: build completion record and status change
    F->>F: one transaction: attempt, order, record, applicant status, timeline
    F-)App: notification after commit
```

If the callback does not arrive, the status poller queries the provider and applies the result through the same functions.

## Still to be written

| Section | Phase |
|---|---|
| Event Engine changes and the completion bridge | B5, B7 |
| Integration interface and mock gateway | B3, B4 |
| Callback processing sequence | B7 |
| Offline payment and refund sequences | B8, B9 |
| Exceptions | B9 |
| Status poller and settlement reconciliation (with flowchart) | B10 |
| Bank statement reconciliation (with flowchart) | B11 |
| Security and operations | B14 |

## Open points for the contract review

The app plans (rider and management) should be checked against these before phase B6. Each row is what the contract assumes until it is changed.

| # | Point | Assumed |
|---|---|---|
| 1 | The HLD state diagrams have no path for a success after an attempt is `FAILED` or `EXPIRED`, but the requirements say the money must be accepted | `FAILED`/`EXPIRED` → `SUCCESS` is allowed |
| 2 | A duplicate payment must be refundable | `paidPaise` is the total of all successful attempts; the refund request takes an optional `attemptId` |
| 3 | The requirements ask for all self-record checks, including the activity window, before an order is created. Staff often record offline payments late | Offline payments skip only the window check and the record is flagged late |
| 4 | Offline payment while an online attempt is pending | Rejected with `409 PAYMENT_IN_PROGRESS` |
| 5 | Creating requests while payments are off | Rejected with `409 PAYMENTS_DISABLED`; offline payment of existing orders stays allowed |
| 6 | Unmatched bank lines in the exceptions list, which `SUPER_USER` can read | Returned only to callers with `PAYMENT_RECONCILE` |
| 7 | Details the plan did not fix: field length limits, summary and report definitions, timeline types, the extra not-found and conflict codes | As written in the [API reference](api-reference.md#payments) |
