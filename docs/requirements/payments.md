# Payments requirements
_Last updated: 2026-12-24_

This document is the source of truth for backend requirements for the Payment feature: online UPI payments by riders, offline payments recorded by staff, standalone payment requests, refunds and reconciliation. The approved end-to-end design is the [payments solution design](../misc/payments-solution-design.md) (HLD); the backend contracts will live in the payments design and the [API reference](../design/api-reference.md) once they are written.

## Scope

- UPI only, through the **Intent** flow. INR only. One merchant account per deployment.
- The gateway provider is not chosen yet. The backend is built against a provider-independent interface with a **mock** provider. Adding the real provider later must need only a new Gateway module and a registry entry.
- Not in scope: payment links, QR fallback, instalments within one activity, waivers, coupons, convenience fees, cards, net banking, wallets, AutoPay, other currencies, PDF receipts, GST invoices, a dispute-evidence workflow, a refund approval step, multiple merchants or split settlements, and SMS.

## Modules

- Payment code is organized as three modules: **Payment Foundation** (business logic, switch, APIs), **Payment Integration** (the provider-independent gateway interface, the provider registry and normalised models) and **Payment Gateway** (provider-specific code).
- Foundation must depend only on the Integration interface and its normalised models, never on a provider.
- Payment code depends on the common layer; the common layer must never depend on payment code.

## Modes, environments and the switch

- The gateway runs in one of three modes: `MOCK`, `SANDBOX` or `LIVE`. **dev** and **test** may use `MOCK` or `SANDBOX`. **prod** may use `LIVE` only.
- The allowed modes are fixed per environment at deploy time. Deploying prod with any other mode must fail, and the mock provider must refuse to load in prod.
- An ADMINISTRATOR can switch payments on or off for the platform, and choose the mode within the allowed modes, at runtime. Each tour also has its own payments enable, which defaults to off. Changes take effect within a minute, without a redeploy or an app release, and are audited.
- When payments are off for a tour, new online payments are rejected and the apps hide the rider payment UI. Gateway callbacks, status checks, refunds, reconciliation and **offline payments** keep working, so money already taken is never lost.
- An attempt always keeps the provider and mode it was created with. Callbacks and status checks for it use that provider, even after the mode changes.

## Activity payments

- Payment is configured per activity on `TOUR_RIDER` and `APPLICANT` events: enabled, a fixed amount, a description and, on applicant events only, an optional status to set on success.
- The amount must be at least ₹1 and at most a configured maximum. It can be changed until the first payment order for the activity exists; after that the amount and the enablement of that activity are locked (other activities of the event are not). Occurrence overrides cannot change payment settings.
- Payment can be set on activities without an effect or with `CAPTURE_INPUT` (inputs without per-option prices). Because paying collects no inputs or variant, a payment activity cannot have required inputs or variant options. Each priced add-on is its own activity. Optional activities may allow opt-out; an opted-out activity is not payable.
- A payment-enabled activity is self-service. An explicit `false` on the event, occurrence or occurrence override still pauses it (gate model).
- One payment is allowed per participant per activity per occurrence.
- Before an order is created, all existing self-record rules must pass: occurrence `ACTIVE`, activity window open, event registration, eligibility, prerequisites, sequence and duplicates.
- Creating an order for an activity, online or offline, writes a pending activity record with it, so every payment is traceable to the participant's activity before money moves. A pending record does not count as done. Standalone requests are not tied to events and have no activity record.
- Pending records are shown on event dashboards and rider progress only to users with `PAYMENT_VIEW`.
- A successful payment turns the pending record into the activity's completion record (method `PAYMENT`). The existing sequence and prerequisite rules then enable the next activities; there is no new auto-advance logic.
- On applicant events, a success may also change the applicant's status (for example `CONFIRMED` → `TOUR_FEE_PAID`). The status transition table is still enforced, and a payment can never set `REGISTERED` (that needs a Rider ID) or `WITHDRAWN`. When the status can no longer change, the payment and the activity record are kept, the status is left as it is, and an exception is raised for the organizers.
- The activity record, the order update and any status change must be written in one transaction.
- A success that arrives after the activity window closed is accepted and flagged as a late completion.
- Riders cannot mark a payment activity complete without paying. Staff cannot use the normal record action on it; they record an offline payment instead.
- Records created by a payment cannot be cancelled by riders or staff. A refund never undoes the activity record or the applicant status.

## Offline payments

- Staff can record a cash or bank-transfer payment for a participant, with a reference (UTR or receipt number) and a date. The amount is the fixed amount and cannot be edited.
- An offline payment completes the activity the same way as an online one. It is always allowed, even when payments are switched off.

## Standalone payment requests

- An organizer can request a payment from one or more tour riders or applicants, with a purpose, an amount, an expiry and notes. The amount is fixed once the request is created.
- Requests are allowed on `OPEN`, `ACTIVE` and `COMPLETED` tours. They have no effect on events.
- A request can be cancelled until it is paid. An expired request can no longer be paid online.

## Payment lifecycle

- Orders, attempts, refunds and reversals follow the state machines in the HLD (§4.2). Only one attempt per order may be in progress, so a rider cannot be charged twice by retrying.
- The server is the authority. Payment state changes only through a verified gateway callback, a gateway status query or a staff action. The app's result after the UPI app returns is only a hint.
- The amount always comes from the server: from the activity definition or from the request. Clients never send an amount for an activity payment.
- A success for an order that is already paid, expired or cancelled is accepted, because the money has been taken. The order is flagged as a duplicate or an overpayment and listed for an organizer refund. Duplicates are never refunded automatically.
- Every change is added to an append-only payment timeline with the actor.
- Order creation, callbacks, status-check results, refunds and bank-line matching must be safe to repeat (idempotent).

## Refunds, reversals and disputes

- An ADMINISTRATOR can refund all or part of a paid amount, with a mandatory reason, either through the gateway or as recorded outside it. There is no approval step.
- Offline payments can only be refunded outside the gateway. The total refunded can never exceed the amount paid.
- A failed gateway refund raises an exception and an alert and can be retried.
- Withdrawal from a tour does not refund anything.
- Bank auto-reversals and chargebacks or disputes reported by the gateway are tracked and raise alerts. A lost dispute or a reversal marks the order as reversed; the activity and the applicant status are not changed.

## Reconciliation

- Gateway callbacks are accepted on a public endpoint without user sign-in. Each callback must pass the provider's signature check before it has any effect (see `AGENTS.md`).
- A scheduled status check must find attempts and refunds whose callback did not arrive, with increasing intervals. An attempt still pending after the limit becomes `UNKNOWN` and is raised to the organizers. The schedule is configurable.
- A scheduled daily fetch of the gateway settlement report must match each payment and refund to a settlement line (settled, missing, amount mismatch, unknown to the platform) and keep the gross, fee, tax and net amounts. The mock provider must produce these reports too. The schedule is configurable.
- An ADMINISTRATOR can upload a bank statement CSV. It covers gateway settlements and direct bank transfers for offline payments.
  - The whole file is validated first; a file with invalid rows is rejected with row errors and nothing is applied.
  - Re-uploading the same file, or a line already imported, is detected and skipped.
  - The column mapping is configurable. A default mapping for the agreed simple format (date, transaction type, description, debit amount, credit amount) is created on deploy and never overwritten once edited. Administrators can add more formats.
  - Credits are matched automatically to settlements and offline bank transfers by reference and amount, otherwise suggested by amount and date for an organizer to confirm. Debits are matched to refunds made outside the gateway. Organizers can match, unmatch and ignore lines manually.
  - Reports show matched, unmatched, short and excess amounts per period, with a CSV export.
- One exceptions list collects every case that needs an organizer: unknown attempts, duplicates and overpayments, late completions, status changes that could not be applied, failed refunds, reversals and disputes, settlement mismatches and unmatched bank lines. Each case is resolved with an audited note.

## Merchant account and credentials

- An ADMINISTRATOR maintains the merchant account details (merchant ID, display name, payee VPA, masked settlement account, provider, contact) on a screen. The record is global (shared by all tours).
- Gateway credentials are never entered through the apps and never stored in `AppConfig` or returned by an API. They are kept in SSM Parameter Store SecureString parameters, which an ADMINISTRATOR creates by following a step-by-step guide written for a non-technical reader. The apps only show whether the credentials of the active provider are configured, naming any that are missing.
- The mock provider's signing secret is created automatically on deploy in dev and test.

## Access

| Permission | Who | Allows |
|---|---|---|
| `PAYMENT_VIEW` | ADMINISTRATOR, SUPER_USER | Payment dashboards, orders, timelines and exports |
| `PAYMENT_MANAGE` | ADMINISTRATOR | Requests, offline payments, settings, merchant, per-tour enable, exception resolution |
| `PAYMENT_REFUND` | ADMINISTRATOR | Refunds |
| `PAYMENT_RECONCILE` | ADMINISTRATOR | Settlements, bank uploads, bank formats and matching |
| `PAYMENT_SELF` | RIDER | Paying own activities and requests, and reading own payments only |

- Other management roles have no payment access. Each new Lambda function gets only the tables, indexes, parameters and S3 prefixes it needs.

## Data, privacy and retention

- Amounts are integers in paise. Timestamps are ISO 8601 UTC.
- Only a masked VPA and the UPI reference (UTR) are stored. No card data and no bank account numbers are stored, apart from the masked merchant settlement account.
- Logs carry IDs and normalised statuses only, never a full VPA, a signature or a secret.
- Payment records and bank statements are kept for 8 years and then expire.
- Tour payment data is archived with the tour. Archiving is blocked while any order or refund is not final (`409 PAYMENTS_NOT_SETTLED`). Reconciliation history survives the archive.
- Payment data is used only for the tour's payments (DPDP Act 2023).

## Notifications

- Riders are told when a payment succeeds or fails, when a payment is requested or a request is cancelled, and when a refund is processed. Staff can send a due-date reminder.
- Administrators are told about new exceptions, failed refunds, reversals and processed bank uploads.
- Payment receipts and refund confirmations are also sent by email once the [Email channel](email.md) is available. Payments must work without it.
- A notification failure never fails a payment operation.

## Operations and cost

- CloudWatch alarms cover callback signature failures and errors, the status-check backlog, unknown attempts, refund failures, settlement fetch failures and bank upload processing errors.
- Tables are pay-per-request; scheduled jobs return early when there is nothing to do. Every new resource carries the project, environment and `feature=payments` tags.

## Simulation

- The tour registration simulation scenario includes payments (fee and add-on payments, offline payments, requests, refunds, exceptions and mock settlements). The payment part runs only when the stack's gateway mode is `MOCK`.

See also [Events requirements](events.md), [Tour registration requirements](tour-registration.md) and [Notification requirements](notifications.md).
