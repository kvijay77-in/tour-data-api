# Events and hotel logistics requirements
_Last updated: 2026-12-24_

This document is the source of truth for backend requirements for non-ride event activities, baggage handling, and hotel allocations.

## Event activities

- The backend must support configurable events, dated occurrences, ordered activities, and activity records without requiring code changes for new event or activity names and sequences.
- The initial use cases are tour-day registration, baggage loading/unloading and the pre-tour [registration workflow](tour-registration.md).
- Each activity must be able to declare whether it is enabled, mandatory, sequence constrained, eligible for opt-out, and restricted to assigned users. It may define the accepted configured ID-code types and any variant choices or prerequisites.
- Organizers must be able to adjust applicable activity settings for an individual occurrence without changing the shared event definition.
- Event scans must resolve to the existing rider identity using configured ID-code types; the backend must not introduce a separate baggage ID or allocation identity.
- Event definition, occurrence, and scan operations must be independently authorized. See the authoritative [RBAC design](../design/rbac.md).
- Event definitions support `registrationEnabled` and `selfServiceAllowed`, both defaulting to `false`.
- Self-service follows a **gate model**: an activity allows self-service in an occurrence only when no level (event, activity, occurrence, occurrence activity override) is explicitly `false`, the activity effect is not staff-only, and the activity value — or the event value when the activity value is unset — is `true`. Occurrence and override values can switch self-service off but never on. `selfServiceAllowed` may be `null` at any level to leave it unset.
- Event definitions require `startDate` and `endDate` (definitions created earlier are accepted without them). Occurrences require `startDate` and `endDate` (multi-day) inside the event dates; `date` remains the occurrence start date.
- Activities may define a window (`opensOn`/`closesOn`) inside the event dates; an occurrence activity override may change it. The effective window is clipped to the occurrence dates.
- A `SINGLE` event has at most one occurrence that is not cancelled, and it always has the event dates; a cancelled one can be replaced. Changing the event dates moves a planned or active occurrence and leaves completed and cancelled ones. Activity windows may be narrower but stay inside the event dates.
- The start date of a `SINGLE` event cannot change once any of its occurrences has a registration or a non-cancelled activity record, pending payments included. The end date can.
- An occurrence ID of a `SINGLE` event carries no date.
- Organizers start and end occurrences manually. The backend rejects starting an occurrence outside its dates, and records outside the activity window (staff records use the record timestamp date; rider self-service uses the current UTC date).
- Events have a `participantScope`: `TOUR_RIDER` (default, the tour's riders) or `APPLICANT` (riders applying for the tour; see [Tour registration requirements](tour-registration.md)). `APPLICANT` events use no ID types, QR codes or event registration, and run only on a provisioned `OPEN` tour.
- Activities may declare an `effect` (default `NONE`). `CAPTURE_INPUT` with `inputFields` is allowed in both scopes; `CREATE_PARTICIPANT`, `SET_STATUS`, `WITHDRAW_PARTICIPANT` and `ALLOCATE_RIDER_ID` only on `APPLICANT` events. `SET_STATUS` and `ALLOCATE_RIDER_ID` are always staff-only. A record with an effect is written atomically with the participant change, and records that changed a participant cannot be cancelled.
- With registration enabled, riders register for a PLANNED occurrence and staff/rider recording is blocked for unregistered riders. With registration disabled, on-tour riders except `EXITED`/`WITHDRAWN` count as registered.
- Rider registration and self-record APIs derive identity from the signed-in Rider API caller. Self-records omit QR/type-code data and reuse shared sequence, prerequisite, opt-out, variant, duplicate, and cancel rules.

## Payment activities

See [Payments requirements](payments.md) for the full rules.

- An activity on a `TOUR_RIDER` or `APPLICANT` event may require a payment: a fixed amount, a description and, on applicant events, an optional status to set on success. Payment is allowed on activities with no effect or with `CAPTURE_INPUT` (no per-option prices, required inputs or variant options, because paying collects none); each priced add-on is its own activity. The success status is never `REGISTERED` or `WITHDRAWN`.
- A payment-enabled activity is self-service; an explicit `false` on the event, occurrence or occurrence override still pauses it. The amount and the enablement of an activity are locked once its first payment order exists, and occurrence overrides cannot change them.
- Creating a payment order writes a pending activity record, which does not count as done. A successful payment turns it into the completion record with method `PAYMENT`, and on applicant events makes the status change, in one transaction. Existing sequence and prerequisite rules then enable the next activities. A success after the activity window closed is accepted and flagged.
- Riders cannot self-complete a payment activity (`409 PAYMENT_REQUIRED`); opt-out stays available when allowed. Staff cannot use the normal record action on it (`409 USE_OFFLINE_PAYMENT`); they record an offline payment, which is always allowed. Records created by a payment cannot be cancelled (`409 PAYMENT_RECORD_NOT_CANCELLABLE`).
- Event dashboards and rider progress show the `PAYMENT` method; summary counts are unchanged. Pending payments are listed separately, only for `PAYMENT_VIEW`.

## Baggage custody

- Rider participation status and baggage custody status are separate lifecycles.
- Baggage is either in normal organizer custody (`ACTIVE`), retained by organizers after a rider exits (`RETAINED`), or returned to the rider (`WITH_RIDER`).
- Exiting a rider requires an explicit baggage disposition. Once baggage is `WITH_RIDER`, subsequent baggage scans are rejected.
- Retained baggage may be processed through the normal unloading flow and then marked as returned.

## Hotels and room allocation

- Hotel records are tour-specific. Room allocations are recorded per rider and stay date.
- The model must support twin and triple room sharing, with reciprocal sharing records and room-capacity validation.
- Organizers may create or adjust a single-night allocation manually or upload a CSV.
- A CSV upload must be retained for audit, validated as a complete batch, and applied only when all rows pass validation. A rejected upload must not leave partial allocation changes.
- Upload status and row-level validation errors must be available to the client.

See [Events and hotel logistics design](../design/events.md) for the data flow and [API reference](../design/api-reference.md) for the endpoint contracts.
