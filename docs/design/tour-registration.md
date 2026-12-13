# Tour registration
_Last updated: 2026-12-13_

The tour registration workflow is an Event Engine event whose `participantScope` is `APPLICANT`. Its participants are **applicants** — rider profiles that applied for a tour — instead of tour riders. Activity **effects** move applicants through a fixed lifecycle. Requirements: [Tour registration requirements](../requirements/tour-registration.md).

## Applicant lifecycle

```mermaid
stateDiagram-v2
    [*] --> PRE_REGISTERED: CREATE_PARTICIPANT
    PRE_REGISTERED --> CONFIRMED
    PRE_REGISTERED --> WAIT_LISTED
    PRE_REGISTERED --> NOT_ACCEPTED
    WAIT_LISTED --> CONFIRMED
    WAIT_LISTED --> NOT_ACCEPTED
    NOT_ACCEPTED --> CONFIRMED
    CONFIRMED --> TOUR_FEE_PAID
    TOUR_FEE_PAID --> REGISTERED: ALLOCATE_RIDER_ID
    PRE_REGISTERED --> WITHDRAWN
    WAIT_LISTED --> WITHDRAWN
    NOT_ACCEPTED --> WITHDRAWN
    CONFIRMED --> WITHDRAWN
    TOUR_FEE_PAID --> WITHDRAWN
    REGISTERED --> [*]: TourRider lifecycle takes over
    WITHDRAWN --> [*]
```

- The transition table lives in `src/layers/common/applicant_service.py` (`TRANSITIONS`). Activities only choose a target; a target outside the table returns `409 INVALID_STATUS_TRANSITION`.
- After `REGISTERED`, the existing `TourRider` lifecycle (`REGISTERED → ACTIVE → EXITED/WITHDRAWN`) applies unchanged.
- The first time an applicant reaches `CONFIRMED`, `TOUR_FEE_PAID`, `REGISTERED` or `WITHDRAWN`, `confirmedAt`, `tourFeePaidAt`, `registeredAt` or `withdrawnAt` is set. `statusHistory` keeps the last 50 changes (status, time, actor, source, event, activity, record, decision).

## Identity links

```mermaid
flowchart LR
    RP[RiderProfile<br/>profileId] -- profileId+tourId --> RT[RiderTours<br/>status, preRegistrationId, riderId]
    RP -- ProfileIdIndex --> TA[TourApplicant-tourId<br/>PK preRegistrationId<br/>riderId once allocated]
    TA -- riderId --> TR[TourRider-tourId<br/>PK riderId<br/>preRegistrationId]
    TR -- ProfileIdIndex --> RP
```

- `TourApplicant-{tourId}` (tour table #14) is the tour-level applicant registry, shared by every `APPLICANT` event of the tour. It is not tied to one event.
- The shared `RiderTours` row mirrors the status, both IDs and the milestone dates (`appliedOn`, `confirmedOn`, `tourFeePaidOn`, `registeredOn`, `withdrawnOn`). It drives the rider's "my tours" view and the `TOUR#t#STATUS#s` / `TOUR#t#APPLICANTS` notification audiences.
- Event tables keep the attribute name `riderId`; for `APPLICANT` events it holds the pre-registration ID. Records store `participantType` (`APPLICANT` or `TOUR_RIDER`); `participantId` is returned in responses but not stored. The two ID prefixes must differ within a tour, so values never collide.

## Activity effects

| Effect | Scope | Self-service | Record behaviour |
|---|---|---|---|
| `NONE` (default) | Both | As configured | Unchanged |
| `CAPTURE_INPUT` | Both | As configured | `inputs` validated against `inputFields`. Repeatable; the latest snapshot is kept on `TourApplicant.activityInputs[activityId]` (APPLICANT scope). |
| `CREATE_PARTICIPANT` | APPLICANT | As configured | Issues the pre-registration ID; creates `TourApplicant` (`PRE_REGISTERED`) and `RiderTours`. One per event, lowest `sequenceNo`, no prerequisites. |
| `SET_STATUS` | APPLICANT | Never | `decision` picks a `decisionOptions` entry; its `targetStatus` is applied. Repeatable. |
| `WITHDRAW_PARTICIPANT` | APPLICANT | As configured | Status becomes `WITHDRAWN`. |
| `ALLOCATE_RIDER_ID` | APPLICANT | Never | Issues (or validates `manualRiderId`) a Rider ID, creates `TourRider` (`REGISTERED`, `preRegistrationId`, `qrCodeData` = the profile's `personalCode` when set) and sets the applicant to `REGISTERED`. |

- `eligibleStatuses` limits which applicant statuses may record an activity (default: all except `REGISTERED` and `WITHDRAWN`); otherwise `403 PARTICIPANT_STATUS_NOT_ELIGIBLE`. `CREATE_PARTICIPANT` needs no applicant.
- `PARTICIPANT_REF` inputs (roommate) must name another existing applicant whose status is in `refAllowedStatuses` (`422 PARTICIPANT_REF_NOT_ELIGIBLE`). Mutual references are flagged in the applicant list.
- Records whose activity has an applicant effect, or that changed a status or allocated a Rider ID, cannot be cancelled (`409 EFFECT_RECORD_NOT_CANCELLABLE`). Cancelling the latest `CAPTURE_INPUT` record of an applicant removes its input snapshot.

## Recording an applicant activity

`event_engine.record_activity` applies the shared checks (occurrence `ACTIVE`, activity window, self-service gate and staff-only guard) and hands `APPLICANT` events to `applicant_events.record_applicant_activity`, which:

1. requires the tour to be provisioned and `OPEN` (`409 TOUR_NOT_IN_REGISTRATION`);
2. accepts only staff `MANUAL` records without `typeCode`, or rider `SELF_SERVICE` records;
3. resolves the participant: the caller's applicant row (self-service), `participantId` (staff), or — for `CREATE_PARTICIPANT` — the caller's or the body's `profileId` (`409 ALREADY_APPLIED` when the profile already applied or is a tour rider);
4. checks eligibility, the transition, the inputs, the variant and the duplicate/prerequisite rules;
5. issues IDs (counters are advanced before the write; a number left unused by a failed write is skipped);
6. writes everything in **one `TransactWriteItems`** call:

```mermaid
sequenceDiagram
    participant C as Client
    participant L as Record Lambda
    participant TM as TourMaster
    participant D as DynamoDB transaction
    C->>L: POST records / self-records
    L->>TM: ADD preRegistrationSeq or riderSeq (first use locks the ID format)
    L->>D: Put EventActivityLogs (new record)
    L->>D: Put TourApplicant (new, or updatedAt unchanged)
    L->>D: Put RiderTours (new rows must not exist)
    L->>D: Put TourRider (allocation; riderId must not exist)
    D-->>L: committed or cancelled
    L-->>C: 201 record + participant, or 409 code
```

A cancelled transaction maps its failed condition to `DUPLICATE_ACTIVITY_RECORD`, `APPLICANT_STATUS_CHANGED` (concurrent update), `ALREADY_APPLIED` or `RIDER_ID_TAKEN`. Notifications are sent after the commit and never fail the record.

### Staff permission

The staff record and cancel handlers look up the event scope first: `APPLICANT` events require `APPLICANT_MANAGE` (ADMINISTRATOR, SUPER_USER) and skip tour-user activity assignment; `TOUR_RIDER` events keep `EVENT_SCAN`.

## Paying the tour fee

An activity with a `payment` block is completed by its payment, not by a rider or staff record. `onSuccessStatus` moves the applicant along the [lifecycle](#applicant-lifecycle) in the same transaction that marks the order paid.

```mermaid
sequenceDiagram
    autonumber
    participant App as Rider app
    participant P as Payments APIs
    participant GW as Gateway
    participant D as DynamoDB
    App->>P: create order (applicant is CONFIRMED)
    P->>GW: payment session
    GW-)P: signed callback, success
    P->>D: one transaction: attempt and order paid,<br/>activity record, applicant TOUR_FEE_PAID, RiderTours
    P-)App: REGISTRATION_STATUS_CHANGED
```

The money is kept even when the status can no longer change (for example the applicant withdrew meanwhile): the order is `PAID`, the record is written, the status stays and a `STATUS_NOT_APPLIED` exception is raised. See [Callbacks and completion](payments.md#callbacks-and-completion). A fee paid in cash or by bank transfer is recorded as an [offline payment](payments.md#offline-payments-and-requests), which moves the applicant on the same way.

## ID sequences

- `AppConfig` items `ID_SEQUENCE/DEFAULT` (both kinds required) and optional `ID_SEQUENCE/TOUR#<tourId>` (either kind). Each kind: `prefix` (1–4 `A–Z`), `startAt` ≥ 1, `maxValue` (≥ `startAt`, ≤ 999999), `padLength` 0–6. The resolved prefixes must differ.
- On the first issued ID the resolved format is copied to `TourMaster.idSequenceConfig` (`idSequenceLockedAt`) and used from then on. Admin writes to a locked tour's override return `409 ID_SEQUENCE_LOCKED`. The first lock also starts `riderSeq` after the highest Rider ID already in `TourRider`.
- `TourMaster.preRegistrationSeq` / `riderSeq` are advanced with an atomic `ADD`. Past `maxValue` the counter is rolled back and `409 ID_SEQUENCE_EXHAUSTED` is returned. Automatic Rider IDs skip IDs already taken (manual entries).
- `validate_rider_id` accepts any `^[A-Z]{1,4}[0-9]{1,6}$` ID (number ≥ 1); the exact format is checked only when an ID is issued.
- Implementation: `src/layers/common/id_sequence.py`.

## Dates, windows and discovery

- Applicant occurrences are usually long (weeks). Activity windows (`opensOn`/`closesOn`, overridable per occurrence) limit each step, e.g. the fee payment due date.
- When an `APPLICANT` occurrence starts, completes or is cancelled, `TourMaster.registrationOpen` and `registrationEventId` are recomputed from the tour's `ACTIVE` applicant occurrences. `GET /v1/tours/registration-open` (Rider API) lists provisioned `OPEN` tours with `registrationOpen = true`. Tour read APIs report `registrationOpen = false` for any other tour status, so moving or cancelling a tour closes registration without changing the stored flag.
- Rider bootstrap: a rider with no `TourRider` row receives only `APPLICANT` events. For applicant occurrences it adds `participant` (`preRegistrationId`, `status`, `statusLabel`, `riderId`, or `null`) and per activity `eligible`, `windowOpen`, `opensOn`, `closesOn` and, for option inputs, `enabledInputOptions`.

## Notifications

| Rule | Audience | Trigger |
|---|---|---|
| `APPLICANT_PRE_REGISTERED` | `PROFILE#{profileId}` | `CREATE_PARTICIPANT` |
| `APPLICANT_REVIEW_PENDING` | `GROUP#ADMINISTRATOR`, `GROUP#SUPER_USER` | `CREATE_PARTICIPANT` |
| `REGISTRATION_STATUS_CHANGED` (v2) | `PROFILE#{profileId}` | `SET_STATUS`, `WITHDRAW_PARTICIPANT` |
| `RIDER_ID_ALLOCATED` | `PROFILE#{profileId}` | `ALLOCATE_RIDER_ID` |
| `APPLICANT_ACTIVITY_OPEN` / `APPLICANT_ACTIVITY_REMINDER` | Eligible applicants (`PROFILE#` override) | `POST /v1/notifications/reminders` type `APPLICANT_ACTIVITY` |
| `APPLICANT_ADDON_SELECTED` (or any rule) | `PROFILE#{profileId}` | `notifyOnRecordRuleId` on the activity |

Context: `tourId`, `tourName`, `eventId`, `eventName`, `activityId`, `activityName`, `profileId`, `riderName`, `preRegistrationId`, `riderId`, `status`, `statusLabel`, `closesOn`. Rider taps open `TourRegistration` with `tourId`. See [Notifications](notifications.md).

## Personal-code administration

`GET /v1/admin/riders/profiles` and `PUT /v1/admin/riders/profile/{profileId}/personal-code` (`PERSONAL_CODE_MANAGE`, ADMINISTRATOR only) search profiles with a minimal projection and set or clear only `personalCode`. The code is normalized, checked against `^[A-Z0-9]{1,20}$` and the length of the enabled `SUBSTRING` `ID_CODE_FORMAT`, checked for uniqueness through `PersonalCodeIndex`, and written conditionally on the code read (`409 PROFILE_CHANGED`). `personalCodeUpdatedAt`/`personalCodeUpdatedBy` are recorded and an audit log line holds only IDs. See [Rider profile schema](rider-profile-schema.md).

## Related

- [Events design](events.md), [API reference](api-reference.md#tour-registration), [Data model](data-model.md), [RBAC](rbac.md)
- Simulator scenario `scripts/simulate/scenarios/tour_registration.yaml`; smoke test `scripts/smoke/tour_registration_smoke.py`
