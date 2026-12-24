# Data model
_Last updated: 2026-12-24_

## Table strategy

The backend uses two DynamoDB scopes:

- **Shared tables** are created and managed by the deployed SAM stack. They hold data shared across tours.
- **Tour-specific tables** are created at runtime for each tour using the naming pattern `{stack}-{TableType}-{tourId}`. This keeps operational data isolated by tour.

Tour provisioning creates or repairs the complete set of **15** tour-specific table types. The table inventory is defined by `TOUR_TABLE_TYPES` in `src/layers/common/models.py` and the provisioning specifications in `src/layers/common/tour_provisioning.py`.

## Shared tables

| Table | Key | Purpose |
|---|---|---|
| `RiderProfile` | `profileId` | Tour-independent rider identity and profile attributes |
| `RiderTours` | `profileId` + `tourId`; GSI `TourStatusIndex` on `tourId` + `status` | Rider participation lifecycle for each tour, written by the [tour registration](tour-registration.md) workflow: `status` (applicant status), `preRegistrationId`, `riderId` (once allocated), milestone dates `appliedOn`, `confirmedOn`, `tourFeePaidOn`, `registeredOn`, `withdrawnOn` |
| `RiderCognitoUser` | `cognitoUserName` | Maps a rider Cognito identity to a profile |
| `TourMaster` | `tourId`; GSI `StatusIndex` on `status` | Tour registry and lifecycle. `status`: `PLANNING`, `PROVISIONING`, `OPEN`, `ACTIVE`, `COMPLETED`, `ARCHIVED` or `CANCELLED`. Registration fields: `registrationOpen`, `registrationEventId` (maintained by `APPLICANT` occurrence start/complete/cancel), ID counters `preRegistrationSeq`, `riderSeq`, and the locked ID format `idSequenceConfig` / `idSequenceLockedAt`. Payments: `paymentsEnabled` (`false` when absent) |
| `AppConfig` | `configType` + `configId` | Shared application, ID-code, ID-sequence (`ID_SEQUENCE`), artifact, hotel-upload, notification, profile, and payment configuration (`PAYMENT/SETTINGS`, `PAYMENT/MERCHANT`, `BANK_CSV_FORMAT/<formatId>`) |
| `NotificationRule` | `ruleId` | Notification rules and message templates |
| `RiderNotification` | `audience` + `sk` | Rider notification inbox and read state |
| `MgmtNotification` | `audience` + `sk` | Management notification inbox and read state |
| `RiderPushDevice` | `profileId` + `token` | Rider push-device registrations |
| `MgmtPushDevice` | `cognitoSub` + `token` | Management push-device registrations and group fan-out data |

The shared table resources and their indexes, billing mode, streams, TTL settings, encryption, and tags are defined in `template.yaml`.

The payments nested stack (`stacks/payments/template.yaml`) owns two more shared tables and a private bucket:

| Resource | Key | Purpose |
|---|---|---|
| `PaymentLookup` | `refKey`; sparse GSI `PendingIndex` (`pendingShard`, `nextCheckAt`); TTL `expiresAt` | Gateway reference lookups, poller work items, successes waiting for a settlement, replay guards, idempotency, rate limits, job locks, mock gateway state |
| `PaymentReconciliation` | `pk` + `sk`; GSI `TypeStatusIndex` (`gsi1pk`, `gsi1sk`); TTL `expiresAt` | Settlements, bank uploads, lines and import hashes, offline bank transfers and outside refunds waiting for a statement line (`EXPECTED#`), exceptions; survives tour archive |
| `<stack>-payments-data-<account>` (S3) | `bank-uploads/`, `settlement-reports/` | Bank statements and settlement reports; private, encrypted, objects expire after 8 years (2922 days) |

## Tour-specific tables

| Table type | Purpose |
|---|---|
| `TourRider` | Rider enrollment and tour-specific rider state; GSI `ProfileIdIndex`. Rows created by Rider ID allocation also store `preRegistrationId` |
| `Ride` | Ride schedules, stages, and ride state |
| `CheckIn` | Ride check-in records |
| `User` | Tour-scoped staff assignments |
| `Notification` | Tour-scoped notification inbox |
| `NotificationArchive` | Archived tour-scoped notification records |
| `Artifacts` | Metadata for tour and ride files stored in S3 |
| `Event` | Event definitions, including embedded activity definitions |
| `EventOccurrence` | Dated event instances and occurrence-level overrides; partition key `eventId`, sort key `dateSeq` (`<startDate>#<seq>`, or `SINGLE#<seq>` for `SINGLE` events) |
| `EventActivityLogs` | Event activity scan and completion records, and pending payment entries (`outcome` `PAYMENT_PENDING`) |
| `EventRegistration` | Occurrence/rider registrations; partition key `occurrenceId`, sort key `riderId`, GSI `RiderIdIndex` |
| `Hotel` | Tour hotel records |
| `RoomAllocation` | One rider's room allocation for one stay date |
| `TourApplicant` | Tour registration applicants; partition key `preRegistrationId`, GSIs `ProfileIdIndex` (`profileId`) and `StatusIndex` (`status` + `appliedAt`). Holds `status`, `statusHistory` (last 50), milestone timestamps, `riderId` once allocated, and `activityInputs` (latest input snapshot per activity) |
| `Payment` | Payment orders, attempts, refunds, reversals and timeline; partition key `orderId`, sort key `sk`; sparse GSIs `ParticipantIndex`, `StatusIndex`, `ActivityIndex`. See [Payment data](#payment-data) |

The stack name and tour ID are part of each physical table name. The tour-specific partition keys do not need a redundant tour ID because each table belongs to one tour. For `APPLICANT` events, `EventActivityLogs` keeps the attribute name `riderId` but stores the pre-registration ID; each record stores `participantType` (`APPLICANT` or `TOUR_RIDER`), and effect records add `statusBefore`, `statusAfter`, `decision`, `allocatedRiderId` and `inputs`. Event, notification, artifact, and profile-specific details are documented in their respective [design pages](events.md), [notifications](notifications.md), [artifacts](artifacts.md), and [rider profile schema](rider-profile-schema.md).

## Payment data

The full key and attribute list is in the [Payments design](payments.md#data-model). Amounts are integers in paise; payment records are kept for 8 years.

```mermaid
erDiagram
    ORDER ||--o{ ATTEMPT : "orderId + ATTEMPT#"
    ORDER ||--o{ REFUND : "orderId + REFUND#"
    ORDER ||--o{ REVERSAL : "orderId + REVERSAL#"
    ORDER ||--|{ TIMELINE : "orderId + EVT#"
    ORDER ||--o| GUARD : "no second order"
    ATTEMPT ||--o{ REFUND : "refunded from"
    ORDER ||--o{ LOOKUP : "provider references"
    ORDER |o--o{ RECONCILIATION : "settlement lines and exceptions"
```

`ORDER`, `ATTEMPT`, `REFUND`, `REVERSAL`, `TIMELINE` and `GUARD` are items of `Payment-{tourId}`; `LOOKUP` and `RECONCILIATION` are the shared tables above.

Payments also adds fields to existing records: event activities may carry a `payment` block and the definition a `paymentLockedAt` and `paymentLockedActivityIds` (activities with an order, whose `payment` block can no longer change); activity records written by a payment have `method = PAYMENT` (offline payments `MANUAL`), `paymentOrderId` and possibly `lateCompletion`. The first order of an activity writes the lock; the completion bridge writes the record fields. A `GUARD` item holds `ownerOrderId` (one per participant and activity occurrence, or per participant of a request call), a cancelled request `cancelReason` and `cancelledBy`, a paid order `paidAttemptId`, a refunded one `refundSeq`, and a pending `ATTEMPT` holds the provider's `sessionPayload`. An offline `ATTEMPT` holds `offlineMethod`, `offlineReference` and `paidOn`. A `REFUND` holds `attemptId`, `mode`, `reason`, `requestedBy`, `reference`, `providerRefundRef`, `failureCode` and `sends` (provider requests made); a `REVERSAL` holds `attemptId`, `type`, `amountPaise` and `occurredAt`. A settled `ATTEMPT` or `REFUND` holds `settlementId` and `settlementStatus` (`SETTLED` or `AMOUNT_MISMATCH`).

## Provisioning and lifecycle

Tour status flows `PLANNING` → `PROVISIONING` → `OPEN` → `ACTIVE` → `COMPLETED` → `ARCHIVED`, and `CANCELLED` may be set at any point; transitions are not enforced. Provisioning returns the tour to `PLANNING`. Archiving a `CANCELLED` tour sets `ARCHIVED` and appends `CANCELLED TOUR` to `description`.

Tour tables are provisioned by `scripts/provision_tour.py` / `make provision-tour` or by the tour APIs. `PUT /v1/tours/{tourId}/provision` idempotently repairs a provisioned tour by creating missing table types, including `EventRegistration`, `TourApplicant` and `Payment`, without changing the tour record's `provisionedAt` value. Archiving is refused while a payment order is in progress or a refund is pending ([Tour archive](payments.md#tour-archive)). The `Payment` export is tagged `retention=payments-8y`, and a `PhotosBucket` lifecycle rule expires it after 8 years. The `Payment` table is exported even when the request sets `exportToS3=false`. Archive export and deletion iterate the same table inventory, one table at a time: the table is exported to S3, its key is saved in `TourMaster.archiveExportKeys`, and then it is deleted. A failed export stops the run and leaves the tour status unchanged, so the tour may be partly archived; running archive again skips tables that are already deleted or being deleted and keeps their saved keys. Provisioning and cleanup behavior is implemented in `src/layers/common/tour_provisioning.py`, `scripts/provision_tour.py`, and `scripts/cleanup_tour_tables.py`.

See the [API reference](api-reference.md#tours) for provisioning request semantics and the [deployment guide](../guides/deployment.md#after-deployment-provisioning-a-tour) for operator steps.
