# Payments — high-level end-to-end solution design
_Status: **Approved** (2026-12-13) · Last updated: 2026-12-13_

This document is the platform-wide high-level design (HLD) for the Payment feature across `tour-data-api` (backend), `tour-rider-app` and `tour-mgmt-app`. It records the agreed scope. It is not a contract: the per-repo requirement documents and the four implementation plans (see [§15](#15-delivery-plans-and-documents)) carry the details, and the backend plan ([P1](payments-backend-implementation-plan.md) §2) records the decisions taken while planning, including the nested-stack deployment of payments and email.

---

## 1. Scope baseline (agreed decisions)

| Area | Decision |
|---|---|
| Payment method | UPI only, **Intent** flow (Collect is deprecated by NPCI). INR only. One merchant account per deployment. |
| Gateway | Provider not yet chosen. Everything is built except the real provider adapter. **dev** and **test** can run in `MOCK` or `SANDBOX` mode (switched by configuration). **prod** runs `LIVE` only. |
| On/off | Platform-wide switch plus a per-tour enable, changed at runtime (no redeploy or app release). When **off**: new online payments are blocked and rider payment UI is hidden. Callbacks, status checks, refunds and reconciliation keep running. Staff complete payment activities by recording an offline payment, which is always allowed. Riders see "Pay at the organizer's desk" (O7). |
| Activity payment | Configured per activity on `TOUR_RIDER` and `APPLICANT` events, with a fixed amount. The amount can be edited until the first payment order exists. There is no occurrence override. One payment per participant per activity per occurrence. Enabling payment means self-service. The event, occurrence or override `false` still pauses it (gate model). Each priced add-on is its own activity. Optional activities may allow opt-out. |
| Completion | A successful payment writes the activity's completion record. The existing sequence and prerequisite rules then enable the next activities; there is no new auto-advance logic. On applicant events, success can also move `CONFIRMED → TOUR_FEE_PAID` (the transition table is still enforced). A success that arrives after the activity window closed is accepted and flagged. |
| Offline payments | Staff can record a cash or bank-transfer payment, which completes the activity the same way. |
| Standalone request | An organizer requests payment from one or more tour riders or applicants: purpose, amount (fixed once created), expiry and notes. It can be cancelled until it is paid. It has no Event Engine effect. Allowed on `OPEN`, `ACTIVE` and `COMPLETED` tours. |
| Refunds | Full or partial, through the gateway or recorded as made outside it. ADMINISTRATOR only, with a mandatory reason and no approval step. A refund never undoes the activity record or the applicant status. Duplicate payments are flagged for refund, never refunded automatically. Withdrawal does not refund. |
| Reversals | Bank auto-reversals and chargebacks or disputes, as reported by the gateway, are tracked and raise alerts. There is no dispute-evidence workflow. |
| Reconciliation | Gateway callbacks, a scheduled status check for stuck payments, daily settlement-report matching (fees and net amounts; also supported by the mock), and bank-statement CSV upload with configurable column mapping. The CSV covers gateway settlements **and** direct transfers for offline payments. ADMINISTRATOR only. |
| RBAC | View: ADMINISTRATOR, SUPER_USER. Manage, refund and reconcile: ADMINISTRATOR. Riders see their own payments only. |
| Merchant setup | ADMINISTRATOR maintains the merchant account through a screen. It is stored in a shared (global) table. |
| Retention | Payment records and bank statements are kept for 8 years. Only a masked VPA is stored. |
| Notifications | Push and inbox for riders and organizers, plus due-date reminders. **Email receipts** are delivered through a new, generic backend Email channel that has its own plan ([§12](#12-notifications-and-email-receipts)). |
| Not in scope | Payment links, QR fallback (later), instalments within one activity, waivers (later), coupons, convenience fees, cards, net banking, wallets, AutoPay, other currencies, PDF receipts (later), GST invoices, dispute workflow, refund approval step, multiple merchants or split settlements, SMS. |

---

## 2. Architecture overview

```mermaid
flowchart LR
  subgraph RA[tour-rider-app]
    RF[Payment Foundation<br/>pay UI, My payments, switch]
    RI[Payment Integration<br/>PaymentLauncher port]
    RG[Payment Gateway<br/>mock launcher / provider SDK]
    RF --> RI --> RG
  end
  subgraph MA[tour-mgmt-app]
    MF[Payment Foundation<br/>dashboard, requests, refunds,<br/>reconciliation, merchant, switch]
  end
  subgraph BE[tour-data-api]
    API[Rider API / Mgmt API]
    CB[Payment Callback API<br/>public, signature-verified]
    BF[Payment Foundation<br/>orders, state machines, ledger,<br/>Event Engine bridge, reconciliation]
    BI[Payment Integration<br/>GatewayPort, provider registry,<br/>normalised events]
    BG[Payment Gateway<br/>mock provider / real provider]
    EE[Event Engine]
    NS[notification_service<br/>inbox, push, email*]
    SCH[EventBridge Scheduler<br/>status poller, settlement fetch]
    API --> BF
    CB --> BI
    BF --> BI --> BG
    BI --> BF
    BF --> EE
    BF --> NS
    SCH --> BF
  end
  RG -- UPI intent --> UPI[UPI app on phone]
  BG <--> PG[(Gateway provider)]
  PG -- webhooks --> CB
  RF --> API
  MF --> API
```

`*` The Email channel is delivered by the separate Email plan.

**Guiding principles**

1. **The server is the authority.** The app's result after the UPI app returns is only a hint. Payment state changes only from a verified gateway callback, a gateway status query or a staff action.
2. **The amount always comes from the server.** Clients never send an amount for activity payments. It is read from the activity definition (or from the request record for standalone requests).
3. **Gateway independence.** Foundation knows only the normalised Integration model. Replacing the provider means a new Gateway module and a registry entry, nothing else.
4. **Idempotency everywhere.** Order creation, callbacks, poll results, refunds and CSV matching can all be repeated safely.
5. **Money is never lost when the switch is off.** The switch gates *new* payment starts and rider UI only.

---

## 3. Module responsibilities per repo

| Repo | Payment Foundation | Payment Integration | Payment Gateway |
|---|---|---|---|
| **tour-data-api** | Switch and config, merchant setup, payment orders and standalone requests, attempt/refund/reversal state machines, append-only payment timeline, Event Engine bridge, offline payments, status poller, settlement and bank-CSV reconciliation, dashboard and export APIs, notifications, RBAC. | `GatewayPort` interface (create order/session, query status, refund, query refund, fetch settlements, verify and parse callback). Provider registry that selects the adapter from the active mode. Normalised models (`GatewayPaymentEvent`, `GatewayRefundEvent`, `GatewaySettlement`, …). Callback entry point that verifies first, then dispatches to Foundation. Secrets resolution. | `mock` provider (all scenarios, signed mock callbacks, mock settlement reports). Later, the chosen provider's adapter (`SANDBOX` and `LIVE` use the same adapter with different endpoints and credentials). |
| **tour-rider-app** | Pay button and status on existing activity and registration screens, standalone requests list, My payments (history and receipt view), payment status screen, switch handling. | `PaymentLauncher` port: `launch(session) → ClientOutcome` (advisory). Selects the implementation from the session's `provider` field. | `mock` launcher (a simulated UPI-app screen with outcome choices). Later, the provider's SDK or intent launcher. |
| **tour-mgmt-app** | Payments dashboard, order list and detail timeline, standalone requests, offline payment entry, refunds, exceptions, settlement and bank reconciliation, merchant setup, switch and per-tour enable, payment settings in the event definition editor. | **Not needed.** | **Not needed.** |

**Answer to Q6 (organizer refunds):** the management app calls the backend refund API (Foundation). The backend Foundation calls Integration, which calls its own Gateway module to reach the provider. Organizer screens never talk to the gateway, so the management app needs no Integration or Gateway module. Provider references are shown as plain fields (`provider`, `providerRef`).

**Code placement (follows each repo's existing structure; final paths go in the plans):**

- Backend (decision O3):
  - Lambda handlers in `src/functions/payments/`, like the other API domains.
  - A **separate Lambda layer**, `PaymentsLayer` (`src/layers/payments/`), next to `CommonLayer`, with three packages:

  ```text
  src/layers/payments/
  ├── requirements.txt          # provider SDK later; empty for the mock
  ├── foundation/               # Payment Foundation
  ├── integration/              # Payment Integration (GatewayPort, registry, normalised models)
  └── gateway/
      ├── mock/                 # Payment Gateway: mock provider
      └── <provider>/           # Payment Gateway: real provider (later)
  ```

  **Package names (O3a, decided):** `foundation`, `integration` and `gateway`, without a prefix, because they already sit under `src/layers/payments/`. SAM unpacks them as top-level packages in `/opt/python`, alongside the `CommonLayer` modules. P1 adds a unit test that fails if a layer dependency installs a top-level package with one of these names.
- **Layer dependency rule:** `PaymentsLayer` → `CommonLayer` only (event engine, applicant service, notification service, handler utilities, RBAC, models). **Common never imports payments**, because existing functions do not attach `PaymentsLayer`. Payment-related changes inside common are limited to data and rules that need no payments code (see [§7](#7-event-engine-integration-existing-components-switch-aware)). Functions that need both attach both layers (2 of the 5 layers allowed per function).
- Tooling follows the new layer: the test `sys.path` setup, the pylint `init-hook` in `pyproject.toml`, the `Makefile` dependency install, and CI coverage.
- Rider app:
  - Foundation in `src/screens/payments/`, `src/components/payments/`, `src/context/PaymentsContext.tsx` and `src/services/api/paymentsApi.ts`
  - Integration in `src/services/payments/integration/`
  - Gateway in `src/services/payments/gateway/mock/`
  - existing screens (event details, My registration, Home cards) modified in place
- Management app:
  - `src/screens/payments/`, `src/components/payments/`, `src/services/api/paymentsApi.ts` and a payments config context
  - the event definition editor and Applicants screen modified in place

---

## 4. Domain model

### 4.1 Entities

| Entity | Meaning | Key attributes |
|---|---|---|
| **PaymentOrder** | What one participant owes for one purpose. | `orderId`, `purpose` (`ACTIVITY` \| `REQUEST`), `tourId`, `participantType` (`TOUR_RIDER` \| `APPLICANT`), `participantId`, `profileId`, `eventId` / `occurrenceId` / `activityId` (activity orders), `title`, `amountPaise`, `currency=INR`, `status`, `paidPaise`, `refundedPaise`, `expiresAt`, `flags` (`LATE_COMPLETION`, `DUPLICATE`, `OVERPAID`), `createdBy`, timestamps |
| **PaymentAttempt** | One try to pay an order: a gateway session or an offline entry. | `attemptId`, `channel` (`UPI_INTENT` \| `OFFLINE`), `provider`, `providerOrderRef`, `providerTxnRef`, `utr` (UPI reference), `maskedVpa`, `status`, `failureCode` (normalised), `offlineMethod` (`CASH` \| `BANK_TRANSFER`), `offlineReference`, `recordedBy` |
| **Refund** | Money returned against a paid order. | `refundId`, `amountPaise`, `reason`, `mode` (`GATEWAY` \| `OUTSIDE_GATEWAY`), `status`, `providerRefundRef`, `requestedBy` |
| **Reversal / Dispute** | Bank reversal or chargeback reported by the gateway. | `type`, `status` (`OPEN`, `WON`, `LOST`, `REVERSED`), `amountPaise`, `providerRef` |
| **PaymentEvent** | Append-only timeline entry (audit) for every change. | `at`, `type`, `actor` (`SYSTEM`, `GATEWAY`, user or profile ID), `from` → `to`, `details` (no secrets, no PII beyond IDs) |
| **Settlement** | One gateway payout to the merchant bank account. | `settlementId`, `providerRef`, `utr`, `date`, `grossPaise`, `feesPaise`, `taxPaise`, `netPaise`, `lines[]` (attempt or refund references), `bankMatchStatus` |
| **BankStatement / BankLine** | An uploaded bank CSV and its parsed rows. | `uploadId`, `formatId`, `status`. Per line: `date`, `type`, `description`, `debitPaise`, `creditPaise`, `extractedRef`, `matchStatus`, `matchedTo` |

### 4.2 State machines

```mermaid
stateDiagram-v2
    direction LR
    [*] --> OPEN: order created
    OPEN --> IN_PROGRESS: attempt started
    IN_PROGRESS --> OPEN: attempt failed / expired
    IN_PROGRESS --> PAID: attempt SUCCESS
    OPEN --> PAID: offline payment recorded
    OPEN --> EXPIRED: window closed / request expiry
    OPEN --> CANCELLED: organizer cancels request
    PAID --> REVERSED: gateway reversal / chargeback lost
    PAID --> [*]
```

`refundedPaise` reports refunds separately; the order stays `PAID` and its label shows *Partly refunded* or *Refunded*. Only one attempt can be in progress per order, which prevents a double debit. If the rider retries while an attempt is pending, the existing attempt is returned or checked first.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> INITIATED
    INITIATED --> PENDING: session returned to app
    PENDING --> SUCCESS
    PENDING --> FAILED
    PENDING --> EXPIRED: gateway session timeout
    PENDING --> UNKNOWN: poll limit reached (manual review)
    UNKNOWN --> SUCCESS
    UNKNOWN --> FAILED
    SUCCESS --> REVERSED: bank auto-reversal
```

Refund: `REQUESTED → PENDING → SUCCESS | FAILED`. An `OUTSIDE_GATEWAY` refund is recorded directly as `SUCCESS`.

**Late or extra successes:** a `SUCCESS` that arrives for an order that is already `PAID`, `EXPIRED` or `CANCELLED` is still accepted. The money has been taken. The order is flagged `DUPLICATE` or `OVERPAID` and listed under Exceptions for an organizer refund (Q19).

---

## 5. Data placement (DynamoDB, S3, configuration)

| Store | Scope | Content |
|---|---|---|
| `Payment-{tourId}` (new tour table, #15) | Tour | Orders, attempts, refunds, reversals and timeline in one table: PK `orderId`, SK `ORDER` \| `ATTEMPT#…` \| `REFUND#…` \| `EVT#<ts>#…`. GSIs: `ParticipantIndex` (`participantId`, `createdAt`) for My payments and per-rider views; `StatusIndex` (`status`, `updatedAt`) for the dashboard and exceptions; `ActivityIndex` (`activityKey` = `occurrenceId#activityId`, `participantId`), which also enforces one order per participant per activity per occurrence through a conditional put on a guard item. Provisioned, repaired and archived with the tour. |
| `PaymentLookup` (new shared) | Global | Maps every provider reference (order, transaction, refund, settlement) and UTR to `tourId` and `orderId`, so callbacks and CSV lines can be resolved without tour context. Sparse GSI `PendingIndex` (`pendingShard`, `nextCheckAt`) for the cross-tour status poller. 8-year TTL. |
| `PaymentReconciliation` (new shared) | Global | Settlements and their lines, bank statement uploads, bank lines and matches. Bank accounts and settlements span tours, so this table is shared. 8-year TTL. |
| `AppConfig` (existing shared) | Global | `PAYMENT/SETTINGS` (platform `enabled`, `mode` within the allowed modes, poller and expiry tuning). `PAYMENT/MERCHANT` (merchant ID, display name, payee VPA, settlement bank account masked, provider, contact; non-secret). `BANK_CSV_FORMAT/DEFAULT` (the seeded sample format, [§9.3](#93-bank-statement-csv)). |
| `TourMaster` (existing shared) | Per tour | `paymentsEnabled` (per-tour enable, default `false`). |
| `Event-{tourId}` (existing) | Tour | Activity `payment` block (`enabled`, `amountPaise`, `description`, `onSuccessStatus` for applicant events) and `paymentLockedAt` (set when the first order is created; amount changes are then rejected). |
| `EventActivityLogs-{tourId}` (existing) | Tour | Records created by payments: `method = PAYMENT` (rider self-service by payment) or `MANUAL` with `paymentOrderId` (offline), plus `lateCompletion`. |
| SSM SecureString `/<env>/payments/<provider>/*` | Env | Gateway API keys and callback-signing secret (also for the mock signer). Never in AppConfig or responses. An ADMINISTRATOR stores them by following a step-by-step guide ([§13.1](#131-gateway-credentials-administrator-procedure)). |
| S3 (a dedicated bucket) | Env | Uploaded bank CSVs and settlement report files. Private, SSE, 8-year lifecycle. Tour archive exports that include `Payment-{tourId}` keep an 8-year lifecycle. |

All amounts are integers in **paise**. All timestamps are ISO 8601 UTC.

**Archive:** `Payment-{tourId}` is exported and deleted with the other tour tables, as today. Shared lookup and reconciliation rows keep `tourId` and `orderId`, so reconciliation history survives and points to the archived export. A tour with orders that are not final (`IN_PROGRESS`, pending refund) is blocked from archiving (`409 PAYMENTS_NOT_SETTLED`).

---

## 6. Switch, modes and environments

```mermaid
flowchart TD
  P[SAM parameter PaymentAllowedModes<br/>dev/test: MOCK,SANDBOX · prod: LIVE] --> V{validate}
  C[AppConfig PAYMENT/SETTINGS<br/>enabled, mode] --> V
  T[TourMaster.paymentsEnabled] --> E
  V --> E{payments available<br/>for this tour?}
  E -- yes --> NEW[new orders / attempts allowed]
  E -- no --> BLOCK[new orders blocked 409 PAYMENTS_DISABLED<br/>rider UI hidden; staff manual completion]
  ALWAYS[callbacks · poller · refunds · reconciliation] -. always run .-> BF[(Foundation)]
```

- **Deploy-time guard:** `PaymentAllowedModes` is a stack parameter. Prod allows only `LIVE`, and deployment fails otherwise. The `mock` provider also refuses to load when the stack environment is `prod` (second guard; F6).
- **Runtime:** an ADMINISTRATOR sets `enabled` and `mode` (within the allowed modes) on the management Payment settings screen. Changes are audited and take effect immediately (short in-Lambda cache, 60 s or less).
- **Apps:** `GET /v1/payments/config` (both APIs) returns `{ enabled, mode, merchantDisplayName }`, with `paymentsEnabled` on tour responses. Apps read it at startup, on tour change and on pull-to-refresh, and hide or show payment UI. The backend still enforces the switch on every write.
- **Switching modes with open attempts:** attempts carry their `provider`/`mode`. Callbacks and polls for an attempt always use the attempt's own provider, so switching from mock to sandbox never orphans an attempt.

---

## 7. Event Engine integration (existing components, switch-aware)

Changes in `CommonLayer` handle payment **data** only. They never import `PaymentsLayer` (see [§3](#3-module-responsibilities-per-repo)): they read the activity's `payment` block, the definition's `paymentLockedAt`, a record's `paymentOrderId`, and `TourMaster.paymentsEnabled`. Logic that needs payment orders runs in `PaymentsLayer` and calls into common.

| Change | Lives in | Notes |
|---|---|---|
| `payment` block validation, amount lock, no occurrence override | Common (`event_effects.py`, `event_engine.py`) | Activity definition data |
| Reject rider self-*complete* on a payment activity (`409 PAYMENT_REQUIRED`); opt-out still allowed | Common (self-record path) | Completion only through a payment |
| Reject staff `MANUAL` record on a payment activity (`409 USE_OFFLINE_PAYMENT`) | Common (staff record path) | Staff use the offline-payment API instead (always allowed, even when the switch is off) |
| Block cancel of records with `paymentOrderId` | Common (cancel paths) | — |
| Self-record eligibility check without writing anything (a "dry-run" validator), and a record write by the system actor inside a caller-supplied transaction | Common (`event_engine.py`, `applicant_events.py`), refactored to expose these | Called by payments for order creation and completion |
| `Payment` tour table spec in `TOUR_TABLE_TYPES` | Common (`models.py`, `tour_provisioning.py`) | One table inventory for provision, repair and archive |
| Archive guard (O6) | `ArchiveTourFunction` attaches `PaymentsLayer` and calls `foundation` | Already a broad-permission function |
| Order status per activity for the rider | Payments API (`GET /tours/{tourId}/payments/me`) | Bootstrap returns only the definition's `amountPaise`/`description`. The app combines it with the bootstrap's `selfServiceAllowed`/`eligible`/`windowOpen` to show **Pay**; the server re-checks everything on order creation |

- **Definition (`event_effects.py` / `event_engine.py`):**
  - Validation: amount ≥ ₹1 and ≤ a configured maximum; payment on `NONE` or `CAPTURE_INPUT` activities (inputs without per-option pricing).
  - `onSuccessStatus` is allowed only on `APPLICANT` events and must be a valid transition target in `applicant_service.TRANSITIONS`.
  - A payment-enabled activity is self-service at activity level. Event, occurrence and override `false` still pause it (gate model; F3).
  - `allowOptOut` is allowed. Amount and enablement are locked after `paymentLockedAt`. Occurrence overrides cannot change payment fields.
- **Bootstrap (rider):** each payment activity adds `payment: { amountPaise, description }` (definition data only). The caller's order status comes from the payments API. **Pay** is shown when payments are on for the tour, the bootstrap's existing self-service, eligibility and window checks pass, and there is no `PAID` or `IN_PROGRESS` order. The server re-checks all of these when the order is created.
- **Order creation:** the existing self-record checks run first (occurrence `ACTIVE`, window open, registration, eligibility, prerequisites, sequence, duplicates). Only then is the order created.
- **Completion bridge (new `foundation/event_bridge`):** on attempt `SUCCESS`, the existing record-writing path is called with a **system actor** and `method = PAYMENT`. It writes the activity record, the order `PAID` update and (applicant events) the status transition in **one `TransactWriteItems`**. This reuses the applicant transaction pattern. Window checks are skipped for this system path; a late success is flagged `lateCompletion` (Q12).
  - If a completion record already exists (staff completed it in the meantime), no second record is written. The order is flagged `DUPLICATE` for refund review.
  - If the applicant's status no longer allows the transition, the payment is still recorded `PAID`, the activity record is written, the status is left unchanged, and an exception is raised for the organizer.
- **Cancellation:** records created by a payment (`paymentOrderId` present) cannot be cancelled by riders or staff (`409 PAYMENT_RECORD_NOT_CANCELLABLE`). This is consistent with effect records. A refund never undoes the record or the status.
- **Opt-out:** recorded as today; an opted-out activity is not payable.
- **Switch off:** rider online payment is blocked and riders see "Pay at the organizer's desk" (O7). Staff complete the activity with **Record offline payment** ([§8.3](#83-offline-payment-staff)), which is always allowed and writes a `MANUAL` record with `paymentOrderId`. The plain staff record path rejects payment activities (`409 USE_OFFLINE_PAYMENT`), so every completed payment activity has a matching payment order.
- **Dashboards:** event dashboard records and rider progress show method `PAYMENT` (a "Paid" badge in the apps), and summary counts are unchanged.

---

## 8. End-to-end flows

### 8.1 Rider pays for an activity (UPI Intent)

```mermaid
sequenceDiagram
  autonumber
  participant R as Rider app (Foundation)
  participant L as Rider app Integration→Gateway
  participant API as Rider API (Foundation)
  participant I as Integration→Gateway (backend)
  participant PG as Gateway provider / mock
  participant U as UPI app
  participant CB as Callback API
  participant EE as Event Engine bridge
  R->>API: POST /payments/orders {occurrenceId, activityId} (idempotency key)
  API->>API: switch + self-record checks, amount from definition
  API->>API: create/reuse OPEN order (conditional), lock amount
  API->>I: createSession(order, attemptId)
  I->>PG: create order/intent
  PG-->>I: providerOrderRef + intent payload
  API-->>R: {orderId, attemptId, session{provider, payload, expiresAt}}
  R->>L: launch(session)
  L->>U: UPI intent (or mock screen)
  U-->>L: return (advisory result)
  L-->>R: ClientOutcome
  R->>API: GET /payments/orders/{orderId} (poll with backoff ≤ ~2 min)
  PG-)CB: webhook (signed)
  CB->>I: verify signature → normalise
  I->>API: GatewayPaymentEvent SUCCESS (idempotent by provider event id)
  API->>EE: transact: attempt SUCCESS, order PAID, activity record (PAYMENT), applicant status
  API-)API: notify rider (push/inbox, email receipt*) — never fails the payment
  API-->>R: order PAID → activity shows Done, next activities enabled
```

If no callback arrives, the **status poller** ([§9.1](#91-gateway-side)) queries the provider. The rider can leave the screen at any time; My payments and the activity always show the server state.

### 8.2 Standalone payment request

1. An organizer creates the request in the management app (`PAYMENT_MANAGE`): select riders or applicants, purpose, amount, expiry and notes. The backend creates one `REQUEST` order per participant.
2. The rider is notified (push, inbox, email*). The request appears in the rider app's **Payments** screen (and a Home card while it is unpaid).
3. Payment follows steps 1–14 of §8.1 with `purpose = REQUEST`; on success there is no Event Engine step.
4. The organizer can cancel an `OPEN` request. Expiry moves it to `EXPIRED`, and a late success is flagged.

### 8.3 Offline payment (staff)

The organizer chooses **Record offline payment** on an activity (or a request) for a participant, entering the method, reference (UTR or receipt number), date and the fixed amount (shown, not editable). The backend creates an `OFFLINE` attempt with status `SUCCESS` and runs the same completion bridge with `method = MANUAL`. The bank CSV can later match the reference.

### 8.4 Refund

```mermaid
sequenceDiagram
  participant M as Mgmt app
  participant API as Mgmt API (Foundation)
  participant I as Integration→Gateway
  participant PG as Provider
  M->>API: POST /payments/orders/{id}/refunds {amountPaise, reason, mode}
  API->>API: PAYMENT_REFUND, amount ≤ paid − refunded, idempotency key
  alt mode = GATEWAY (UPI attempt)
    API->>I: refund(attempt, amount)
    I->>PG: refund API
    PG-->>I: providerRefundRef (PENDING)
    PG-)API: refund webhook / poller → SUCCESS | FAILED
  else mode = OUTSIDE_GATEWAY (offline or bank refund)
    API->>API: record SUCCESS with reference
  end
  API-)M: timeline updated; rider notified on SUCCESS
```

Offline-paid orders can only be refunded `OUTSIDE_GATEWAY`. A failed gateway refund raises an exception and an alert, and can be retried.

### 8.5 Reversals and chargebacks

Gateway callbacks or settlement lines for reversals and disputes create a Reversal/Dispute entry. A lost chargeback or bank reversal moves the order to `REVERSED`. The organizer is alerted, and the order appears under Exceptions. Activity and status are not changed automatically (same rule as refunds).

---

## 9. Reconciliation

### 9.1 Gateway side

| Layer | Mechanism | Result |
|---|---|---|
| Callbacks | Public `POST /v1/payments/callbacks/{provider}`. Signature verified first; idempotent by provider event ID; replayed or old events ignored. | Real-time state changes. |
| Status poller | EventBridge Scheduler (every 5 min as defult; configurable through `AppConfig`) runs a Lambda that reads `PaymentLookup.PendingIndex` for due items: attempts in `PENDING` (backoff 1, 2, 5, 10, 30 min, … up to 48 h) and refunds in `PENDING`. | Catches lost callbacks. When the limit is reached the attempt becomes `UNKNOWN` and is raised to the organizer. |
| Settlement reconciliation | Daily scheduled fetch through `GatewayPort.fetchSettlements(date)`. The mock generates reports with fees and tax. | Each attempt or refund is matched to a settlement line: `SETTLED`, missing from settlement, amount mismatch, or unknown to the platform. Settlement gross, fees and net are stored for bank matching. <br> Settlement scheduling need to be configurable.|

### 9.2 Exceptions queue

One organizer list collects every case that needs human action:
- `UNKNOWN` attempts, duplicates or overpayments, late completions, and status transitions that could not be applied
- failed refunds, reversals and disputes
- settlement mismatches, and unmatched bank lines

Each case can be resolved with a note (audited).

### 9.3 Bank statement CSV

- **Upload:** same pattern as hotel allocation uploads.
  1. A presigned S3 PUT (ADMINISTRATOR, `PAYMENT_RECONCILE`).
  2. An S3 event triggers a processor Lambda.
  3. The **whole file is validated first**. A file with invalid rows is rejected with row errors and nothing is applied.
  4. The status API reports progress.
  5. Re-uploading an identical file (checked by hash) or an overlapping row (date, amount, description) is detected and skipped.
- **Format (`BANK_CSV_FORMAT`, configurable mapping):** the seeded `DEFAULT` maps the agreed simple format:

  | Column | Field | Notes |
  |---|---|---|
  | `date` | `date` | Date format configurable (default `DD/MM/YYYY`), also ISO 8601 |
  | `transaction type` | `type` | Free text (e.g. `UPI`, `NEFT`, `IMPS`, `CASH`) |
  | `description` | `description` | Reference extraction uses configurable regex patterns (UTR 12 digits, settlement IDs) |
  | `debit amount` | `debitPaise` | Decimal rupees parsed to paise; blank = 0 |
  | `credit amount` | `creditPaise` | As above |

  The mapping config holds: header names, header row index, delimiter, date format, decimal separator, and reference regexes. ADMINISTRATOR can add more formats (for example, one per bank) on a screen. `DEFAULT` is created by `scripts/seed_app_config.py` on deploy and is never overwritten once it has been edited.
- **Auto-matching (credits):**
  1. Gateway settlement: settlement UTR or ID found in the description, net amount equal, date within ±3 days.
  2. Offline bank-transfer payment: `offlineReference`/UTR found in the description and amount equal.
  3. Otherwise a *suggested* match by amount and date window, which an organizer must confirm.

  Debits are matched to `OUTSIDE_GATEWAY` refunds the same way. Every other line stays `UNMATCHED`, `IGNORED` (with reason) or `MANUAL`. Organizers can match and unmatch lines manually. Each match is one-to-one or one line to many offline payments; all of it is audited.
- **Reports:** matched, unmatched, short and excess per period; CSV export.

---

## 10. APIs (indicative; exact contracts go into `api-reference.md` in the backend plan)

| API | Endpoint (prefix `/v1`) | Permission |
|---|---|---|
| Both | `GET /payments/config` | signed in |
| Rider | `POST /tours/{tourId}/payments/orders` (activity), `POST …/orders/{orderId}/attempts` (pay request or retry), `GET …/orders/{orderId}`, `GET /tours/{tourId}/payments/me` (orders and requests), `GET /payments/me` (all tours) | `PAYMENT_SELF` (new, RIDER), own data only |
| Mgmt | `GET /tours/{tourId}/payments/summary`, `GET …/payments/orders` (filters, search, paging), `GET …/orders/{orderId}` (with timeline), `GET …/payments/export` | `PAYMENT_VIEW` |
| Mgmt | `POST …/payments/requests`, `POST …/requests/{orderId}/cancel`, `POST …/orders/{orderId}/offline-payments`, `GET/PUT /payments/settings`, `GET/PUT /payments/merchant`, `PUT /tours/{tourId}/payments/enabled`, `POST …/exceptions/{id}/resolve` | `PAYMENT_MANAGE` |
| Mgmt | `POST …/orders/{orderId}/refunds` | `PAYMENT_REFUND` |
| Mgmt | settlements list and detail, bank formats CRUD, bank upload presign and status, bank lines, match and unmatch, reconciliation report | `PAYMENT_RECONCILE` |
| Callback (public, separate HTTP API, no authorizer) | `POST /payments/callbacks/{provider}` | Provider signature (AGENTS.md) |
| Dev/test only | `POST /payments/mock/simulate` (drives mock scenarios; route deployed only when `MOCK` is an allowed mode) | `PAYMENT_SELF` or `PAYMENT_MANAGE` |

**RBAC additions:**
- ADMINISTRATOR: `PAYMENT_VIEW`, `PAYMENT_MANAGE`, `PAYMENT_REFUND`, `PAYMENT_RECONCILE`.
- SUPER_USER: `PAYMENT_VIEW`.
- RIDER: `PAYMENT_SELF`.
- Others: none.
- Each new Lambda gets least-privilege IAM: only the tables, indexes, SSM paths and S3 prefixes it needs.

---

## 11. Client screens

**Rider app** (iOS and Android; online only):
- **Existing screens, changed:**
  - Event details and My registration activity rows show the amount, a **Pay ₹X** button when `payable`, and payment status (Paid, Pending, Failed – retry, Refunded).
  - Home shows a *Payment due* card for open requests and unpaid open activities.
  - The tour context does not change.
- **New Foundation screens:** Payments (open requests and history for the tour context, plus an "all tours" view), Payment status (in progress, success, failed; polls the server), Receipt (order, amount, UTR, masked VPA, date, refunds).
- **Mock launcher:** a full-screen "Mock UPI app" with Success / Failure / Pending / Cancel / Timeout choices. It calls the dev-only simulate endpoint, so the backend emits a signed mock callback. It ships in both the Test and Production builds (O1) but is used only when the session's `provider = mock`, which the prod backend can never return.
- **iOS note:** iOS has no generic UPI intent chooser. Provider SDKs open specific UPI apps (with URL schemes declared in `Info.plist`). This is a selection criterion for the gateway; the Integration port hides it.

**Management app** (web-first, also mobile; online only, like Applicants):
- **New screens:**
  - Payments dashboard: totals collected, pending, failed, refunded and net; by event, activity and request; exceptions count.
  - Orders list (filters: status, purpose, event/activity, participant, date; search) and order detail (timeline, attempts, refunds, actions).
  - Standalone requests (create and cancel), offline payment entry, refund dialog, exceptions queue.
  - Reconciliation: settlements, bank uploads, bank lines and matching, bank formats.
  - Payment settings (switch, mode) and merchant account.
- **Existing screens, changed:**
  - The event definition editor gets a Payment section per activity (enable, amount, description, on-success status for applicant events; read-only once locked).
  - The tour setup screen gets the per-tour payments enable.
  - Applicants and event dashboards show a Paid badge and the payment status per participant, linking to the order.
  - Home and sidebar get a Payments tile (permission- and switch-gated).

---

## 12. Notifications and email receipts

- **New notification rules** (seeded by `scripts/seed_notification_rules.py`):
  - Rider: `PAYMENT_SUCCEEDED`, `PAYMENT_FAILED`, `PAYMENT_REQUESTED`, `PAYMENT_DUE_REMINDER` (staff-triggered, like the existing reminders), `REFUND_PROCESSED`, `PAYMENT_REQUEST_CANCELLED`.
  - Management (`GROUP#ADMINISTRATOR`): `PAYMENT_EXCEPTION_RAISED`, `REFUND_FAILED`, `PAYMENT_REVERSED`, `BANK_UPLOAD_PROCESSED`.
- Notifications are sent after commit and never fail the payment operation (as today).
- **Email channel (separate backend plan):** a generic capability that `notification_service` uses as one more delivery channel per rule. Payments uses it for receipts and refund confirmations; tour registration and event lifecycle rules can opt in later.
  - Assumed Amazon SES in the stack region.
  - Configurable through `AppConfig` for different environments and use cases.
  - Configurable email sender address and reply-to address through `AppConfig`.
  - Enable/disable email notification feature through `AppConfig`-  to keep it optional feature.
  - Scope: domain identity and DKIM, a configuration set, bounce and complaint handling into a suppression list, templates, recipient address taken from the rider profile, a per-rule email switch, and retry through an asynchronous queue.
  - Until the Email plan is delivered, payments work without email; the receipt view in the app is always available.

---

## 13. Security, privacy and compliance

- No card data, so PCI DSS scope is minimal. UPI only. Only the masked VPA and UTR are stored; no bank account numbers apart from the masked merchant settlement account.
- **Callback API:**
  - signature verification before any parsing side effects, constant-time compare, timestamp and replay window
  - idempotency by provider event ID
  - strict body size limit and throttling
  - 2xx returned only after a durable write
  - an unknown provider path returns 404
  - optional source-IP allowlist if the provider publishes one
- Secrets only in SSM SecureString, read by the Integration module's Lambdas only. Merchant non-secret fields can be edited on screen; **credentials are never entered through the app** (O2). They are stored by an ADMINISTRATOR following [§13.1](#131-gateway-credentials-administrator-procedure).
- Client-supplied amount, participant or rider ID are never trusted. Order creation has an idempotency key and a per-rider rate limit.
- Logs contain IDs and normalised status only, never full VPA, signatures or secrets. Every mutation is audited in the order timeline and in CloudWatch.
- DPDP Act 2023: payment data is used only for the tour's payments, retained for 8 years and then expired by TTL or S3 lifecycle.

### 13.1 Gateway credentials: administrator procedure

P1 delivers a step-by-step guide for a **non-technical ADMINISTRATOR**, `docs/guides/payments-gateway-credentials.md`, with screenshots of the AWS Console. Outline:

1. **One-time access setup (done once by the technical owner).** A manually deployed stack, `cloudformation/payments-credentials-access.yaml` (same pattern as the existing access stacks), creates a per-environment policy that allows only these actions:
   - creating, overwriting and tagging parameters under `/<env>/payments/*`
   - listing parameter names
   - using the default `alias/aws/ssm` KMS key

   It is attached to the administrator's AWS sign-in. The administrator can write credentials but cannot read them back.
2. **Store a credential (AWS Console).**
   1. Sign in, and choose the region the platform runs in.
   2. Open **Systems Manager → Parameter Store → Create parameter**.
   3. Copy the exact **Name** from the guide's table (for example `/prod/payments/<provider>/api-key-secret`).
   4. Choose **Tier: Standard**, **Type: SecureString**, and **KMS key: alias/aws/ssm** (the default).
   5. Paste the value from the provider's dashboard.
   6. Add the tags `project`, `environment` and `feature=payments`.
   7. Select **Create parameter**.

   Repeat for each parameter in the guide's table: the API key ID, the API key secret and the callback-signing secret. The exact names are fixed in P1 per provider.
3. **Verify.** In the management app, **Payment settings** shows *Credentials configured ✓* for the active provider and mode. The backend checks only that the parameters exist and never reads them for display. A missing item is named so the administrator knows which one to add.
4. **Rotate or replace.** Open the parameter, choose **Edit**, and paste the new value; no redeploy is needed. The backend picks it up within 5 minutes. For the callback secret, the guide uses a `callback-secret-previous` parameter, so callbacks signed with the old secret are still accepted until the change is complete in the provider dashboard.
5. **Rules shown prominently in the guide:**
   - never use type *String*
   - never send secrets by email or chat, or put them in AppConfig or the app
   - prod credentials go only into the prod account
   - remove old values after rotation
6. **Mock (dev/test):** no administrator action. The mock callback-signing secret is created with a random value by a seed step in `make deploy-env` (`/<env>/payments/mock/callback-secret`, created only when it is missing).
7. **Alternative for technical operators:** the same steps with the AWS CLI (`aws ssm put-parameter --type SecureString …`), given as an appendix.

---

## 14. Operations and cost

- **CloudWatch alarms:**
  - callback signature failures and 5xx
  - poller backlog (number of `PENDING` older than 30 min)
  - `UNKNOWN` attempts
  - refund failures
  - settlement fetch failure
  - bank upload processor errors
- **Cost:** pay-per-request DynamoDB (3 new tables in total) and a handful of Lambdas. The scheduler runs every 5 minutes and returns early when nothing is pending; the settlement fetch runs once a day. Expected to stay within or near the free tier at the stated scale (about 100 riders per tour).
- **Tags:** every new resource carries the project, environment and `feature=payments` tags for cost allocation.

---

## 15. Delivery plans and documents

| # | Plan | Repo | Depends on |
|---|---|---|---|
| P1 | Payments backend: Foundation, Integration, mock Gateway, Event Engine changes, reconciliation, RBAC, infrastructure | tour-data-api | — |
| P2 | Email channel (SES, generic, notification integration) | tour-data-api | — (P1 uses it when available) |
| P3 | Rider app payments: Foundation, Integration, mock Gateway, changes to existing screens | tour-rider-app | P1 contracts |
| P4 | Management app payments: Foundation screens, changes to existing screens | tour-mgmt-app | P1 contracts |

**Suggested order:**
1. P1 APIs and the mock first (contract-first: `api-reference.md` is updated at the start of P1).
2. P3 and P4 in parallel.
3. P2 alongside whenever the email gateway is confirmed.
4. The real provider adapter is a later plan, delivered once the provider is chosen (Gateway module plus a small Integration registry entry).

**Requirement documents to create or update after approval:**
- tour-data-api: new `docs/requirements/payments.md` and `docs/requirements/email.md`. Updates to `events.md`, `tour-registration.md` and `notifications.md`.
- tour-rider-app: new `docs/requirements/payments.md`. Updates to `events-and-registration.md` and `tours-and-registration.md`.
- tour-mgmt-app: new `docs/requirements/payments.md`. Updates to `events-hotels-baggage.md`, `applicants-registration.md` and `core-and-roles.md`.
- Design docs (`data-model.md`, `rbac.md`, `api-reference.md`, `events.md`, `notifications.md`, project-structure guides) are updated within each plan.
- New guide in tour-data-api (P1): `docs/guides/payments-gateway-credentials.md` (administrator credential procedure, [§13.1](#131-gateway-credentials-administrator-procedure)). `docs/guides/project-structure.md` is updated for `PaymentsLayer` and `src/functions/payments/`.

---

## 16. Decisions on open points

| # | Point | Decision |
|---|---|---|
| O1 | Mock launcher and the store reviewer routed to dev | **Accepted:** the mock launcher is in both rider app builds and is active only when the backend session says `provider = mock`. Prod can never be `MOCK` (two guards). |
| O2 | Gateway credentials | **Accepted:** not entered through the app. An ADMINISTRATOR stores them in SSM SecureString using the step-by-step guide ([§13.1](#131-gateway-credentials-administrator-procedure)). The screen shows whether they are configured. |
| O3 | Backend code structure | **Accepted with a change:** `src/functions/payments/` for handlers, and a separate `PaymentsLayer` in `src/layers/payments/` (not inside common). Dependency is one-way (payments → common). |
| O3a | Package names inside `PaymentsLayer` | **Decided:** `foundation/`, `integration/`, `gateway/` (no prefix; already scoped by `src/layers/payments/`). A P1 unit test guards against name clashes with installed packages. |
| O4 | Callback endpoint | **Accepted:** separate HTTP API with no authorizer; provider signature required. |
| O5 | Tables | **Accepted:** `Payment-{tourId}` (15th tour table), plus `PaymentLookup` and `PaymentReconciliation` shared tables. |
| O6 | Archive guard | **Accepted:** archiving blocked while orders or refunds are not final. |
| O7 | Payment activity on a tour with payments off | **Accepted:** amount shown with "Pay at the organizer's desk"; staff record an offline payment. |
