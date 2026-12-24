# Events and hotel logistics
_Last updated: 2026-12-24_

The backend event engine extends ride check-ins to non-ride tour activities. It is configuration-driven: event and activity labels, ordering, scan types, optional variants, prerequisites, and occurrence-specific adjustments are data rather than hard-coded workflow branches.

## Event hierarchy

```mermaid
flowchart TD
    E[Event definition<br/>activities embedded] --> O[Event occurrence<br/>dated instance]
    O --> L[Event activity records<br/>individual scans and outcomes]
```

An event definition is stored in `Event-{tourId}`. Its ordered activities are embedded in the definition item. A dated instance is stored separately in `EventOccurrence-{tourId}`. Individual activity records are stored in `EventActivityLogs-{tourId}`. Keeping definition and occurrence records separate allows their distinct authorization and lifecycle rules to be applied consistently.

## Configuration and behavior

- Event and activity definitions are editable as tour data. Initial event definitions are not required by the backend schema; event content is configured for a tour.
- Event definitions include `registrationEnabled` and `selfServiceAllowed`, both defaulting to `false`. With registration disabled, every rider on the tour except `EXITED`/`WITHDRAWN` is considered registered; when enabled, riders register while the occurrence is `PLANNED`.
- Self-service permission uses the **gate model** (`self_service_policy.activity_self_service_allowed`): any explicit `false` at the event, activity, occurrence or occurrence activity override level denies; staff-only effects (`SET_STATUS`, `ALLOCATE_RIDER_ID`) always deny; otherwise the activity value, or the event value when the activity value is unset, must be `true`. Occurrence and override values can only switch self-service off. An explicit `null` on any level leaves it unset or removes the existing value. Before this model, an occurrence `true` could override an activity `false`; such occurrences now deny self-service.
- **Dates and windows** (`event_schedule.py`): definitions carry `startDate`/`endDate` (required on create; older definitions are read without them). Occurrences carry `startDate`/`endDate` inside the event dates; `date` is the start date (and `dateSeq` starts with it on `REPEATING` events), and older occurrences are read as one-day windows. Activity `opensOn`/`closesOn` (overridable per occurrence) are clipped to the occurrence dates. Starting an occurrence outside its dates returns `409 OCCURRENCE_OUTSIDE_WINDOW`; a record outside the activity window returns `409 ACTIVITY_WINDOW_CLOSED` (staff: record timestamp date; self-service: UTC today). Changing the dates of a `REPEATING` event fails with `409 OCCURRENCES_OUTSIDE_RANGE` when an open occurrence would fall outside them; a `SINGLE` event moves its occurrence instead (see [Single events](#single-events)).
- **Participant scope**: `participantScope` is `TOUR_RIDER` (default) or `APPLICANT`. `APPLICANT` events take their participants from `TourApplicant-{tourId}`, store the pre-registration ID in the records' `riderId` attribute and `participantType` on each record, and are described in [Tour registration](tour-registration.md).
- **Activity effects and inputs** (`event_effects.py`): `effect` defaults to `NONE`. `CAPTURE_INPUT` and `inputFields` (`TEXT`, `SELECT`, `MULTI_SELECT`, `BOOLEAN`, `PARTICIPANT_REF`) are allowed in both scopes; inputs are validated and stored on the record as `inputs`. Occurrence overrides may disable option values (`disabledInputOptions`). `SET_STATUS` and `CAPTURE_INPUT` activities are repeatable (latest wins). Records with an applicant effect, `statusAfter` or `allocatedRiderId` cannot be cancelled (`409 EFFECT_RECORD_NOT_CANCELLABLE`).
- Scan types are configured through `AppConfig` `ID_CODE_TYPE` values. Event-level defaults may be narrowed by each activity's `allowedTypeCodes`.
- Occurrences support `selfServiceAllowed` plus per-activity overrides for enabled state, self-service, allowed type codes, skip state, and an explanatory note.
- Activity records preserve the event/activity identity and scan-time details for history. Sequence, prerequisite, assignment, and allowed-type rules are enforced by the backend.
- Rider self-records use method `SELF_SERVICE`, derive rider identity from the Rider API login, omit `typeCode`, and reuse shared record validation/cancellation logic. Registration blocks staff and rider activity recording when enabled and the rider is unregistered.
- `EventRegistration-{tourId}` stores occurrence/rider registrations with timestamp, actor, and `RIDER`/`STAFF` source. It is provisioned, archived, and deleted with the tour.
- Event activity records use the existing rider personal-code/ID-code lookup model; a separate baggage identity is not introduced.
- Hotel master records are in `Hotel-{tourId}`. `RoomAllocation-{tourId}` stores one rider allocation per stay date, including room-sharing information.
- Hotel allocation CSV files are uploaded through a presigned S3 URL and processed asynchronously. The processor validates the entire file before applying changes; invalid files are rejected without partial allocation writes. Clients can check processing state through the upload-status API.
- Baggage custody is distinct from rider tour participation. `ACTIVE`, `RETAINED`, and `WITH_RIDER` communicate whether baggage remains with organizers; baggage scans for baggage no longer in organizer custody are rejected.

The `/v1/tours/{tourId}/events/bootstrap` endpoint supplies event-related data for client startup. This is a data-loading API and does not describe an offline capability in either client app. It returns occurrences whose `endDate` is today or later, with each activity's effective window (`opensOn`, `closesOn`, `windowOpen`). A rider with no `TourRider` row (an applicant) receives only `APPLICANT` events and no baggage or hotel data.

When an `APPLICANT` occurrence starts, completes or is cancelled, `TourMaster.registrationOpen` and `registrationEventId` are recomputed; `GET /v1/tours/registration-open` lists tours in `OPEN` status that are open for registration.

## Single events

A `SINGLE` event has one non-cancelled occurrence on the event dates. Its key is `dateSeq` `SINGLE#<seq>` (`occurrenceId` `EVT-X#SINGLE#<seq>`): the dates move with the event, and records, registrations and payment orders refer to the key, so the key holds no date.

```mermaid
flowchart TD
    U[PUT event, SINGLE:<br/>dates or type change] --> T{became SINGLE with<br/>occurrences that block it?}
    T -- yes --> E1[409 EVENT_TYPE_LOCKED]
    T -- no --> S{start date changes?}
    S -- yes --> L{registration or<br/>activity entry?}
    L -- yes --> E2[409 START_DATE_LOCKED]
    L -- no --> W
    S -- no --> W[one transaction: event and<br/>planned or active occurrence]
```

The lock queries each occurrence by `occurrenceId`: registrations first (`Limit` 1), then activity records filtered on `cancelledAt`, read until the first match. Applications always write a record, so `TourApplicant` is not read. Creating the occurrence reads the event's occurrences first; two concurrent creates with different `seq` values are not prevented. Request rules and messages are in the [API reference](api-reference.md#single-events).

## Payment activities

An activity with `payment.enabled` is completed by paying ([requirements](../requirements/payments.md), field rules in the [API reference](api-reference.md#payment-activities)). The common layer holds only the payment **data** and rules (`event_payments.py`); it never imports the payments layer.

- **Definition:** allowed with effect `NONE` or `CAPTURE_INPUT`, without required inputs, variant options or per-option prices, because paying collects none of them. `onSuccessStatus` (applicant events) is never `REGISTERED` (needs a Rider ID) or `WITHDRAWN` (its own decision).
- **Gate model:** enabling payment stores the activity's `selfServiceAllowed = true`. An explicit `false` on the event, occurrence or override still pauses it. The event flag defaults to `false`, so set it to `true` on events with payments.
- **Lock:** per activity. The first order of an activity adds it to `paymentLockedActivityIds` (and sets `paymentLockedAt` once). Its `payment` block then cannot change and it cannot be removed; other activities stay editable. The definition update is written only if the lock list is still the one it read, so a concurrent order is never overwritten. Occurrence overrides never carry payment fields.
- **Pending entry:** a payment order writes a `PAYMENT_PENDING` record with it, and the success turns that record into `COMPLETED`. Pending entries count only for the start date lock; `occurrence_records` leaves them out. See [pending payment entries](api-reference.md#pending-payment-entries).
- **Records:** riders cannot complete it without paying (`PAYMENT_REQUIRED`) but may opt out when allowed; staff use an offline payment instead of the record action (`USE_OFFLINE_PAYMENT`). It is never repeatable.
- **Cancel:** a record with `paymentOrderId` cannot be cancelled by staff or riders.
- **Bootstrap:** each occurrence's entry for the activity adds `payment: { amountPaise, description }`.
- **Dashboards and progress:** records show `method` `PAYMENT` (offline `MANUAL`), `paymentOrderId` and possibly `lateCompletion`; counts are unchanged.

```mermaid
flowchart TD
    B[Bootstrap: activity has payment] --> S{Payments on for<br/>the platform and tour?}
    S -- no --> DESK[Show amount:<br/>pay at the organizer's desk]
    S -- yes --> C{selfServiceAllowed, windowOpen,<br/>eligible, not yet recorded?}
    C -- no --> HIDE[No Pay action]
    C -- yes --> O{Order in payments/me}
    O -- PAID or IN_PROGRESS --> STATUS[Show payment status]
    O -- none or OPEN --> PAY[Show Pay]
    PAY --> CHECK[Server repeats every check<br/>when the order is created]
```

### Interface for the payments layer

| Function (`event_engine`) | Used for |
|---|---|
| `check_self_record_eligibility` | Before an order: the rider self-record checks (occurrence, window, gate, registration or applicant status, prerequisites, sequence, duplicates) with no writes. Returns the context or the same error a self-record returns |
| `check_staff_payment_eligibility` | Offline payment: the staff record checks (activity enabled, occurrence `ACTIVE`, registration or applicant status, prerequisites, sequence, duplicates) with no window, no self-service gate and no writes |
| `build_payment_pending_item` | Transaction item of the pending entry written with a new order |
| `load_payment_record_context` | After the money is taken: loads the activity and participant with no checks |
| `build_payment_completion_items` | Returns the transaction items (record, and the applicant status change when the transition is still allowed), the notifications to send after commit, `status_not_applied`, or the record that already completes the activity |

## Authorization

The backend permissions are `EVENT_MANAGE`, `EVENT_OCCURRENCE_MANAGE`, `EVENT_REGISTRATION_MANAGE`, `EVENT_SCAN`, `APPLICANT_MANAGE`, `SELF_CHECKIN`, and `HOTEL_ALLOC_MANAGE`. Staff records and cancellations on `APPLICANT` events require `APPLICANT_MANAGE` instead of `EVENT_SCAN`. `SELF_CHECKIN` is Rider API only; the permission-to-group mapping and assignment checks are defined in [RBAC](rbac.md) and enforced in `src/layers/common/rbac.py`.

## Related contracts

- API methods, request fields, responses, validation, and errors: [API reference](api-reference.md#events) and [Hotels](api-reference.md#hotels)
- Shared and tour-specific table inventory: [Data model](data-model.md)
- Notification triggers for event completion and reminders: [Notifications](notifications.md)
- Event business requirements: [Events requirements](../requirements/events.md)
- Applicant events: [Tour registration](tour-registration.md)
