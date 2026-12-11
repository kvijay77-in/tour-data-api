# Events and hotel logistics
_Last updated: 2026-12-11_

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
- **Dates and windows** (`event_schedule.py`): definitions carry `startDate`/`endDate` (required on create; older definitions are read without them). Occurrences carry `startDate`/`endDate` inside the event dates; `date`/`dateSeq` keep the start date, and older occurrences are read as one-day windows. Activity `opensOn`/`closesOn` (overridable per occurrence) are clipped to the occurrence dates. Starting an occurrence outside its dates returns `409 OCCURRENCE_OUTSIDE_WINDOW`; a record outside the activity window returns `409 ACTIVITY_WINDOW_CLOSED` (staff: record timestamp date; self-service: UTC today). Changing event dates fails with `409 OCCURRENCES_OUTSIDE_RANGE` when an open occurrence would fall outside them.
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

## Authorization

The backend permissions are `EVENT_MANAGE`, `EVENT_OCCURRENCE_MANAGE`, `EVENT_REGISTRATION_MANAGE`, `EVENT_SCAN`, `APPLICANT_MANAGE`, `SELF_CHECKIN`, and `HOTEL_ALLOC_MANAGE`. Staff records and cancellations on `APPLICANT` events require `APPLICANT_MANAGE` instead of `EVENT_SCAN`. `SELF_CHECKIN` is Rider API only; the permission-to-group mapping and assignment checks are defined in [RBAC](rbac.md) and enforced in `src/layers/common/rbac.py`.

## Related contracts

- API methods, request fields, responses, validation, and errors: [API reference](api-reference.md#events) and [Hotels](api-reference.md#hotels)
- Shared and tour-specific table inventory: [Data model](data-model.md)
- Notification triggers for event completion and reminders: [Notifications](notifications.md)
- Event business requirements: [Events requirements](../requirements/events.md)
- Applicant events: [Tour registration](tour-registration.md)
