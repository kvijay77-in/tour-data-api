# Payments design
_Last updated: 2026-12-24_

[← Architecture](architecture.md)

Backend design of the Payment feature. Requirements: [Payments requirements](../requirements/payments.md). HTTP contracts: [API reference](api-reference.md#payments).

> **Status:** the contract, data model, state machines and switch rules on this page are agreed for implementation. Built so far: the nested stack with its rider and management APIs, the shared tables and data bucket, the `Payment` tour table, the [setup APIs](#setup-apis-and-configuration-storage), the [integration interface](#integration-interface), the [mock gateway](#mock-gateway), the [Event Engine changes](events.md#payment-activities), the rider [orders and attempts](#orders-and-attempts), the [callback API and completion bridge](#callbacks-and-completion), [offline payments and requests](#offline-payments-and-requests), the [management reads](#management-reads), [refunds](#refunds), [reversals and disputes](#reversals-and-disputes), the [exceptions list](#exceptions), the [status poller and settlements](#status-poller-and-settlements), [bank statement reconciliation](#bank-statement-reconciliation), and [security and operations](#security-and-operations).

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
| `Payment-{tourId}` (tour table) | PK `orderId`, SK `sk`: `ORDER`, `ATTEMPT#<attemptId>`, `REFUND#<refundId>`, `REVERSAL#<id>`, `EVT#<ts>#<seq>`. Guard items: PK `GUARD#<occurrenceId>#<activityId>#<participantId>` or `GUARD#REQUEST#<hash>`, SK `GUARD`. Sparse GSIs on `ORDER` items only: `ParticipantIndex` (`participantId`, `createdAt`), `StatusIndex` (`status`, `updatedAt`), `ActivityIndex` (`activityKey`, `participantId`) | Orders, attempts, refunds, reversals, timeline. A guard allows one order per participant, activity and occurrence, and one per participant of a repeated request |
| `PaymentLookup` (shared) | PK `refKey`; sparse GSI `PendingIndex` (`pendingShard`, `nextCheckAt`); TTL `expiresAt` | `PORDER#`, `PTXN#`, `PREFUND#`, `UTR#` references to `tourId`, `orderId` and `SETTLEREF#` to `settlementId` (8 years); `WATCH#ATTEMPT#`, `WATCH#REFUND#` and `WATCH#EXPIRY#` poller items; `SETTLEWAIT#` unsettled successes; `CBEVT#` callback replay guard (30 days); `IDEM#` idempotency (24 hours); `RATE#` rate limit; `JOB#` locks; `MOCK#`, `MOCKREFUND#` mock gateway state (30 days, see [Mock gateway](#mock-gateway)) |
| `PaymentReconciliation` (shared) | PK `pk`, SK `sk`; GSI `TypeStatusIndex` (`gsi1pk` = `<TYPE>#<status>`, `gsi1sk`); TTL `expiresAt` | Settlements and lines, bank uploads and lines, file and line hashes, `EXPECTED#` bank transfers and outside refunds waiting for a statement line, exceptions (with `tourId`/`orderId` when tour-related, so one list survives tour archive). Bank lines have `gsi1pk` `BANK_LINE#<status>` |
| `AppConfig` | `PAYMENT/SETTINGS`, `PAYMENT/MERCHANT`, `BANK_CSV_FORMAT/<formatId>` | See below |
| `TourMaster` | `paymentsEnabled` (default `false`) | Per-tour enable |
| `Event-{tourId}` | Activity `payment` block; definition `paymentLockedAt`, `paymentLockedActivityIds` | Payment configuration; an activity is locked by its first order |
| `EventActivityLogs-{tourId}` | `method` `PAYMENT` or `MANUAL`, `paymentOrderId`, `lateCompletion`; `outcome` `PAYMENT_PENDING` until paid | One record per activity order, written with the order |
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

The `Payment-{tourId}` records are defined in `foundation/models.py`. The indexes must hold orders only, so attempts, refunds and reversals store their status as `attemptStatus`, `refundStatus` and `reversalStatus`. The order also holds `paidAttemptId` (the attempt that made it `PAID`) and `refundSeq` (a counter of its refund requests); neither is returned by an API.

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

The [mock gateway](#mock-gateway) has its own handler, `mock_simulate`.

- **Storage:** `AppConfig` items `PAYMENT/SETTINGS` and `PAYMENT/MERCHANT` hold the values in `config`, with `version`, `updatedAt`, `updatedBy` and the last 20 previous values in `history[]`. A save is conditional on the version it was built from.
- **Audit:** every change writes a `payment_audit` log line with the actor and the names of the changed fields, never their values.
- **Privacy:** `GET /v1/config` never returns the `PAYMENT` or `BANK_CSV_FORMAT` types. Function roles read and write only the `PAYMENT` partition of `AppConfig`.
- **Credential status:** `credential_status()` in `integration/secrets.py` lists parameter names with `ssm:DescribeParameters` and never reads a value. The provider is `mock` in `MOCK` mode, otherwise the merchant's `provider`; `mock` needs `callback-secret`, a real provider `api-key-id`, `api-key-secret` and `callback-secret`.
- **Mock secret:** `scripts/seed_payment_secrets.py` creates it once in dev and test and never prints or overwrites it.

## Integration interface

`foundation` reaches a gateway only through `integration`.

| Module (`integration/`) | Holds |
|---|---|
| `port` | `GatewayPort`: `create_session`, `query_payment`, `refund`, `query_refund`, `fetch_settlements`, `verify_and_parse_callback`, `credential_names`. Orders, attempts, refunds and merchant details are passed as their stored records |
| `models` | Frozen records an adapter returns: session, payment, refund and reversal events, settlement and its lines |
| `registry` | `adapter_for(provider)` for stored attempts and callbacks; `adapter_for_mode(mode, merchant_provider)` for new payments; the allowed modes |
| `secrets` | `get_secret`, `callback_secrets`, `credential_status` |
| `callbacks` | `verify_and_parse` and the HMAC signature check |
| `errors` | `PaymentError` and the provider and signature errors |

**Provider selection**

- Adapters are imported on first use. A provider is registered in `ADAPTER_MODULES`; its module has an `Adapter` class.
- `mock` is available only when `MOCK` is an allowed mode and the environment is not `prod`. An unset environment counts as `prod`.
- `MOCK` mode uses `mock`. `SANDBOX` and `LIVE` use the merchant's `provider`, which the caller passes in; `mock` is not accepted there.
- A callback for an unavailable provider is `404 PAYMENT_PROVIDER_UNKNOWN`. A new payment without a usable adapter is `503 PAYMENT_PROVIDER_NOT_CONFIGURED`.

**Normalised values**

- Payment status `SUCCESS`, `FAILED`, `PENDING`, `EXPIRED`; refund status `SUCCESS`, `FAILED`, `PENDING`. An unknown status is rejected.
- Failure codes `USER_CANCELLED`, `DECLINED`, `INSUFFICIENT_FUNDS`, `TIMEOUT`, `RISK_REJECTED`, `GATEWAY_ERROR`, `UNKNOWN`. Any other code becomes `UNKNOWN`.
- Amounts are integers in paise; settlement amounts may be negative (refunds).

**Secrets and callback verification**

- `get_secret` decrypts an SSM parameter and caches the value, or its absence, for 5 minutes, so a replaced secret is picked up without a redeploy. `callback_secrets` returns `callback-secret` and, during a rotation, `callback-secret-previous`.
- `verify_signature` checks the hex HMAC-SHA256 of `<timestamp>.<raw body>` with a constant-time compare; the timestamp (epoch seconds) may differ by at most 5 minutes. A provider with another scheme does its own check in its adapter.
- An adapter verifies before it reads the body. Header names are lower-cased for it.

```mermaid
flowchart TD
    CB[callbacks.verify_and_parse<br/>provider, headers, raw body] --> R{adapter registered<br/>and allowed?}
    R -- no --> E404[404 PAYMENT_PROVIDER_UNKNOWN]
    R -- yes --> S{signing secret<br/>stored?}
    S -- no --> E503[503 PAYMENT_PROVIDER_NOT_CONFIGURED]
    S -- yes --> V{signature and<br/>timestamp valid?}
    V -- no --> E401[401 PAYMENT_SIGNATURE_INVALID]
    V -- yes --> N[normalised events<br/>for Foundation]
```

## Mock gateway

`gateway/mock` is the provider of `MOCK` mode (dev and test). It refuses to load when the environment is `prod`, in addition to the registry's check.

| Module (`gateway/mock/`) | Holds |
|---|---|
| `adapter` | `GatewayPort`: sessions, status queries, refunds, settlements, callback verification |
| `scenarios` | The outcomes a tester can choose |
| `simulate` | Applies an outcome and posts the signed callback |
| `state` | The mock's own records in `PaymentLookup` |
| `events`, `wire`, `config` | Events built from the records; callback body and signature headers; `mock` and `sessionTtlMinutes` settings |

**Records.** `MOCK#<providerOrderRef>` is a payment, `MOCKREFUND#<providerRefundRef>` a refund. A record that moves money is also in `PendingIndex` with `pendingShard` `MOCKDAY#<date in IST>` and `nextCheckAt` the time it succeeds. These shards belong to the mock; the status poller's work items use their own.

**Session.** `providerOrderRef` is `mock_ord_<attempt ID suffix>`. The payload has `mockSessionId`, `providerOrderRef`, `amountPaise`, `payeeName` and `upiIntentUri`. The URI is informational; nothing opens it.

**Outcomes** of `POST /v1/payments/mock/simulate`:

| Outcome | Payment state | Callbacks, in order |
|---|---|---|
| `SUCCESS` | `SUCCESS` | success |
| `FAILURE` | `FAILED` (`DECLINED`) | failed |
| `CANCEL` | `FAILED` (`USER_CANCELLED`) | failed |
| `TIMEOUT` | `EXPIRED` (`TIMEOUT`) | expired |
| `PENDING` | `PENDING`, then `SUCCESS` after `mock.refundDelaySeconds` | none; the status poller finds it |
| `DROP_CALLBACK` | `SUCCESS` | none |
| `DUPLICATE_SUCCESS` | `SUCCESS` | the same success twice |
| `LATE_SUCCESS` | `SUCCESS` | expired, then success |
| `REVERSAL` | `SUCCESS` | success, then a reversal |
| `REFUND_FAIL` | unchanged; a later gateway refund of the payment fails | none |

An event ID is built from the reference and the status, so a repeated change is recognised as a replay.

**Refunds** are `PENDING` for `mock.refundDelaySeconds`, then `SUCCESS` (or `FAILED` after `REFUND_FAIL`). Every `refund` call is a new provider refund. There is no refund callback.

**Settlements.** `fetch_settlements(date)` returns one settlement, `mock_stl_<yyyymmdd>` with a 12-digit UTR, of the payments and refunds that succeeded the day before (IST), or none. A payment line carries `feeBps` of the amount as fee and `taxBps` of the fee as tax, each rounded half up to a paisa; a refund line is negative and has no fee. The same date gives the same settlement again.

```mermaid
sequenceDiagram
    autonumber
    participant App as Rider or management app
    participant S as mock_simulate
    participant M as gateway.mock
    participant CB as PaymentCallbackApi
    App->>S: simulate { tourId, orderId, attemptId, outcome }
    S->>S: permission, own order (rider), mock attempt
    S->>M: apply outcome to MOCK# record
    opt the outcome has callbacks
        M->>CB: signed callback over HTTPS
    end
    S-->>App: 202
```

The callback URL comes from `PAYMENT_CALLBACK_BASE_URL`, the base URL of `PaymentCallbackApi`.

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
    EXPIRED --> UNKNOWN: still pending at the poll limit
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
    REQUESTED --> FAILED: provider call failed
    FAILED --> REQUESTED: retry
    FAILED --> SUCCESS: late success
    [*] --> SUCCESS: outside the gateway
```

A refund belongs to one successful attempt; `refundedPaise` changes only on `SUCCESS`. A refund never changes the activity record or the applicant status. A reversal or dispute is `OPEN`, `WON`, `LOST` or `REVERSED`; see [Reversals and disputes](#reversals-and-disputes).

## Orders and attempts

Rider endpoints on `PaymentsRiderApi`, all `PAYMENT_SELF` and limited to the caller's own orders. The caller's profile and participant IDs come from the login, never from the request.

| Handler (`src/functions/payments/`) | Route |
|---|---|
| `create_payment_order` | `POST /v1/tours/{tourId}/payments/orders` |
| `create_payment_attempt` | `POST /v1/tours/{tourId}/payments/orders/{orderId}/attempts` |
| `get_my_payment_order` | `GET /v1/tours/{tourId}/payments/orders/{orderId}` |
| `list_my_tour_payments` | `GET /v1/tours/{tourId}/payments/me` |
| `list_my_payments` | `GET /v1/payments/me` |

| Module (`foundation/`) | Holds |
|---|---|
| `orders` | Order rules, creation, reads and listing |
| `records` | Order and attempt reads and status writes |
| `attempts` | Starting an attempt and settling the one in progress |
| `identity`, `idempotency`, `rate_limit` | Caller, `Idempotency-Key`, creation limit |
| `timeline`, `lookup`, `store`, `views`, `ids` | Timeline entries, lookup and poller items, transactions, response shapes, identifiers |

```mermaid
flowchart TD
    REQ[POST order<br/>Idempotency-Key] --> IDEM{key seen?}
    IDEM -- same request --> REPLAY[first result]
    IDEM -- new --> SW{payments available?}
    SW -- no --> E1[409 PAYMENTS_DISABLED]
    SW -- yes --> RL[count against rate limit] --> PAY{activity requires payment?}
    PAY -- no --> E2[409 PAYMENT_NOT_REQUIRED]
    PAY -- yes --> FIN{existing order<br/>finished?}
    FIN -- yes --> E3[409 ALREADY_PAID or<br/>ORDER_NOT_PAYABLE]
    FIN -- no --> EL{self-record checks}
    EL -- fail --> E4[the event error, unchanged]
    EL -- pass --> NEW[find the order, or write guard, order,<br/>timeline, pending record and lock together]
    NEW --> ACT{attempt in progress?}
    ACT -- no --> START[new attempt, provider session]
    ACT -- yes --> Q{provider status}
    Q -- pending, unexpired --> SAME[200 with its session]
    Q -- success --> DONE[complete the payment<br/>409 ALREADY_PAID]
    Q -- failed, expired<br/>or session over --> START
    START --> OK[201 order and session]
```

- **One order per guard:** `GUARD#<occurrenceId>#<activityId>#<participantId>` holds `ownerOrderId` and is written only if absent. `occurrenceId` must belong to `eventId`, so one occurrence cannot be paid under two IDs.
- **Lock:** the order transaction also adds the activity to the event's `paymentLockedActivityIds`, only if the definition is still the one the amount was read from. Otherwise the event is read and checked again.
- **Traceability:** every activity order has a `PAYMENT_PENDING` record (`EventActivityLogs`) from the moment it exists, so a payment can always be traced to the participant's activity. Request orders belong to no event and have none.
- **No second charge:** an attempt starts only on an `OPEN` order (`OPEN` → `IN_PROGRESS`, conditional). Before an attempt is replaced, the provider is asked about it; if it cannot be reached, nothing changes (`502`). If it reports success, the payment is [completed](#callbacks-and-completion) there and then (`409 ALREADY_PAID`), or `409 PAYMENT_STATE_CHANGED` when the result cannot be applied. An `INITIATED` attempt older than 60 seconds has no session and is marked `FAILED`.
- **Expired session:** an attempt the provider still calls `PENDING` after `expiresAt` is marked `EXPIRED` and stays watched. An `UNKNOWN` attempt stays `UNKNOWN` until the provider gives a final answer.
- **Provider failure:** the attempt is `FAILED` (`GATEWAY_ERROR`), the order returns to `OPEN`, and the API returns `502 PAYMENT_GATEWAY_ERROR` (`503` when the provider is not configured).
- **Stored with a pending attempt:** `sessionPayload` on the attempt, `PORDER#<provider>#<ref>`, and `WATCH#ATTEMPT#<attemptId>` (`pendingShard` `WATCH`, `nextCheckAt` after the first poll delay, `checks`).
- **Idempotency:** `IDEM#<profileId>#<key>` holds a fingerprint of the request and, on success, its result. A failed request releases the key; an unfinished one can be taken over after 60 seconds.
- **Rate limit:** `RATE#<profileId>#<window start>` counts order and attempt requests in fixed windows (`riderRateLimit`). Replays are not counted.
- **Timeline types:** `ORDER_CREATED`, `ATTEMPT_CREATED`, `ATTEMPT_PENDING`, `ATTEMPT_FAILED`, `ATTEMPT_EXPIRED`, `ATTEMPT_RELEASED` (order reopened, attempt unchanged), `ATTEMPT_UNKNOWN`, `ORDER_EXPIRED`, `PAYMENT_SUCCEEDED`, `REQUEST_CANCELLED`, `REFUND_REQUESTED`, `REFUND_PENDING`, `REFUND_SUCCEEDED`, `REFUND_FAILED`, `REVERSAL_RECORDED`. `from`/`to` are order statuses; the actor is the `profileId`, a staff `sub`, `SYSTEM` or `GATEWAY`.
- **My payments:** the tours come from `RiderTours`; each is read through `ParticipantIndex` under the caller's Rider ID and pre-registration ID, then filtered by `profileId`. Tours without a `Payment` table are skipped.

## Callbacks and completion

`PaymentCallbackApi` is public: `POST /v1/payments/callbacks/{provider}`, no authorizer, no CORS, throttled (burst 20, rate 10). Its function, `payment_callback`, has a reserved concurrency of 10 (parameter `PaymentCallbackReservedConcurrency`; `0` reserves none, used in a dev account whose Lambda quota is too low to reserve any). The provider's signature is what authenticates a call.

| Module (`foundation/`) | Holds |
|---|---|
| `callbacks` | Applies each verified event once |
| `event_bridge` | What a payment result does to the order and the event |
| `refunds`, `reversals` | What a [refund](#refunds) or [reversal](#reversals-and-disputes) result does |
| `exceptions` | [Cases that need an organizer](#exceptions) |
| `notify`, `metrics` | Notifications; CloudWatch metrics |

```mermaid
sequenceDiagram
    autonumber
    participant G as Gateway provider
    participant H as payment_callback
    participant I as integration
    participant F as foundation
    participant D as DynamoDB
    G->>H: signed callback
    H->>H: body at most 64 KB (413)
    H->>I: verify_and_parse (404, 401, 503)
    I-->>H: normalised events
    loop each event
        H->>F: handle
        F->>D: CBEVT# already applied? then skip
        F->>D: PORDER# reference, order and attempts
        F->>D: one transaction
        F->>D: CBEVT#
        F-)F: notify (never fails the payment)
    end
    H-->>G: 200, or 500 to have it sent again
```

**Replays.** `CBEVT#<provider>#<eventId>` (30 days) is written after the change, so a delivery that failed half way is applied when the provider repeats it. Applying is also safe to repeat by itself: every write is conditional on what was read, and a conflict is read and decided again, up to three times.

**Answers.** A result that cannot be applied (unknown reference, or an amount that differs from the attempt's) is logged, acknowledged with `200`, not remembered and changes nothing. A write that fails is `500`. A signature failure is logged without the signature and counted in the metric `PaymentCallbackSignatureFailure` (namespace `tour-data-api/Payments`, dimension `Stack`), written as an embedded metric format log line. A reversal that arrives before its payment's success is `500`, so it is sent again.

**Success.** One `TransactWriteItems` writes the attempt (`SUCCESS`, `utr`, `maskedVpa`, `providerTxnRef`), the order, the `PTXN#` and `UTR#` references, the timeline entry, the removal of the poller's `WATCH#` item, the `SETTLEWAIT#` item, any exception and, for an activity order, the record with the applicant status change. Notifications follow the commit.

| Situation | Order | Activity record | Exception |
|---|---|---|---|
| `OPEN` or `IN_PROGRESS` | `PAID` | Pending record becomes `COMPLETED`, `method` `PAYMENT`, recorded by `SYSTEM` | None |
| Activity window has closed | `PAID`, `LATE_COMPLETION` | Written, `lateCompletion` | `LATE_COMPLETION` |
| `onSuccessStatus` not allowed from the current status | `PAID` | Written, status unchanged | `STATUS_NOT_APPLIED` (`details.recordWritten` `true`) |
| Event, occurrence or activity no longer readable | `PAID` | Stays pending | `STATUS_NOT_APPLIED` (`details.recordWritten` `false`) |
| A record for the activity already exists (for example an opt-out) | `PAID`, `DUPLICATE` | Pending record is cancelled, none added | `DUPLICATE_PAYMENT` |
| Already `PAID` | Unchanged, `DUPLICATE` | None | `DUPLICATE_PAYMENT` |
| `EXPIRED`, `CANCELLED` or `REVERSED` | Unchanged, `OVERPAID` | None | `OVERPAYMENT` |

`paidPaise` grows by every successful attempt. A request order has no activity record.

**Failure or expiry.** The attempt takes the result (`UNKNOWN` can only become `FAILED`). The order returns to `OPEN`, or `EXPIRED` for a request past its expiry, only when this is its newest attempt and it is `IN_PROGRESS`. A result for a successful attempt is ignored.

**Notifications.** `PAYMENT_SUCCEEDED` and `PAYMENT_FAILED` are sent with the context `tourId`, `tourName`, `orderId`, `profileId`, `title`, `amountPaise`, `amount`, and for a success `utr`, `maskedVpa`, `paidAt`. All payment rules are listed in [Notifications](#notifications). The activity's own notifications (for example `REGISTRATION_STATUS_CHANGED`) are sent as for any record.

## Offline payments and requests

Management endpoints on `PaymentsMgmtApi`, all `PAYMENT_MANAGE`.

| Handler (`src/functions/payments/`) | Route | Module (`foundation/`) |
|---|---|---|
| `record_offline_payment` | `POST /v1/tours/{tourId}/payments/offline-payments` | `offline` |
| `create_payment_requests` | `POST /v1/tours/{tourId}/payments/requests` | `payment_requests` |
| `cancel_payment_request` | `POST /v1/tours/{tourId}/payments/requests/{orderId}/cancel` | `payment_requests` |

### Offline payment

It completes the order through the same bridge as an online success, with `method` `MANUAL`, the staff `sub` as `recordedBy` and no payments switch. The record checks are those of a staff record (`event_engine.check_staff_payment_eligibility`): no activity window and no self-service gate. It is late only when recorded after the window closed; `paidOn` does not decide it.

```mermaid
sequenceDiagram
    autonumber
    participant App as Management app
    participant H as record_offline_payment
    participant F as foundation
    participant C as common (event_engine)
    participant I as integration and gateway
    participant D as DynamoDB
    App->>H: offline payment (Idempotency-Key)
    H->>F: idempotency, tour
    F->>C: staff record checks, no writes
    F->>D: find the order, or create it and lock the activity payment
    opt an online attempt is in progress
        F->>I: query the provider
        I-->>F: pending: 409, paid: complete it and 409,<br/>failed or expired: release the order
    end
    F->>C: build completion record and status change
    F->>D: one transaction: OFFLINE attempt, order PAID,<br/>record, applicant status, timeline
    F-)App: notification after commit
    H-->>App: 201 order
```

- **Never both:** the transaction requires the order to still be `OPEN` with the `paidPaise` that was read, so an online attempt started meanwhile makes it fail (`409 PAYMENT_STATE_CHANGED`).
- **Attempt:** `channel` `OFFLINE`, no provider; `createdBy` is the staff member who recorded it. A 12-digit bank-transfer reference is also its `utr` and gets a `UTR#` reference.

### Requests

One `REQUEST` order per participant, with no activity record. All participants are checked first; then each order is written in its own transaction with its guard, timeline entry and `WATCH#EXPIRY#<orderId>` item (due at `expiresAt`). The guard is `GUARD#REQUEST#<hash of caller, Idempotency-Key, request and participant>`, so repeating a call that failed part way completes it without a second order. The stored idempotent result leaves out `notes`, which keeps 200 orders inside one item.

Paying (online or offline) or cancelling a request removes its `WATCH#EXPIRY#` item. A cancel is conditional on `OPEN` and stores `cancelReason` and `cancelledBy` on the order; the timeline holds no free text.

## Management reads

`PaymentsMgmtApi`, `PAYMENT_VIEW`; module `foundation/reporting`.

| Handler | Route | Reads |
|---|---|---|
| `get_payment_summary` | `GET …/payments/summary` | Scan of the tour's `Payment` table; open exceptions from `TypeStatusIndex` |
| `list_payment_orders` | `GET …/payments/orders` | `ParticipantIndex` for one participant, otherwise `StatusIndex`, then the records of the page. With `q`, one scan |
| `get_payment_order` | `GET …/payments/orders/{orderId}` | The order's items |
| `export_payment_orders` | `GET …/payments/export` | One scan |

The indexes hold order items only, so anything that needs every order's attempts scans the tour table once instead of querying order by order. `ActivityIndex` is keyed by occurrence, which no filter names, so event and activity filters are applied to the orders read. Names come from `RiderProfile`.

## Refunds

`PaymentsMgmtApi`, `PAYMENT_REFUND`; module `foundation/refunds`. The payments switch does not apply.

| Handler (`src/functions/payments/`) | Route |
|---|---|
| `create_payment_refund` | `POST /v1/tours/{tourId}/payments/orders/{orderId}/refunds` |
| `retry_payment_refund` | `POST /v1/tours/{tourId}/payments/orders/{orderId}/refunds/{refundId}/retry` |

A refund belongs to one `SUCCESS` attempt: the one named, otherwise the one that paid the order. What is left of it is its amount less its `REQUESTED`, `PENDING` and `SUCCESS` refunds (`422 REFUND_EXCEEDS_PAID`). A reversed attempt has nothing left. `GATEWAY` is only for UPI attempts.

```mermaid
sequenceDiagram
    autonumber
    participant App as Management app
    participant H as create_payment_refund
    participant F as foundation
    participant I as integration and gateway
    participant D as DynamoDB
    App->>H: refund (Idempotency-Key)
    H->>F: idempotency, amount and mode rules
    alt outside the gateway
        F->>D: one transaction: refund SUCCESS, refundedPaise, timeline
    else gateway
        F->>D: one transaction: refund REQUESTED, refundSeq, timeline, WATCH#REFUND#
        F->>I: refund (the attempt's own provider)
        alt the call fails
            F->>D: refund FAILED, REFUND_FAILED exception
        else accepted
            F->>D: refund PENDING, PREFUND# reference
        end
    end
    H-->>App: 201 refund and order
    I-)F: later: callback or status check
    F->>D: SUCCESS adds refundedPaise, FAILED raises an exception
```

- **No double refund:** the transaction that adds a refund also moves the order's `refundSeq` from the value that was read and requires the attempt to be still `SUCCESS`, so of two requests made at once one gets `409 PAYMENT_STATE_CHANGED`.
- **Result:** `refunds.apply_refund_event` serves callbacks and status checks. It finds the refund through `PREFUND#`, ignores an answer to a request that has since been retried, and records a `SUCCESS` even after `FAILED`, because the money has moved. `refundedPaise` changes only on `SUCCESS`.
- **Failure:** the refund is `FAILED` and a `REFUND_FAILED` case is raised, one for each failed request. A provider call that fails or times out also ends here, although the provider may have accepted it; a real adapter must make `refund` safe to repeat for one `refundId`.
- **Retry:** only a `FAILED` gateway refund, under the same `refundId`, with the amount rules checked again. It is a new provider refund.
- **Unchanged:** the activity record and the applicant status.

## Reversals and disputes

`foundation/reversals.apply_reversal_event`, for callbacks and settlement lines. The payment is found through `PORDER#`; one `REVERSAL#<id>` item per provider reversal or dispute holds its status, which only changes from `OPEN`. A new item raises a `REVERSAL` or `DISPUTE` case.

| Result | Effect |
|---|---|
| `OPEN`, `WON` | Recorded only |
| `REVERSED`, `LOST` | The attempt is `REVERSED`, its amount leaves `paidPaise`, a `PAID` order is `REVERSED` and `PAYMENT_REVERSED` is sent |
| The same, when another successful attempt remains (a duplicate) | As above, but the order stays `PAID` |

A reversal that exceeds the attempt's amount, or has an unknown reference, is logged and not applied. The activity record and the applicant status never change. A `REVERSED` order cannot be paid again.

## Exceptions

`PaymentsMgmtApi`; module `foundation/exceptions`.

| Handler | Route | Access |
|---|---|---|
| `list_payment_exceptions` | `GET /v1/payments/exceptions` | `PAYMENT_VIEW` |
| `resolve_payment_exception` | `POST /v1/payments/exceptions/{exceptionId}/resolve` | `PAYMENT_MANAGE` |

- **Items** of `PaymentReconciliation`: `pk` `EXCEPTION#<id>`, `sk` `META`, `gsi1pk` `EXCEPTION#OPEN` or `EXCEPTION#RESOLVED`, `gsi1sk` the creation time. The ID is a hash of type, tour, order and subject, so a case is raised once. `exception_op` writes it in the caller's transaction, `raise_exception` on its own; a case without a tour has no `tourId` or `orderId`.
- **List:** one status at a time, newest first. Callers with `PAYMENT_RECONCILE` also see the bank lines without a match (`gsi1pk` `BANK_LINE#UNMATCHED` and `BANK_LINE#SUGGESTED`) as `BANK_LINE_UNMATCHED`; they are not copied into exceptions and are left out when `tourId` is given.
- **Resolve:** stores the note, the time and the staff `sub`, writes an audit line and moves no money.

## Status poller and settlements

Two scheduled jobs on EventBridge Scheduler, with one role that may only invoke them. Each decides for itself whether there is work, from `AppConfig`, so a changed setting needs no redeploy.

| Handler (`src/functions/payments/`) | Schedule | Works when | Lock in `PaymentLookup` |
|---|---|---|---|
| `payment_status_poller` | every minute | `pollIntervalMinutes` has passed since the last cycle | `JOB#POLLER`, leased for the function timeout |
| `payment_settlement_fetch` | every hour | it is past `settlementFetchHourIst` (IST) and today has not been fetched | `JOB#SETTLEMENT#<date>` |

| Module (`foundation/`) | Holds |
|---|---|
| `poller` | Checks of attempts and refunds, the poll limit, request expiry, backlog metrics |
| `settlements` | Daily fetch, line matching, missing successes, management reads |
| `jobs` | Job locks |

### Status poller

It reads the `WATCH#` items of `PendingIndex` that are due, at most 100 per cycle, earliest first. A provider's answer is applied by the same functions as a callback's, and the attempt's own provider is asked, whatever the mode is now.

```mermaid
flowchart TD
    W[due WATCH# item] --> K{kind}
    K -- attempt --> Q[query_payment]
    Q -- success, failed, expired --> A[apply as a callback<br/>and remove the item]
    Q -- pending or no answer --> L{pollLimitHours<br/>since the attempt?}
    L -- yes --> U[attempt UNKNOWN, order released,<br/>UNKNOWN_ATTEMPT]
    L -- no --> S{pending and session over?}
    S -- yes --> X[attempt EXPIRED, order OPEN] --> N[next check with backoff]
    S -- no --> N
    K -- refund --> R{refund status}
    R -- REQUESTED over 60 s --> F[FAILED, REFUND_FAILED]
    R -- PENDING --> QR[query_refund: apply,<br/>or check again]
    QR -- limit reached --> UR[stays PENDING, UNKNOWN_ATTEMPT]
    K -- request expiry --> E{order}
    E -- IN_PROGRESS --> Q
    E -- OPEN and past expiresAt --> EX[order EXPIRED]
```

- **Delays:** the next entry of `pollBackoffMinutes` after each check (the last one repeats), and never later than the limit.
- **Session over:** the provider has answered `PENDING` and `expiresAt` has passed. The order is released so the rider can pay again, and the attempt stays watched. A provider that cannot be reached releases nothing.
- **Limit:** an attempt with no final answer `pollLimitHours` after it was created is `UNKNOWN` and is no longer polled. A later callback can still complete or fail it.
- **Refunds:** the limit counts from the last request to the provider. The refund stays `PENDING`, because failing it would allow a second payout; `details.refundId` identifies it in the case.
- **Metrics:** every cycle writes `PaymentsPendingOlderThan30m` (watched attempts older than 30 minutes) and `PaymentsUnknownAttempts` (open `UNKNOWN_ATTEMPT` cases).

### Settlements

Every registered provider that is available is asked for the settlements of yesterday and today. Yesterday is read again for reports published after that day's run; a settlement already stored is skipped. The raw answer is saved as `settlement-reports/<provider>/<date>.json`.

```mermaid
flowchart TD
    F[fetch_settlements] --> S[raw report to S3]
    S --> I[settlement ID from SETTLEREF#]
    I --> D{META stored?}
    D -- yes --> SKIP[skip]
    D -- no --> M[each line: PTXN# or PREFUND#]
    M -- not found --> UN[result UNKNOWN<br/>SETTLEMENT_UNKNOWN]
    M -- other amount --> MM[AMOUNT_MISMATCH<br/>SETTLEMENT_MISMATCH]
    M -- same amount --> OK[SETTLED]
    OK & MM --> P[settlementId, settlementStatus<br/>on the attempt or refund]
    UN & P --> W[LINE# items, then META]
    W --> MS[SETTLEWAIT# older than<br/>settlementMissingAfterDays:<br/>SETTLEMENT_MISSING]
```

- **Items:** `SETTLEMENT#<id>` of `PaymentReconciliation`, `META` and `LINE#<n>`. `META` is written last and has `gsi1pk` `SETTLEMENT#<bankMatchStatus>` (`UNMATCHED` until a bank statement confirms it), `gsi1sk` the settlement date.
- **Missing successes:** every online success writes `SETTLEWAIT#<attemptId>` (`PendingIndex` shard `SETTLE`) in its own transaction; a settlement line removes it. They are judged only when every report of the run was read.
- **Refunds:** a line for a refund held as `FAILED` is `SETTLED` and also raises `SETTLEMENT_MISMATCH`. A settlement never changes a payment or refund status.
- **Failure:** the run raises, so it counts as a function error, and the next hour tries again.

| Handler | Route (`PaymentsMgmtApi`) | Access |
|---|---|---|
| `list_settlements` | `GET /v1/payments/settlements` | `PAYMENT_RECONCILE` |
| `get_settlement` | `GET /v1/payments/settlements/{settlementId}` | `PAYMENT_RECONCILE` |

## Bank statement reconciliation

`PaymentsMgmtApi`, all `PAYMENT_RECONCILE`. An organizer uploads the bank's CSV; its lines are matched to gateway settlements, offline bank transfers and refunds made outside the gateway. Nothing here moves money or changes an order.

| Handler (`src/functions/payments/`) | Route or trigger | Module (`foundation/`) |
|---|---|---|
| `list_bank_formats`, `put_bank_format` | `GET /v1/payments/bank-formats`, `PUT …/{formatId}` | `bank_formats` |
| `presign_bank_upload`, `list_bank_uploads`, `get_bank_upload` | `POST`/`GET /v1/payments/bank-uploads`, `GET …/{uploadId}` | `bank_uploads` |
| `process_bank_upload` | `Object Created` of `bank-uploads/*.csv` (EventBridge) | `bank_uploads`, `bank_csv`, `bank_matching` |
| `process_bank_upload_failure` | Failure destination of the processor | `bank_uploads` |
| `list_bank_lines` | `GET /v1/payments/bank-lines` | `bank_lines` |
| `match_bank_line`, `unmatch_bank_line`, `ignore_bank_line` | `POST /v1/payments/bank-lines/{lineId}/match`, `/unmatch`, `/ignore` | `bank_lines` |
| `get_reconciliation_report` | `GET /v1/payments/reconciliation/report` | `bank_report` |

`bank_targets` holds what a line can be matched to and its claim.

```mermaid
flowchart TD
    A[POST bank-uploads<br/>formatId, fileName, sha256] --> B{FILEHASH# exists?}
    B -- yes --> R1[409 BANK_FILE_DUPLICATE]
    B -- no --> C[UPLOAD META PENDING<br/>and presigned PUT]
    C --> D[app PUTs bank-uploads/uploadId.csv]
    D --> E[Object Created:<br/>PENDING to PROCESSING]
    E --> F[parse with the format]
    F --> G{every row valid?}
    G -- no --> R2[REJECTED with row errors<br/>nothing applied]
    G -- yes --> H[skip lines whose LINEHASH# exists]
    H --> I[match by reference,<br/>then suggest by amount and date]
    I --> J[each line, its hash and its claims<br/>in one transaction]
    J --> K[FILEHASH#, COMPLETED with counts]
    K --> N[notify BANK_UPLOAD_PROCESSED]
    E -. timeout or crash .-> X[failure destination: FAILED]
```

**Items of `PaymentReconciliation`**

| `pk` / `sk` | Content and index |
|---|---|
| `UPLOAD#<uploadId>` / `META` | Status, format, counts, row errors (first 200); `gsi1pk` `UPLOAD#<status>` |
| `UPLOAD#<uploadId>` / `LINE#<n>` | One line with `matchStatus`, `matchedTo`, `suggestions`, `history`, `version`; `gsi1pk` `BANK_LINE#<status>`, `gsi1sk` `<date>#<lineId>` |
| `FILEHASH#<sha256>`, `LINEHASH#<sha256>` / `META` | A file and a line already imported |
| `EXPECTED#OFFLINE_ATTEMPT#<attemptId>`, `EXPECTED#REFUND#<refundId>` / `META` | Amount, date and reference of a bank transfer or outside refund; `gsi1pk` `EXPECTED#OPEN` or `EXPECTED#MATCHED` |

`EXPECTED#` items are written in the transaction that records the offline bank transfer or the outside refund, so matching reads no tour table and works after a tour is archived. Cash has none.

**Parsing.** UTF-8 (with or without a BOM). Header names are matched ignoring case, extra columns are allowed, and blank rows are skipped. `row` counts from the line after the header. A row needs a debit or a credit, not both. Amounts go through `Decimal` to paise; thousands separators are accepted only in their places (Western or Indian), so `1,5` is rejected rather than read as 15. Descriptions are at most 500 characters.

**Repeats.** The line hash covers date, debit, credit, description (spaces collapsed) and the number of the occurrence in its file: two equal rows of one statement are both kept, and the same rows in a later statement are skipped. The file hash is of the content read and is stored when an upload completes, so a rejected or failed file can be uploaded again. A run that stops part way leaves whole lines, and the next upload imports the rest.

**Matching.** All reference matches are made before any suggestion. A reference counts when it has at least 6 characters and is an extracted reference or a whole word of the description.

| Line | Rule, in order | Result |
|---|---|---|
| Credit | Settlement UTR or ID named, net equal, dates within 3 days | `MATCHED` |
| Credit | Offline transfer references named, their amounts adding up to the line (at most 50) | `MATCHED` |
| Debit | Outside refund references named, amounts adding up to the line | `MATCHED` |
| Either | Same amount within 3 days: settlement or offline transfer (credit), outside refund (debit), at most 10 | `SUGGESTED` |
| Either | Otherwise | `UNMATCHED` |

- **One line per target:** a claim is a conditional write on the settlement's `META` or the `EXPECTED#` item. When a target is taken while a line is being written, the line is stored `UNMATCHED`.
- **Settlements** show `bankMatchStatus` `SUGGESTED` while a line suggests them and `MATCHED` once claimed; ignoring the line or matching it elsewhere returns them to `UNMATCHED`.
- **Manual:** `match` (status `MANUAL`) accepts different amounts, which the report shows as short or excess; `unmatch` releases the claims; `ignore` needs a reason. Each change is conditional on the line's `version`, kept in its `history` and written as an audit line.
- **Report:** lines by transaction date. `SUGGESTED` counts as unmatched, `MANUAL` as matched. CSV cells that a spreadsheet would run are escaped.
- **Processor:** 900-second timeout, no retries. The upload URL does not limit the size, so the processor rejects a larger object before reading it.

## Notifications

`foundation/notify.py` calls the common `notification_service.notify` after the change is stored. A notification problem never fails a payment operation. The rules are seeded by `scripts/seed_notification_rules.py`; their templates and targets are in [Notifications design](notifications.md#payment-rules).

| Rule | Sent when | To |
|---|---|---|
| `PAYMENT_SUCCEEDED` | A payment succeeds, online or offline | Payer |
| `PAYMENT_FAILED` | The payment in progress fails or expires at the gateway | Payer |
| `PAYMENT_REQUESTED` | A request order is created (once, also when the call is repeated) | Participant |
| `PAYMENT_REQUEST_CANCELLED` | A request is cancelled | Participant |
| `PAYMENT_DUE_REMINDER` | Staff send a [reminder](#due-reminders) | The recipients |
| `REFUND_PROCESSED` | A refund succeeds, through or outside the gateway | Payer |
| `REFUND_FAILED` | A gateway refund fails | Administrators |
| `PAYMENT_REVERSED` | A reversal or lost dispute takes money back | Administrators |
| `PAYMENT_EXCEPTION_RAISED` | A new [exception](#exceptions) is stored | Administrators |
| `BANK_UPLOAD_PROCESSED` | A bank statement upload completes | Administrators |

- **Context:** `tourId`, `tourName`, `orderId`, `profileId`, `title`, `amountPaise`, `amount` (formatted ₹), and where it applies `utr`, `maskedVpa`, `paidAt`, `refundAmount`, `reason`, `exceptionType`, `uploadId`. The email channel renders its receipts from the same context. No seeded template shows `reason`.
- **One alert per event:** a failed refund and a reversal that takes money back are exceptions too, but send only `REFUND_FAILED` or `PAYMENT_REVERSED`.
- **Exceptions:** a case written in a transaction is announced after it commits (`exceptions.announce`); `exceptions.raise_exception` announces only a case it newly stored. Unmatched bank lines are not announced one by one; `BANK_UPLOAD_PROCESSED` covers them.
- **Activity records** send their own notifications as before.

### Due reminders

`POST /v1/tours/{tourId}/payments/reminders` (`send_payment_reminder`, `foundation/reminders.py`, `PAYMENT_MANAGE`). It sends one `PAYMENT_DUE_REMINDER` whose audiences are the `PROFILE#` of each recipient, at most 1000, and is refused while payments are off (`409 PAYMENTS_DISABLED`).

```mermaid
flowchart TD
  A[Reminder request] --> B{Payments on for the tour?}
  B -- no --> R[409 PAYMENTS_DISABLED]
  B -- yes --> C{Body}
  C -- orderIds --> D[OPEN orders:<br/>unexpired requests,<br/>activity orders still payable]
  C -- eventId + activityId --> E[Everyone who could pay the activity today]
  D --> E2[Drop repeats, cap at 1000]
  E --> E2
  E2 --> N[notify PAYMENT_DUE_REMINDER]
```

**Payable today** means the rider self-record checks would pass now, applied to all participants at once (`event_engine.self_record_candidates`): an `ACTIVE` occurrence with the activity window open and self-service allowed, an eligible applicant or active (and, if required, registered) rider, prerequisites and sequence met, and no record (paid or opted out). A participant with a payment in progress for the activity is left out.

## Tour archive

`ArchiveTourFunction` attaches `PaymentsLayer` and asks `foundation.archive_guard` before it exports or deletes anything. The guard reads the tour's `Payment` table consistently (the indexes lag behind, and a refund given up at the poll limit has no work item).

```mermaid
flowchart TD
    A[POST /v1/tours/tourId/archive] --> B{order IN_PROGRESS, or<br/>refund REQUESTED or PENDING?}
    B -- yes --> R[409 PAYMENTS_NOT_SETTLED with counts<br/>nothing exported or deleted]
    B -- no, or no Payment table --> C[export and delete the tour tables<br/>Payment is exported even with exportToS3=false]
    C --> D[Payment.json is tagged retention=payments-8y<br/>PhotosBucket expires it after 2922 days]
```

- An `OPEN` order (an unpaid request or activity) does not block the archive.
- `PaymentLookup` and `PaymentReconciliation` rows keep `tourId` and `orderId`, so reconciliation history and exceptions survive the archive.
- The `Payment` table is exported even with `exportToS3=false`, so the 8-year retention always applies. A failed export stops the archive with `ARCHIVE_EXPORT_FAILED`, as for the other tables.
- The payments switch does not apply.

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
    API->>F: idempotency, switch, rate limit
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

If the callback does not arrive, the [status poller](#status-poller) queries the provider and applies the result through the same functions.

## Security and operations

### Access

- `PaymentCallbackApi` is the only public API. It is throttled, its function has reserved concurrency 10, bodies over 64 KB are refused, and the provider's signature is checked before the body has any effect.
- Every function has its own role, limited to the tables, keys, parameters and S3 prefixes it uses.
- Gateway credentials are SSM SecureString parameters under `/<env>/payments/<provider>/`. An Administrator stores them with a policy that cannot read them back ([administrator guide](../guides/payments-gateway-credentials.md)).

### Logging

Payment functions use Lambda's JSON log format: one object per line with `timestamp`, `level`, `logger`, `requestId` and `message`. In the message, identifiers and normalised codes are written as `name=value`. VPAs, signatures, secrets, headers and bodies are never logged; `tests/test_payments_logging.py` checks every log call in the payment layer and functions. The common logger leaves JSON output to the Lambda runtime, so a line is not repeated as plain text.

### Alarms

All are in `PaymentsStack`. Like the other alarms of the platform they have no notification action. Custom metrics are in the namespace `tour-data-api/Payments` with the dimension `Stack`, written as embedded metric format log lines, so they need no permission or log filter.

| Alarm | Fires when | First check |
|---|---|---|
| `PaymentCallbackSignatureAlarm` | A callback is rejected for its signature | The provider's callback secret and `callback-secret`; unexpected callers |
| `PaymentCallbackApiErrorsAlarm` | The callback API answers `5xx` | `PaymentCallbackFunction` logs; the provider sends the callback again |
| `PaymentsPendingBacklogAlarm` | An attempt has had no final answer for over 30 minutes | Poller logs and the provider's status |
| `PaymentsUnknownAttemptsAlarm` | An `UNKNOWN_ATTEMPT` exception is open | Resolve it in the [exceptions list](#exceptions) |
| `PaymentRefundFailureAlarm` | A gateway refund fails | The `REFUND_FAILED` exception; retry the refund |
| `PaymentSettlementFetchErrorsAlarm` | The settlement fetch fails | Its logs; the next hour tries again |
| `BankUploadProcessorErrorsAlarm` | The bank upload processor crashes or times out (a rejected file is not an error) | Its logs; the upload is marked `FAILED` |

The two poller alarms keep their state between cycles, because their metrics are written only when the poller runs. If the poller itself keeps failing, these two receive no data and no other alarm reports it.

## Open points for the contract review

The app plans (rider and management) still need to be checked against these; the review was due before phase B6 and has not been held. Each row is what the contract assumes until it is changed.

| # | Point | Assumed |
|---|---|---|
| 1 | The HLD state diagrams have no path for a success after an attempt is `FAILED` or `EXPIRED`, but the requirements say the money must be accepted | `FAILED`/`EXPIRED` → `SUCCESS` is allowed |
| 2 | A duplicate payment must be refundable | `paidPaise` is the total of all successful attempts; the refund request takes an optional `attemptId` |
| 3 | The requirements ask for all self-record checks, including the activity window, before an order is created. Staff often record offline payments late | Offline payments skip only the window check and the record is flagged late |
| 4 | Offline payment while an online attempt is pending | Rejected with `409 PAYMENT_IN_PROGRESS` |
| 5 | Creating requests while payments are off | Rejected with `409 PAYMENTS_DISABLED`; offline payment of existing orders stays allowed |
| 6 | Unmatched bank lines in the exceptions list, which `SUPER_USER` can read | Returned only to callers with `PAYMENT_RECONCILE` |
| 7 | Details the plan did not fix: field length limits, summary and report definitions, timeline types, the extra not-found and conflict codes | As written in the [API reference](api-reference.md#payments) |
| 8 | Offline payment of a request past `expiresAt` | Rejected with `409 ORDER_NOT_PAYABLE`, like an online payment |
| 9 | The requirements let a request be cancelled until it is paid; the plan and contract only while `OPEN` | An `IN_PROGRESS` request cannot be cancelled until its attempt ends |
| 10 | The requirements say a reversal marks the order as reversed, without covering a reversed duplicate payment | The order stays `PAID` while another successful payment covers it |
| 11 | `paidPaise` after a reversal | The reversed amount is deducted, so refunds made before it can make `netPaise` negative |
| 12 | A gateway refund whose provider call fails | `201` with the refund `FAILED` (not `502`), so a repeat of the request does not ask the provider again |
| 13 | The requirements set the poll limit for attempts only | A refund still `PENDING` at the limit stays `PENDING`, is no longer polled and is raised as `UNKNOWN_ATTEMPT` |
| 14 | A session that is over while the provider still says `PENDING` | The attempt is `EXPIRED` and the order reopened; it becomes `UNKNOWN` if there is still no final answer at the limit |
| 15 | The plan and HLD skip a line that was already imported, without saying how equal rows of one statement are told apart | Both are kept; they are skipped only when a later statement repeats them |
| 16 | A reference short enough to appear by chance (a receipt number such as `42`) | References under 6 characters are never matched automatically |
| 17 | Reminders while payments are off, which the requirements do not cover | Rejected with `409 PAYMENTS_DISABLED`, as the rider payment UI is hidden |
| 18 | Two states that block the archive can stay: a refund left `PENDING` at the poll limit (point 13; resolving its exception does not change it), and an order whose attempt is still `INITIATED` because the creating request crashed | The tour is not archived until a callback, a retry by the rider or an offline payment settles it; there is no override |
| 19 | Payment activity after the archive: a late success of an `EXPIRED` or `UNKNOWN` attempt, and a settlement that lists a payment made shortly before | The late success is only logged; the settlement line raises `SETTLEMENT_UNKNOWN`, and later `SETTLEMENT_MISSING` |
