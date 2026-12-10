# Tour Registration Workflow — Implementation Plan
_Last updated: 2026-12-10_

**Status:** The high-level proposal is approved. Implementation has not started.

**Scope:** `tour-data-api` (backend), `tour-mgmt-app` (Mgmt App), and `tour-rider-app` (Rider App).

**How to use this document:**
- Sections 1–3 give the full picture: the requirement, the approved decisions, and the shared concepts.
- Sections 4, 5 and 6 are the implementation plan for each repository. Each section covers only its own repository, including that repository's documentation and test updates.
- Section 7 gives the cross-repository delivery order.

> This file is a planning record in `docs/misc/`. Once the work is implemented, the current specification lives in each repository's `docs/requirements/` and `docs/design/`, as listed in the documentation tasks below.

---

## Contents
1. [Requirement](#1-requirement)
2. [Approved decisions, assumptions and resolved conflicts](#2-approved-decisions-assumptions-and-resolved-conflicts)
3. [Solution overview and shared concepts](#3-solution-overview-and-shared-concepts)
4. [tour-data-api implementation plan](#4-tour-data-api-implementation-plan)
5. [tour-mgmt-app implementation plan](#5-tour-mgmt-app-implementation-plan)
6. [tour-rider-app implementation plan](#6-tour-rider-app-implementation-plan)
7. [Cross-repository delivery order](#7-cross-repository-delivery-order)

---

## 1. Requirement

### 1.1 Goal
Add a workflow that lets a Rider using `tour-rider-app` (Rider App) see a tour and register to take part in it.
- The tour organizer defines the workflow as an **Event** in the Mgmt App's Event Engine. The workflow's steps are **Activities** in the Event Definition.
- Before the workflow can run, the organizer must define and provision the Tour and define the Event.

### 1.2 Workflow activities
1. **Pre-Registration**
   - The rider confirms interest in the tour. This is an intent, not a guaranteed place.
   - Rider status becomes `PRE_REGISTERED`.
   - A temporary **pre-registration ID** is issued. It gives control over the entire workflow.
2. **Confirm Participation**
   - The organizing team reviews each rider and decides whether to accept them.
   - Accepted → `CONFIRMED`, and the workflow continues.
   - Not accepted → `NOT_ACCEPTED`, and the workflow ends.
   - Wait-list → `WAIT_LISTED`. The rider can be accepted later if a `CONFIRMED` rider cancels.
   - Special case: a `NOT_ACCEPTED` rider can be moved to `CONFIRMED` if a place opens up because of external factors.
3. **Tour fee payment**
   - All `CONFIRMED` riders are told to pay the tour fee within a time period.
   - The platform has no payment feature yet. Organizers handle this manually in the Mgmt App and change the status from `CONFIRMED` to `TOUR_FEE_PAID` when payment succeeds.
4. **Add-on service payment(s)**
   - Organizers offer optional add-on services that may cost extra.
   - Once a rider opts in, they are told how to pay for the add-ons.
   - The rider status does not change; it stays `TOUR_FEE_PAID`.
   - Add-on choices must be captured for tracking and reconciliation. Payment capture itself belongs to the future Payment feature.
5. **Roommate selection**
   - A `TOUR_FEE_PAID` rider can state a roommate preference.
   - The roommate must be another `TOUR_FEE_PAID` rider, identified by pre-registration ID.
   - Organizers may offer "single occupancy" as an add-on, depending on room availability.
6. **Rider ID allocation**
   - The final step: organizers generate and allocate the tour Rider ID.
   - Status becomes `REGISTERED`, and the workflow ends.
   - The Rider ID is used throughout the tour's management processes and events.

### 1.3 Additional inputs
- The workflow runs over a long period. Each activity has its own start and end date, inside the workflow's start and end dates.
- **Payment feature (future):** riders will pay from the Rider App. Confirmed payments are stored for tracking and reconciliation, and some payments change status automatically (e.g. `CONFIRMED` → `TOUR_FEE_PAID`). This is out of scope here.

### 1.4 Architecture expectation
Implement the workflow with the **Event Engine**. Enhance the engine with generic, reusable capabilities rather than building something custom for this workflow alone.

### 1.5 Ideas raised by the requirement owner
- A "pre-tour" indicator on the Event definition (tour status < ACTIVE). Today events are only available to registered riders, by Rider ID.
- Events require a Rider ID, which does not exist yet during registration.
- Only `profileId` can be relied on. `personalCode` is not always generated.
- Pre-tour events must not use ID Types, because ID Types are tied to the personal-code QR code.
- The workflow needs new notification types.

### 1.6 Event Engine gaps to fix
1. Event definitions have no dates, and occurrences need mandatory start and end dates. Activities can be spread over several dates (e.g. tour registration).
2. There is no control panel to start or end an event, for example today's baggage loading or unloading occurrence.
3. *(Issue)* Self-service was allowed for an activity whose definition says no self-service.

### 1.7 Simulator
Extend `scripts/simulate/generate_data.py` (see `scripts/simulate/README.md`) to generate this workflow's data, and add a scenario for it.

### 1.8 Sample
`temp/tour-register-sample.json` is an incomplete sample registration event built with the current Event Engine. It shows the intent. Section 3.9 maps it to the new model.

### 1.9 Additional requirements added during review
- **Configurable ID formats.** The pre-registration ID and Rider ID prefixes (`P`, `R` today) and their sequence settings are configured in `AppConfig`. There is one default used by all tours, plus an optional override per tour, so organizers can use different IDs for different tours.
- **Personal Codes screen.** A new Mgmt App screen lets an organizer update `personalCode` on rider profiles. Only `ADMINISTRATOR` can see and use it. Backend APIs are added where missing.
- **Tests.** Test cases and test scripts are created for all three repositories as needed.
- **Web-first design.** Complex Mgmt App screens are web-first, with mobile as the fallback, following the existing pattern.

---

## 2. Approved decisions, assumptions and resolved conflicts

### 2.1 Decisions
| # | Topic | Decision |
|---|---|---|
| D1 | Applicant identity | Pre-registration ID per tour, default format `P1, P2, …`. It is the participant key for pre-tour events and is used for roommate selection. The profile can be linked to both the pre-registration ID and the Rider ID. |
| D2 | Self-service fix | **Any explicit `false` wins** (gate model). An occurrence or override can switch self-service off. It can never switch on an activity that the definition does not allow. |
| D3 | Add-ons | Capture opt-ins only. Payment amounts and reconciliation wait for the Payment feature. Tour-fee payment stays a manual status change by staff. |
| D4 | Start/end control | Manual quick Start/Complete/Cancel on Events Home. Occurrence and activity date windows are enforced by the backend. No scheduled automation. |
| D5 | ID formats | `AppConfig` `ID_SEQUENCE`: a `DEFAULT` item plus optional `TOUR#<tourId>` items. A tour's format is locked once its first ID is issued. |
| D6 | Personal codes | A new ADMINISTRATOR-only Mgmt App screen and backend APIs. |
| D7 | Mgmt App UI | Complex screens are web-first, with mobile as the fallback. |

### 2.2 Assumptions (confirmed)
- There is no tour capacity limit and no automatic promotion from the wait-list. Organizers promote riders manually.
- A roommate choice is a preference and does not need to be mutual. Mutual matches are highlighted. Organizers make the final room allocation in the existing hotel allocation feature.
- Applicant events run only while the tour status is `PLANNING` and the tour is provisioned (tour status < `ACTIVE`).
- Rider ID allocation warns when the profile has no `personalCode` and links to the Personal Codes screen.
- `WITHDRAWN` is terminal for an application in this release. A withdrawn rider cannot pre-register again for the same tour.

### 2.3 Resolved requirement conflicts (accepted)
1. **Rider App requirement.** `docs/requirements/tours-and-registration.md` says the registration screens must stay unmounted. That requirement is updated by this work.
2. **Mgmt App requirement.** `docs/requirements/events-hotels-baggage.md` says the event-level self-service setting was removed, but the backend and UI still use it. It is kept and documented as the base level of the gate model.
3. **Retired endpoint.** `POST /v1/tours/{tourId}/riders` writes a `PENDING-xxxx` placeholder rider. It is superseded by the applicant flow and retired.
4. **The sample event.** See section 3.9.
   - ACT-004 (add-ons) is a prerequisite of ACT-006, even though add-ons are optional. It becomes non-blocking.
   - ACT-006 has no self-service flag. The new staff-only rule blocks self-service on it.

### 2.4 Refinements made while writing the detailed plan
- **No GSI on `TourRider` for `preRegistrationId`.** The link from pre-registration ID to Rider ID is held on the `TourApplicant` row. The link back is a plain `preRegistrationId` attribute on `TourRider`. This avoids changing the indexes of existing `TourRider` tables.
- **The participant key keeps its name.** Event tables (`EventActivityLogs`, `EventRegistration`) keep the attribute name `riderId`. For `APPLICANT` events it holds the pre-registration ID. The two prefixes must differ within a tour, so values cannot collide, and existing keys and indexes need no migration. API responses also return `participantId` and `participantType`.
- **Notification rules.** The existing seeded but unused rule `REGISTRATION_STATUS_CHANGED` is reused as the applicant status-change rule. The proposed rules "fee payment due" and "window open" are generalized into two reminder rules for applicant activities (section 3.7).
- **Bulk actions run in the client.** The Mgmt App sends individual record calls with progress and a per-item result. No batch endpoint is added.
- **Personal-code uniqueness.** It is checked through `PersonalCodeIndex` before writing, the same as the existing profile update. The write is conditional on the code read earlier, which prevents lost updates. DynamoDB cannot enforce uniqueness on a GSI; given the admin-only usage, this check is enough.
- **Notification on record.** An optional activity field `notifyOnRecordRuleId` sends a configured rule when a record is made. It covers "rider is informed how to pay for add-ons" generically.

---

## 3. Solution overview and shared concepts

All three sections below depend on these concepts. **The backend is the authority:** the client apps display and act on what the backend returns.

### 3.1 Participant scope (the "pre-tour" indicator)
Event definitions get a new field: `participantScope`.

| Value | Participants | Participant key | Methods | Tour status | ID types / QR |
|---|---|---|---|---|---|
| `TOUR_RIDER` (default; all existing events) | `TourRider` rows | `riderId` (e.g. `R12`) | All current methods | Unchanged | Unchanged |
| `APPLICANT` | `TourApplicant` rows | `preRegistrationId` (e.g. `P7`) | `SELF_SERVICE`, staff `MANUAL` | `PLANNING` and provisioned | Not allowed (`allowedTypeCodes` and `defaultAllowedTypeCodes` must be empty) |

Further rules for `APPLICANT` events:
- `registrationEnabled` must be `false`. Every applicant is a participant.
- QR scanning, baggage, hotel and reconciliation features do not apply.

### 3.2 Applicant lifecycle

```mermaid
stateDiagram-v2
    [*] --> PRE_REGISTERED: CREATE_PARTICIPANT (rider self-service or staff)
    PRE_REGISTERED --> CONFIRMED: staff decision
    PRE_REGISTERED --> WAIT_LISTED: staff decision
    PRE_REGISTERED --> NOT_ACCEPTED: staff decision
    WAIT_LISTED --> CONFIRMED: staff decision
    WAIT_LISTED --> NOT_ACCEPTED: staff decision
    NOT_ACCEPTED --> CONFIRMED: staff decision (special case)
    CONFIRMED --> TOUR_FEE_PAID: staff marks fee paid
    TOUR_FEE_PAID --> REGISTERED: ALLOCATE_RIDER_ID (staff)
    PRE_REGISTERED --> WITHDRAWN: rider or staff
    CONFIRMED --> WITHDRAWN: rider or staff
    WAIT_LISTED --> WITHDRAWN: rider or staff
    NOT_ACCEPTED --> WITHDRAWN: rider or staff
    TOUR_FEE_PAID --> WITHDRAWN: rider or staff
    REGISTERED --> [*]: TourRider lifecycle takes over
    WITHDRAWN --> [*]
```

- **Transition table.** The transitions above are fixed in the backend in one module, `applicant_service.py`. Activity configuration chooses *which* transition an activity performs. It cannot create transitions outside this table.
- **Add-ons and roommate** do not change the status.
- **After `REGISTERED`,** the existing `TourRider` lifecycle (`REGISTERED → ACTIVE → EXITED/WITHDRAWN`) applies unchanged.

### 3.3 Identity links
```mermaid
flowchart LR
    RP[RiderProfile<br/>profileId] -- profileId+tourId --> RT[RiderTours shared<br/>status, preRegistrationId, riderId]
    RP -- ProfileIdIndex --> TA[TourApplicant-tourId<br/>PK preRegistrationId<br/>riderId once allocated]
    TA -- riderId --> TR[TourRider-tourId<br/>PK riderId<br/>preRegistrationId attribute]
    TR -- ProfileIdIndex --> RP
```
- **From a profile:** its tours, pre-registration IDs and Rider IDs come from `RiderTours`. Within a tour, they also come from `TourApplicant.ProfileIdIndex` and `TourRider.ProfileIdIndex`.
- **From a pre-registration ID:** the profile and the Rider ID are both on `TourApplicant`.
- **From a Rider ID:** the profile and the pre-registration ID are both on `TourRider`.

### 3.4 ID formats (`AppConfig` `ID_SEQUENCE`)
```json
{
  "configType": "ID_SEQUENCE",
  "configId": "DEFAULT",
  "config": {
    "PRE_REGISTRATION": { "prefix": "P", "startAt": 1, "maxValue": 999, "padLength": 0 },
    "RIDER":            { "prefix": "R", "startAt": 1, "maxValue": 999, "padLength": 0 }
  }
}
```
- `configId = TOUR#<tourId>` overrides the default for one tour. A tour item may set either ID kind or both; any kind it leaves out uses the default.
- **Field rules:**
  - `prefix`: 1–4 uppercase letters A–Z.
  - `startAt`: at least 1.
  - `maxValue`: at least `startAt` and at most 999999.
  - `padLength`: 0–6. `0` means no zero padding (`R7`); `3` means `R007`.
  - Within a tour's resolved config, the two prefixes must differ.
- **Locking.** When a tour issues its first ID, the resolved format is copied onto `TourMaster.idSequenceConfig`, and that copy is used from then on.
  - Changes to `DEFAULT` never change the format of a tour that has started issuing IDs.
  - A `TOUR#<tourId>` change after the copy is made is rejected with `409 ID_SEQUENCE_LOCKED`.
- **Counters.** `TourMaster.preRegistrationSeq` and `TourMaster.riderSeq` are incremented with an atomic `ADD`. If the next number would exceed `maxValue`, the counter is rolled back and the call returns `409 ID_SEQUENCE_EXHAUSTED`.
- **Manual Rider ID.** Staff may supply a Rider ID instead. It must match the tour's format and be within `maxValue`, and the write is conditional so it fails if the ID is taken (`409 RIDER_ID_TAKEN`). Automatic allocation skips IDs that are already taken.
- **Shared validator.** `validate_rider_id` (the shared path validator) is relaxed to `^[A-Z]{1,4}[0-9]{1,6}$`. The exact format is checked only when an ID is issued.

### 3.5 Activity effects, eligibility and inputs (generic)
New optional activity fields:

| Field | Purpose |
|---|---|
| `effect` | `NONE` (default), `CREATE_PARTICIPANT`, `SET_STATUS`, `WITHDRAW_PARTICIPANT`, `ALLOCATE_RIDER_ID` or `CAPTURE_INPUT` |
| `decisionOptions` | Only for `SET_STATUS`: `[{ "value": "ACCEPT", "label": "Accept", "targetStatus": "CONFIRMED" }, …]` |
| `eligibleStatuses` | Only for `APPLICANT` scope: the participant statuses that may record this activity. If not set, any status except `WITHDRAWN` and `REGISTERED` may record it. |
| `inputFields` | `[{ "key", "label", "type": "TEXT"\|"SELECT"\|"MULTI_SELECT"\|"BOOLEAN"\|"PARTICIPANT_REF", "required", "options": [{ "value", "label" }], "refAllowedStatuses": [...] , "maxLength" }]` |
| `opensOn` / `closesOn` | Activity window (ISO 8601 dates). Must fall inside the occurrence window. |
| `notifyOnRecordRuleId` | Optional notification rule sent to the participant when a record is made |

**Rules for each effect**

| Effect | Scope | Who can record | Record behaviour |
|---|---|---|---|
| `NONE` | Both | As today | As today |
| `CAPTURE_INPUT` | Both | Self-service or staff, as configured | `inputs` validated against `inputFields`. Latest snapshot stored on `TourApplicant.activityInputs` (APPLICANT scope). Can be recorded again; the latest record wins. |
| `CREATE_PARTICIPANT` | `APPLICANT` | Self-service or staff | Only one per event, and it must be the first activity. Issues the pre-registration ID, creates `TourApplicant` (`PRE_REGISTERED`) and `RiderTours`. `409 ALREADY_APPLIED` if the profile already applied. |
| `SET_STATUS` | `APPLICANT` | **Staff only** | Body `decision` must be one of `decisionOptions`. The transition must be in the table. Can be recorded again (latest decision wins; history kept). |
| `WITHDRAW_PARTICIPANT` | `APPLICANT` | Self-service or staff | Status becomes `WITHDRAWN` |
| `ALLOCATE_RIDER_ID` | `APPLICANT` | **Staff only** | Creates `TourRider` (`REGISTERED`), sets the applicant to `REGISTERED` with its `riderId`, and updates `RiderTours`. Optional `manualRiderId`. |

**Rules that apply to every effect**
- **Staff-only guard.** `SET_STATUS` and `ALLOCATE_RIDER_ID` are never self-service, whatever the self-service flags say (`403 STAFF_ONLY_ACTIVITY`).
- **Atomic writes.** A record with an effect is written in one `TransactWriteItems` call together with the participant changes. Counters are incremented beforehand; a counter number left unused by a failed transaction is simply skipped.
- **No cancelling.** Records with an effect (other than `NONE` or `CAPTURE_INPUT`) cannot be cancelled (`409 EFFECT_RECORD_NOT_CANCELLABLE`). A wrong decision is corrected with a new decision.
- **`PARTICIPANT_REF` fields** (roommate) must reference another existing applicant in the same tour, not the caller, whose status is in `refAllowedStatuses` (`422 PARTICIPANT_REF_NOT_ELIGIBLE`).
- **Disabling options per occurrence.** An occurrence activity override can switch off individual `SELECT` / `MULTI_SELECT` options with `disabledInputOptions: { "<fieldKey>": ["SINGLE_OCCUPANCY"] }`. For example, single occupancy can be switched off when no rooms are available.

### 3.6 Dates, windows and start/end control
- **Event definition dates.**
  - `startDate` and `endDate` (ISO 8601 dates) are required on create.
  - Existing definitions without dates still load and can be updated without dates. The Mgmt App asks for them on the next save.
- **Occurrence dates.**
  - `startDate` and `endDate` are required on create. Legacy `date` is still accepted on create and means start = end = `date`.
  - The `date` attribute and the `dateSeq` key stay equal to `startDate`, so no migration is needed. Occurrences that already exist are read as `endDate = date`.
  - The occurrence must fall inside the event's dates when the event has them.
- **Activity window.** Resolved in this order: override `opensOn`/`closesOn` → definition `opensOn`/`closesOn` → occurrence window.
- **What the backend enforces:**
  - Starting an occurrence: today (UTC, the same as rides) must be inside the occurrence window (`409 OCCURRENCE_OUTSIDE_WINDOW`).
  - Recording (staff and self-service): the occurrence is `ACTIVE` and today is inside the activity window (`409 ACTIVITY_WINDOW_CLOSED`).
  - Complete and Cancel work as they do today.
- **Lists:**
  - The occurrence list gains an `activeOn=<date>` filter, returning occurrences whose window covers that date.
  - Bootstrap returns `PLANNED` and `ACTIVE` occurrences whose `endDate` is today or later.
- **Quick controls.** The Mgmt App adds Start, Complete and Cancel to Events Home, using the existing occurrence APIs.

### 3.7 Self-service gate model
```
effective(activity, occurrence, override) =
    false  if any of event, activity, occurrence, override selfServiceAllowed is explicitly false
    false  if the activity effect is staff-only
    (activity.selfServiceAllowed if set else event.selfServiceAllowed) is true
```
- Occurrence and override values of `true` no longer enable anything; only `false` (switch off) or `null` (follow) have an effect. The backend accepts `true` for compatibility, and the Mgmt App stops offering it.
- **Behaviour change:** an occurrence that relied on overriding an activity's explicit `false` now denies self-service. This is the bug fix (section 1.6, item 3).

### 3.8 Notifications
| Rule | Category | Audience | Trigger |
|---|---|---|---|
| `APPLICANT_PRE_REGISTERED` (new) | PERSONAL | `PROFILE#{profileId}` | `CREATE_PARTICIPANT` |
| `APPLICANT_REVIEW_PENDING` (new) | SYSTEM | `GROUP#ADMINISTRATOR`, `GROUP#SUPER_USER` (Cognito groups; organizers may not be assigned to a PLANNING tour yet). The message names the tour. | `CREATE_PARTICIPANT` |
| `REGISTRATION_STATUS_CHANGED` (existing rule, re-seeded) | PERSONAL | `PROFILE#{profileId}` | Every `SET_STATUS` / `WITHDRAW_PARTICIPANT` transition. Context includes `{status}`, `{statusLabel}`, `{preRegistrationId}`. |
| `RIDER_ID_ALLOCATED` (new) | PERSONAL | `PROFILE#{profileId}` | `ALLOCATE_RIDER_ID` |
| `APPLICANT_ACTIVITY_OPEN` (new) | ANNOUNCEMENT | Eligible applicants (`PROFILE#` fan-out) | Staff reminder action. For example: "Roommate selection is open until {closesOn}". |
| `APPLICANT_ACTIVITY_REMINDER` (new) | ALERT | Eligible applicants with no record yet | Staff reminder action. For example: "Please pay the tour fee by {closesOn}", sent to `CONFIRMED` applicants. |
| `APPLICANT_ADDON_SELECTED` (new; used through `notifyOnRecordRuleId`) | PERSONAL | `PROFILE#{profileId}` | A record on an activity that has the rule configured. The template carries the organizer's payment instructions. |

Notification taps open the Rider App target `TourRegistration` with param `tourId`.

### 3.9 The sample event mapped to the new model (`temp/tour-register-sample.json`)
**Event-level changes**
- `participantScope: "APPLICANT"`.
- `registrationEnabled: false`.
- Add `startDate` and `endDate`.
- `defaultAllowedTypeCodes: []`, and each activity's `allowedTypeCodes: []`.
- `sequenceEnforced: false`, because eligibility is now driven by status rather than sequence.

**Activities**

| Activity | effect | eligibleStatuses | Self-service | Notes |
|---|---|---|---|---|
| ACT-001 PRE-REGISTER | `CREATE_PARTICIPANT` | — | `true` | Window = the pre-registration period |
| ACT-002 CONFIRM-PARTICIPATION | `SET_STATUS`: ACCEPT→CONFIRMED, WAITLIST→WAIT_LISTED, REJECT→NOT_ACCEPTED | PRE_REGISTERED, WAIT_LISTED, NOT_ACCEPTED | staff-only | Recording again allows NOT_ACCEPTED/WAIT_LISTED → CONFIRMED |
| ACT-003 TOUR-FEE-PAYMENT | `SET_STATUS`: PAID→TOUR_FEE_PAID | CONFIRMED | staff-only | `closesOn` = payment due date |
| ACT-004 ADD-ON SELECTION | `CAPTURE_INPUT`, `MULTI_SELECT` field `addons` (e.g. SINGLE_OCCUPANCY, …) | TOUR_FEE_PAID | `true` | Optional. Not a prerequisite of ACT-006. `notifyOnRecordRuleId: APPLICANT_ADDON_SELECTED`. |
| ACT-005 ROOMMATE | `CAPTURE_INPUT`, `PARTICIPANT_REF` field `roommate`, `refAllowedStatuses` = TOUR_FEE_PAID, REGISTERED | TOUR_FEE_PAID | `true` | New activity, from the requirement |
| ACT-006 WITHDRAW-REGISTRATION | `WITHDRAW_PARTICIPANT` | all except REGISTERED, WITHDRAWN | `true` | Optional |
| ACT-007 ALLOCATE-RIDER-ID | `ALLOCATE_RIDER_ID` | TOUR_FEE_PAID | staff-only | Final step |

---

## 4. tour-data-api implementation plan

> Repository: `/home/vijaydev/tour-data-api` (Python 3.11+, AWS SAM, DynamoDB, HTTP APIs, Cognito).
>
> Activate the virtual environment before any development work: `source .venv/bin/activate`. Run pylint/black as the repository requires, and run only targeted tests for each phase.

### 4.1 Phase B1 — Self-service gate fix
**Code**
- `src/layers/common/self_service_policy.py`: rewrite `activity_self_service_allowed()` to the gate model (section 3.7). Add `effect` awareness through a helper `is_staff_only_effect(activity)`, which is used here and in `event_engine.py`.
- `src/layers/common/event_engine.py`:
  - `_activity_self_service` (around line 244) passes the activity's effect.
  - `_bool_if_present` for activity `selfServiceAllowed` accepts `null` (clear) on create and update, consistent with occurrences and overrides.
- Bootstrap (`get_bootstrap`, around line 1885) needs no other change. It already calls the policy function.

**Tests**
- `tests/test_self_service_policy.py`: replace the precedence assertions at lines 52–64 with gate-model cases. Cover:
  - an explicit `false` at each level;
  - `true` at occurrence or override level with no effect;
  - an unset activity inheriting the event value;
  - a staff-only effect.
- `tests/test_self_service_routes.py`: a self-record on the baggage-style configuration (activity `false`, occurrence `true`) returns `403 SELF_SERVICE_NOT_ALLOWED`.

**Docs:** see section 4.12. Update `design/events.md`, `requirements/events.md`, and the `api-reference.md` events rows that state the precedence.

### 4.2 Phase B2 — Event dates, occurrence windows, activity windows, start guard
**Models** (`src/layers/common/models.py`)
- `EventDefinition` gets `startDate` and `endDate` (Optional, for legacy definitions).
- `EventOccurrence` gets `startDate` and `endDate`.
- `ActivityDefinition` gets `opensOn` and `closesOn`.
- `ActivityOverride` gets `opensOn`, `closesOn` and `disabledInputOptions`.

**Validation** (`validation.py`, `event_engine.py`)
- ISO date format.
- `startDate ≤ endDate`.
- The occurrence must fall inside the event dates.
- The activity window must fall inside the event dates; the override window must fall inside the occurrence window.

**Event create and update**
- `create_event_definition` (line 535) requires both dates.
- `update_event_definition` (line 610) accepts them. It also rejects date changes that would push existing non-closed occurrences outside the new range (`409 OCCURRENCES_OUTSIDE_RANGE`).

**Occurrences**
- `create_occurrence` (line 734):
  - Accepts `startDate` and `endDate`, or legacy `date`.
  - Sets `date` and `dateSeq` from `startDate`.
  - Rejects `endDate < startDate`.
- `update_occurrence` (line 795) accepts `endDate`, but not after the occurrence is closed. `startDate` cannot be changed because it is part of the key.
- `_transition_occurrence_status` / `start_occurrence` (lines 952–1047) add the window check (`OCCURRENCE_OUTSIDE_WINDOW`).

**Recording and lists**
- `record_activity` (line 1155): after the `ACTIVE` check, resolve the activity window (section 3.6). Return `ACTIVITY_WINDOW_CLOSED` when today is outside it. This applies to staff and self-service paths alike.
- `list_occurrences`:
  - New `activeOn` query parameter.
  - Implementation: a `StatusIndex` query for `PLANNED` and `ACTIVE`, filtered on the window. The volume per tour is small.
- `get_bootstrap`: include occurrences with `endDate ≥ today`, not only `date ≥ today`.
- Normalize legacy occurrences on read: `startDate = endDate = date` when they are missing.

**Tests** (`tests/test_event_engine_apis.py`)
- Date validation.
- Legacy `date` on create.
- Start outside and inside the window.
- Recording outside the activity window, for staff and self-service.
- Override windows.
- `activeOn` filter.
- Bootstrap with a multi-day occurrence.
- Legacy occurrence without `endDate`.

### 4.3 Phase B3 — Configurable ID sequences
**New module `src/layers/common/id_sequence.py`**
- `resolve_id_sequence_config(tour_id)`: the `TOUR#` item merged over `DEFAULT`, validated.
- `lock_tour_id_config(tour_id)`: copies the resolved format onto `TourMaster.idSequenceConfig` with a conditional update, only if it is not already set. On the first lock it also sets `riderSeq` from the highest numeric Rider ID already in `TourRider`. That is a key-only scan of one tour table, done once, and it keeps tours with script-seeded riders consistent.
- `next_id(tour_id, kind)`: atomic `ADD` on `preRegistrationSeq` / `riderSeq` (`ReturnValues=UPDATED_NEW`). Formats `prefix + zero-padded number`. Rolls back and raises `IdSequenceExhausted` when the number passes `maxValue`.
- `validate_id_format(value, kind_config)`: used for manual Rider IDs.

**Validation and seeding**
- `src/layers/common/validation.py`: `validate_rider_id` becomes the generic pattern `^[A-Z]{1,4}[0-9]{1,6}$`. Its error message is updated. All 12 callers are unchanged.
- `scripts/seed_app_config.py`: seed `ID_SEQUENCE/DEFAULT` with `P`/`R`, 1, 999 and padding 0. It must be idempotent and must not overwrite an existing item.

**Admin config API** (`src/functions/config/get_admin_config.py`, `put_admin_config.py`)
- Add `ID_SEQUENCE` to `_ALLOWED_TYPES`.
- On PUT:
  - Validate the structure (section 3.4).
  - Allow only `DEFAULT` or `TOUR#<existing tourId>` as `configId`.
  - Reject `TOUR#` changes once the tour is locked (`409 ID_SEQUENCE_LOCKED`).
  - `ID_SEQUENCE` writes require `TOUR_MANAGE` (ADMINISTRATOR).
- `GET /v1/config?configType=ID_SEQUENCE` stays readable for clients as it is today.

**Tours**
- `get_tour.py` adds `idSequenceConfig`, `idSequenceLocked`, `preRegistrationSeq` and `riderSeq` to the response. These are read-only fields.

**Tests**
- New `tests/test_id_sequence.py`:
  - the default and per-tour override, including a partial override;
  - padding;
  - `startAt`;
  - exhaustion and rollback;
  - lock and seeding from existing riders;
  - rejection of a locked override;
  - matching prefixes rejected;
  - manual ID format checks.
- `tests/test_validation.py`: the generic Rider ID pattern.
- `tests/test_admin_profile_config_api.py`: `ID_SEQUENCE` allowed-type validation.

### 4.4 Phase B4 — Applicant data model and service
**Provisioning** (`models.py`, `tour_provisioning.py`)
- Add `TourApplicant` to `TOUR_TABLE_TYPES` (#14) and `TOUR_TABLE_DEFINITIONS`:
  - PK `preRegistrationId`;
  - GSI `ProfileIdIndex` (`profileId`);
  - GSI `StatusIndex` (`status`, `appliedAt`);
  - PAY_PER_REQUEST, SSE, and the standard tags.
- Existing tours get the table through `PUT /v1/tours/{tourId}/provision`. Archive and cleanup iterate `TOUR_TABLE_TYPES`, so they pick it up automatically.
- Also check `scripts/provision_tour.py` and `scripts/cleanup_tour_tables.py`.

**`TourApplicant` item (model dataclass)**
- `preRegistrationId`, `profileId`, `status`, `prevStatus`.
- `appliedAt`, `statusUpdatedAt`, `statusUpdatedBy`.
- `statusHistory[]`, capped at 50 entries. Each entry has `{status, at, by, source: RIDER|STAFF, eventId, activityId, recordId, note}`.
- `riderId`, `riderIdAllocatedAt`, `riderIdAllocatedBy`.
- `activityInputs` (`{activityId: {inputs, recordId, recordedAt}}`).
- `withdrawnAt`, `createdAt`, `updatedAt`.
- No other profile PII is copied onto the row; names are read from the profile when listing.

**`RiderTours` (shared)**
- On every applicant change, write `status`, `preRegistrationId`, `riderId`, `appliedOn`, `confirmedOn` (set on the first `CONFIRMED`) and `updatedAt`.
- The field names match the existing `api-reference.md` example.

**`TourRider`**
- `ALLOCATE_RIDER_ID` writes `riderId`, `profileId`, `preRegistrationId` and `status=REGISTERED`.
- `qrCodeData` is set to the profile's `personalCode` when present, otherwise left unset.

**New module `src/layers/common/applicant_service.py`**
- Status enum `ApplicantStatus` (in `models.py`) and the `TRANSITIONS` table (section 3.2).
- Functions:
  - `get_applicant`, `get_applicant_by_profile`, `list_applicants(status, search, limit, next_token)`;
  - `build_create_participant_items(...)`, `build_status_change_items(...)` and `build_allocate_rider_items(...)`. These return `TransactWriteItems` entries: a conditional put/update on `TourApplicant` (on the expected current status), an update on `RiderTours`, and a conditional put on `TourRider` (`attribute_not_exists(riderId)`).
  - `mutual_participant_refs(applicants, event_definitions)` for roommate matching.
- Concurrency: every status update is conditional on `status = :expected`. A conflict returns `409 APPLICANT_STATUS_CHANGED`.

**`src/layers/common/rider_identity.py`**
- Add `resolve_caller_applicant(event, tour_id)`: JWT → `RiderCognitoUser` → `profileId` → `TourApplicant.ProfileIdIndex`.
- Add `require_own_participant_data` for P-ID paths.

**Tests:** new `tests/test_applicant_workflow.py`, part 1. It covers transitions (all valid and invalid pairs), the transaction contents, conditional-failure handling, and the identity resolution helpers. `tests/test_tour_provisioning.py` checks the 14th table and its GSIs.

### 4.5 Phase B5 — Event Engine: participant scope, effects, eligibility, inputs
**Models:** `EventDefinition.participantScope`, plus the new activity fields from section 3.5.

**Definition validation** (`_validate_activities`, `create_event_definition`, `update_event_definition`)
- `participantScope` must be one of the two values. It cannot be changed once occurrences exist (`409 SCOPE_LOCKED`).
- For `APPLICANT`:
  - `registrationEnabled=false`;
  - empty type codes;
  - at most one `CREATE_PARTICIPANT`, and it must have the lowest `sequenceNo` and no prerequisites;
  - `SET_STATUS` needs `decisionOptions` whose `targetStatus` values are valid applicant statuses;
  - `eligibleStatuses` must be valid statuses.
- Effects other than `NONE` and `CAPTURE_INPUT` are rejected on `TOUR_RIDER` events.
- `inputFields`:
  - unique keys `^[a-z][a-zA-Z0-9]{0,29}$`;
  - at most 10 fields;
  - options required for SELECT and MULTI_SELECT;
  - `refAllowedStatuses` only on `PARTICIPANT_REF`;
  - `PARTICIPANT_REF` only in `APPLICANT` scope.
- `notifyOnRecordRuleId` must be an existing rule.

**Recording** (`record_activity`, line 1155; `create_self_record` / `cancel_self_record` in `event_self_service.py`)
1. Branch on `participantScope`.
   - `APPLICANT` requires the tour to be `PLANNING` with `provisionedAt` set (`409 TOUR_NOT_IN_REGISTRATION`).
   - For staff records, the participant comes from `participantId` (alias `riderId`) in the body.
   - For self-service, the participant comes from `resolve_caller_applicant`. `CREATE_PARTICIPANT` is the only activity allowed without an existing applicant.
2. Eligibility: the participant's status must be in `eligibleStatuses` (`403 PARTICIPANT_STATUS_NOT_ELIGIBLE`). Then check the window (Phase B2) and the self-service gate (Phase B1).
3. Methods for `APPLICANT` scope:
   - Staff: only `MANUAL`, with no `typeCode`.
   - Self-service: `SELF_SERVICE`.
   - The ID-type lookup and hotel/baggage checks are skipped for this scope.
4. Validate `inputs` against `inputFields` and `disabledInputOptions` (`422 INVALID_INPUT`). Validate `decision` against `decisionOptions`.
5. Duplicate rule: `SET_STATUS` and `CAPTURE_INPUT` activities may be recorded again. All other duplicates are rejected as today.
6. Write the record together with the effect items in one transaction (section 3.5). The record stores `participantType`, `decision`, `inputs`, `statusBefore` and `statusAfter`.
7. After commit, send notifications through the existing `notify()` path, non-blocking (section 3.8 and Phase B8).

**Staff permission for APPLICANT records** (`src/functions/events/create_activity_record.py`, `cancel_activity_record.py`)
- Today the handler checks `EVENT_SCAN` first. Change it as follows:
  - load the event scope first;
  - for `APPLICANT`, require `APPLICANT_MANAGE` and skip `_check_event_scan_access`, because tour-user activity assignment does not apply;
  - for `TOUR_RIDER`, keep the current behaviour.
- Pit-stop users and hotel staff (who have `EVENT_SCAN`) can therefore never make applicant decisions.

**Cancel:** `EFFECT_RECORD_NOT_CANCELLABLE` for effect records (section 3.5).

**Reading**
- Responses add `participantId` and `participantType`. Names for APPLICANT events are looked up from the applicant's profile.
- Bootstrap, for `APPLICANT` events on the Rider API, also returns:
  - the caller's `participant` (`preRegistrationId`, `status`, or `null`);
  - per activity: `eligible`, `windowOpen`, `opensOn`/`closesOn`, `enabledInputOptions`.
- Progress (`get_rider_progress`): accepts a P-ID path. Ownership is checked through `require_own_participant_data`.
- Dashboard/progress for `APPLICANT` occurrences: counts per status and per activity. Reconciliation is rejected (`400 NOT_APPLICABLE`).

**Tour discovery**
- On start of an `APPLICANT` occurrence, set `TourMaster.registrationOpen=true` and `registrationEventId`.
- On complete or cancel, set `registrationOpen=false` unless another `APPLICANT` occurrence of the tour is still `ACTIVE`.

**Tests**
- `tests/test_event_engine_apis.py`:
  - scope validation;
  - rejecting effects on `TOUR_RIDER` events;
  - the input-field schema;
  - each effect end to end;
  - the staff-only guard;
  - eligibility;
  - re-recording decisions;
  - cancel restrictions;
  - the permission switch (`EVENT_SCAN` alone is denied on APPLICANT events);
  - roommate `PARTICIPANT_REF` checks, including self-reference and an ineligible target;
  - `disabledInputOptions`;
  - setting and clearing `registrationOpen`.
- `tests/test_self_service_routes.py`: pre-register through self-record, `ALREADY_APPLIED`, and withdrawal.
- Regression: the existing `TOUR_RIDER` tests pass unchanged, apart from the Phase B1 precedence changes.

### 4.6 Phase B6 — Applicant and discovery APIs; retire the PENDING endpoint
**New handlers in `src/functions/applicants/`** (new folder)

| Endpoint | API | Permission | Handler |
|---|---|---|---|
| `GET /v1/tours/{tourId}/applicants?status=&search=&limit=&nextToken=` | TourDataApi | `APPLICANT_MANAGE` | `list_applicants.py`. Status filter through `StatusIndex`, otherwise a paged scan. Profile names and `personalCode` come from a `BatchGet` on `RiderProfile`. The response marks `missingPersonalCode` and mutual `PARTICIPANT_REF` matches. |
| `GET /v1/tours/{tourId}/applicants/{preRegistrationId}` | TourDataApi | `APPLICANT_MANAGE` | `get_applicant.py`. Includes status history and activity inputs. |
| `GET /v1/tours/{tourId}/applicants/me` | RiderApi | `READ` | `get_my_application.py`. Uses `resolve_caller_applicant`. Returns `404 APPLICATION_NOT_FOUND` when there is none. |
| `GET /v1/tours/registration-open` | RiderApi | `READ` | `src/functions/tours/list_registration_open.py`. `TourMaster.StatusIndex` (`PLANNING`) filtered by `registrationOpen=true`. Returns a tour summary plus `registrationEventId`. |

- The existing `GET /v1/profile/{profileId}/tours` now returns the populated `RiderTours` rows. The Rider App's "my applications" list needs no new endpoint.

**Retire `POST /v1/tours/{tourId}/riders`**
- Delete `src/functions/riders/register_tour_rider.py`, its `template.yaml` resource, and its tests in `tests/test_rider_app_apis.py`.
- Remove its rows from `api-reference.md`, `rbac.md` and `project-structure.md`.

**RBAC** (`src/layers/common/rbac.py`)
- New `APPLICANT_MANAGE`, granted to ADMINISTRATOR and SUPER_USER.
- New `PERSONAL_CODE_MANAGE` (used by Phase B7), granted to ADMINISTRATOR only.

**`template.yaml`**
- New functions, each with least-privilege policies that follow the existing per-table-type ARN convention (e.g. `${AWS::StackName}-TourApplicant-*`):
  - **Applicants:** read on `TourApplicant-*` and `RiderProfile`.
  - **Rider "my application":** read on `RiderCognitoUser` and `TourApplicant-*`.
  - **Registration-open:** read on `TourMaster` only.
- Additions to existing functions:
  - **`CreateActivityRecordFunction` and `CreateSelfRecordFunction`:** `PutItem`/`UpdateItem`/`ConditionCheckItem` on `TourApplicant-*`, `TourRider-*`, `RiderTours` and `TourMaster` (counters), plus read on `AppConfig` (`ID_SEQUENCE`) and `RiderProfile`.
  - **`StartOccurrence`, `CompleteOccurrence` and `CancelOccurrence`:** `UpdateItem` on `TourMaster`.
- Every new resource carries the standard `Project`/`Environment`/`SubscriptionId` tags.
- Leave the broad-permission exceptions (`CreateTourFunction`, `UpdateTourFunction`, `ProvisionTourFunction`, `ArchiveTourFunction`) as they are; provisioning picks up the new table type automatically.

**Tests**
- `tests/test_applicant_workflow.py`, part 2: list, get and me; pagination; filters; mutual matches; `missingPersonalCode`.
- `tests/test_lambda_functions.py`: the registration-open list.
- `tests/test_rbac.py`: new permissions and group mappings.

### 4.7 Phase B7 — Personal code administration
| Endpoint | Permission | Behaviour |
|---|---|---|
| `GET /v1/admin/riders/profiles?search=&missingPersonalCode=&tourId=&limit=&nextToken=` | `PERSONAL_CODE_MANAGE` | Returns only `profileId`, `name`, `email`, `personalCode`, `updatedAt` (data minimization). <br>• With `tourId`: profile IDs come from `TourApplicant` plus `TourRider` for that tour, then a `BatchGet`. <br>• Without it: a paged projected scan of `RiderProfile` with filters. <br>• `limit` is at most 100. `nextToken` is an opaque base64 key. |
| `PUT /v1/admin/riders/profile/{profileId}/personal-code` | `PERSONAL_CODE_MANAGE` | Body `{ "personalCode": "D220" \| null }`. <br>• Normalize with `normalize_personal_code`. <br>• Validate length and pattern against the active `ID_CODE_FORMAT` personal-code extractor. <br>• Uniqueness via `PersonalCodeIndex` (`409 PERSONAL_CODE_ALREADY_EXISTS`). <br>• Conditional update on the profile's current code (`409 PROFILE_CHANGED`). <br>• Sets `personalCodeUpdatedAt` and `personalCodeUpdatedBy`. <br>• Does **not** run the full profile required-attribute checks. <br>• Logs an audit entry with no PII beyond IDs. |

- Handlers: `src/functions/riders/search_rider_profiles.py` and `update_personal_code.py`, on the TourDataApi only, with least-privilege policies (`RiderProfile` read/update, `AppConfig` read, `TourApplicant-*` and `TourRider-*` read).
- **Tests:** new `tests/test_personal_code_admin.py`:
  - ADMINISTRATOR-only access (SUPER_USER and others get 403);
  - search and filters;
  - tour filter;
  - format validation from `ID_CODE_FORMAT`;
  - duplicate code;
  - clearing the code;
  - an incomplete profile can still be updated;
  - concurrent-change conflict.

### 4.8 Phase B8 — Notifications
- **Seed rules:** `scripts/seed_notification_rules.py` seeds the rules in section 3.8. The `REGISTRATION_STATUS_CHANGED` template and target are updated to `{"screen": "TourRegistration", "paramKeys": ["tourId"]}`. Message lengths must respect `NOTIFICATION/LIMITS`.
- **Triggers:** `applicant_service` and `record_activity` call `notify()` after commit with context `{tourId, profileId, preRegistrationId, riderId, status, statusLabel, activityName, closesOn}`.
- **Reminders** (`src/functions/notifications/send_reminder.py`): new reminder type `APPLICANT_ACTIVITY`.
  - Body: `tourId, eventId, occurrenceId, activityId, ruleId ∈ {APPLICANT_ACTIVITY_OPEN, APPLICANT_ACTIVITY_REMINDER}`.
  - Requires `NOTIFICATION_MANAGE`.
  - Recipients: applicants whose status is eligible for the activity. For `APPLICANT_ACTIVITY_REMINDER`, only those with no record for that activity yet.
  - Sent as per-profile `PROFILE#` notifications, capped at 1,000 recipients per call.
- **Verify** that rider inbox audience derivation (`get_notifications.py` / `notification_common.get_rider_tour_rows`) includes `TOUR#t#STATUS#<status>` items for applicants now that `RiderTours` is populated. Fix it if not.
- **Tests** (`tests/test_notification_framework.py`):
  - each trigger produces the expected rule and audience;
  - the reminder type selects the right recipients;
  - the reminder type validates its input;
  - a notification failure never fails the business call.

### 4.9 Phase B9 — Simulator
**Code** (`scripts/simulate/generate_data.py`)
- New scenario type `tour_registration_generation`, alongside the constants at lines 69–71, with a runner `run_tour_registration_scenario`.
- Reuse the existing helpers for profile selection, cleaning and dry-run output.

**Scenario file:** new `scripts/simulate/scenarios/tour_registration.yaml`, for example:
  ```yaml
  scenario:
    type: tour_registration_generation
    tour_id: TOT-2027            # must exist, PLANNING, provisioned
  id_sequence: { pre_registration: { prefix: P }, rider: { prefix: R } }   # optional TOUR# override
  event:
    event_id: EVT-JOINTOUR
    window: { start_offset_days: -30, end_offset_days: 45 }
    activities: [...]            # section 3.9 mapping, with per-activity window offsets
  applicants:
    count: 60
    status_mix: { PRE_REGISTERED: 10, WAIT_LISTED: 5, NOT_ACCEPTED: 5, CONFIRMED: 10, TOUR_FEE_PAID: 10, REGISTERED: 15, WITHDRAWN: 5 }
    roommates: { mutual_pairs: 6, one_way: 4 }
    addons: { SINGLE_OCCUPANCY: 3 }
    include_personal_code_gaps: 3   # REGISTERED riders whose profile has no personalCode, to test warnings
  occurrence_state: ACTIVE          # ACTIVE | PLANNED
  options: { clean_before_load: true }
  ```

**What a run writes** (directly to DynamoDB, like the other scenarios):
- `ID_SEQUENCE` `TOUR#` (optional);
- the `Event` definition and `EventOccurrence` with windows;
- `TourApplicant`, with history consistent with the target status;
- `EventActivityLogs`: create, decision, fee, add-on and roommate records with `participantType=APPLICANT`;
- `TourRider` rows for `REGISTERED` applicants, with Rider IDs from the resolved format;
- `RiderTours` rows;
- `TourMaster` counters, `idSequenceConfig` lock, `registrationOpen` and `registrationEventId`.

**Profile selection:** only profiles not already in the tour.

**Clean**
- Delete `TourApplicant` items.
- Delete `RiderTours` rows for the tour (through `TourStatusIndex`).
- Delete the scenario event and its occurrences and logs.
- Delete `TourRider` rows that have `preRegistrationId`.
- Reset the counters and the lock.

**Updates to existing scenarios**
- `event_day0_registration.yaml` and `event_baggage_handling.yaml`:
  - add event and occurrence dates (and activity windows where useful);
  - replace occurrence `self_service_allowed: true` with activity-level flags, so the intended behaviour is unchanged under the gate model;
  - keep ACT-001 "Room pickup" as non-self-service.
- `build_event_definition_item` and `build_occurrence_item` (around lines 2237 and 2262) write the new fields.
- `tour_data_generation` reads the resolved `RIDER` format and sets `riderSeq`, so later allocation continues after the seeded riders.

**Tests** (`scripts/simulate/test_simulation_scenarios.py`)
- Validation of the new scenario.
- The status mix adds up.
- Roommate pairs reference eligible applicants.
- Generated IDs follow the configured format.
- Dry-run output contains every entity type.
- The existing scenarios still validate.

**Docs:** `scripts/simulate/README.md` gets the new scenario type, YAML reference, commands (including `--dry-run` and `--clean-only`), prerequisites (a provisioned `PLANNING` tour and existing profiles), and the gate-model note for the existing event scenarios.

### 4.10 Phase B10 — End-to-end smoke test script
**New file:** `scripts/smoke/tour_registration_smoke.py`, with `scripts/smoke/README.md`.
- Uses only `boto3` and the standard library (`urllib`). No new dependencies.
- **Inputs from environment variables and arguments only:** stack name, region, `--tour-id` (a provisioned `PLANNING` tour), the management test user, and two rider test users.
  - Credentials and API URLs are never hard-coded.
  - API URLs and Cognito client IDs are read from the existing SSM client-configuration parameters (see `docs/design/client-configuration.md`).
- **Safety:** refuses to run when `ENVIRONMENT` or the stack name indicates `prod`. Run it manually only; it is not part of CI.
- **Flow:**
  1. Create `EVT-SMK<random>` (APPLICANT scope) and an occurrence covering today, then start it.
  2. Rider A and rider B pre-register, and the script asserts their P-IDs.
  3. Staff confirms A and wait-lists B, then moves B to `CONFIRMED`.
  4. Staff marks both fees paid.
  5. A selects B as roommate, and B selects A (asserting the mutual match).
  6. A opts in to an add-on.
  7. Staff allocates a Rider ID to A automatically and to B manually, then asserts the `TourRider` and `RiderTours` links.
  8. A self-service attempt on a staff-only activity is rejected.
  9. The occurrence is completed, and `registrationOpen` is false.
- Prints a PASS/FAIL summary and exits non-zero on failure.
- **Cleanup note:** there is no API to delete events, so smoke data stays under a unique event ID. The README explains how to clean it with the simulator's `--clean-only`, or by re-provisioning the tour.

### 4.11 Deployment and rollout notes
1. **Deploy order:** Phase B1 can ship on its own. Phases B2–B8 ship together, because the clients depend on the full contract.
2. After deploying, run `scripts/seed_app_config.py` (`ID_SEQUENCE/DEFAULT`) and `scripts/seed_notification_rules.py`.
3. Re-provision existing tours (`PUT /v1/tours/{tourId}/provision`) to create `TourApplicant-{tourId}`.
4. Before rollout, review existing event definitions and occurrences that relied on occurrence-level `selfServiceAllowed: true` (the gate-model change).
5. Run the new tests first, then the full suite once before merging. Run `pylint`, `black --check` and `sam validate --lint`.

### 4.12 Documentation updates (tour-data-api)
| Document | Update |
|---|---|
| `docs/requirements/tour-registration.md` (**new**) | Requirement source of truth: section 1 of this plan, the decisions and the assumptions. |
| `docs/requirements/events.md` | Participant scope; dates and windows; gate-model self-service; effects, eligibility and inputs; start guard. |
| `docs/requirements/rider-profile.md` | Participation lifecycle now written to `RiderTours`; personal-code administration. |
| `docs/design/tour-registration.md` (**new**) | Applicant lifecycle and transition table; identity links; ID sequences; transactions; notifications; sequence diagrams for pre-register, decision and allocation. |
| `docs/design/events.md` | Scope, effects, inputs, windows, gate model, registration-open flag. |
| `docs/design/api-reference.md` | Changed event and occurrence contracts; new applicant, registration-open and admin profile/personal-code endpoints; `ID_SEQUENCE` admin config; retired `POST /v1/tours/{tourId}/riders`; new error codes; examples. |
| `docs/design/data-model.md` | Table count 13 → 14; `TourApplicant`; `RiderTours` fields; `TourMaster` counters, lock and registration fields; `TourRider.preRegistrationId`. |
| `docs/design/rbac.md` | `APPLICANT_MANAGE`, `PERSONAL_CODE_MANAGE`; scope-based permission for applicant records. |
| `docs/design/notifications.md` | New and re-seeded rules, triggers, `APPLICANT_ACTIVITY` reminder type. |
| `docs/design/rider-profile-schema.md` | Personal-code admin update path. |
| `docs/guides/project-structure.md` | `src/functions/applicants/`, the new common modules, `scripts/smoke/`. |
| `docs/guides/deployment.md` | Seeding and re-provisioning steps after deploy. |
| `docs/README.md` | Index entries for the new requirement and design pages. |
| `docs/_map.yaml` | New entries for the applicants API, personal-code admin and `id_sequence`. |
| `tests/README.md` | New test files in the test-organization table. |
| `scripts/simulate/README.md` | Section 4.9. |
| `scripts/smoke/README.md` (**new**) | Section 4.10. |

---

## 5. tour-mgmt-app implementation plan

> Repository: `/home/vijaydev/tour-mgmt-app` (Expo 57 / React Native 0.86 / TypeScript, Jest + `jest-expo`).
>
> Follow `.github/AGENTS.md` and `.github/copilot-instructions.md`. The backend `api-reference.md` and `rbac.md` are the contract authority.
>
> Complex input screens are **web-first with a mobile fallback**, following the Define/Update Tour pattern. New management screens are **online-only**; they do not go through the offline sync queue.

### 5.1 Phase M1 — Types, permissions, API adapters
**Types**
- `src/types/models.ts`:
  - `EventDefinition` gets `participantScope`, `startDate`, `endDate`.
  - Activity gets `effect`, `decisionOptions`, `eligibleStatuses`, `inputFields`, `opensOn`, `closesOn`, `notifyOnRecordRuleId`.
  - Occurrence gets `startDate`, `endDate`. Override gets `opensOn`, `closesOn`, `disabledInputOptions`.
  - New types: `Applicant`, `ApplicantStatus`, `IdSequenceConfig`, `AdminRiderProfileSummary`.
- `src/types/api.ts`: request and response types for the new and changed endpoints in backend section 4.

**Permissions** (`src/types/models.ts` `Permission` and `src/constants/roles.ts`)
- `MANAGE_APPLICANTS`, for ADMINISTRATOR and SUPER_USER (maps to backend `APPLICANT_MANAGE`).
- `MANAGE_PERSONAL_CODES`, for ADMINISTRATOR only (maps to backend `PERSONAL_CODE_MANAGE`).

**API adapters** (`src/services/api/`)
- `eventsApi.ts`:
  - occurrence create and update with dates;
  - `listOccurrences({ activeOn })`;
  - record body with `participantId`, `decision`, `inputs`, `manualRiderId`;
  - map the new error codes into the existing `{kind:'error'}` results.
- `applicantsApi.ts` (**new**): `listApplicants`, `getApplicant`.
- `adminProfilesApi.ts` (**new**): `searchRiderProfiles`, `updatePersonalCode`.
- `idSequenceApi.ts` (**new**): read and write `ID_SEQUENCE` through `/v1/admin/config`.
- `notificationApi.ts`: the `APPLICANT_ACTIVITY` reminder type.
- `tourApi.ts`: read the new tour fields (`idSequenceConfig`, `idSequenceLocked`, counters, `registrationOpen`).

**Tests** (`src/services/api/__tests__/`): `applicantsApi.test.ts`, `adminProfilesApi.test.ts`, `idSequenceApi.test.ts`, and additions to the events adapter tests (paths, bodies, error mapping).

### 5.2 Phase M2 — Self-service gate and write guard
**Self-service**
- `src/utils/eventActivity.ts` `getEffectiveSelfServiceAllowed` (around line 70) mirrors the backend gate model (section 3.7). It is used for display only.
- Event editor (`EventDefinitionEditorScreen.tsx`):
  - activity self-service stays a three-way choice (Follow event / Allowed / Not allowed);
  - help text explains that a "Not allowed" at any level wins;
  - the control is disabled with an explanation for staff-only effects.
- `OccurrenceManagementScreen.tsx` and `ActivityOverrideEditor.tsx`: the occurrence and override self-service controls become **Follow definition / Not allowed**. The "Allowed" option is removed.

**Write guard** (`src/services/api/tourWriteGuard.ts`)
- `setReadOnlyTour` also takes `provisionedAt`.
- For a provisioned `PLANNING` tour, allow writes under `/v1/tours/{tourId}/events…`. That covers definitions, occurrences, overrides and records; the backend still rejects `TOUR_RIDER` misuse.
- `COMPLETED` tours stay fully read-only. `TourContext.tsx` passes the extra field.

**Tests**
- `src/utils/__tests__/eventActivity.test.ts`: gate cases.
- Write-guard tests: PLANNING + provisioned allows event paths; PLANNING without provisioning blocks them; COMPLETED blocks.

### 5.3 Phase M3 — Event editor and occurrence management (web-first)
**Event editor** (`EventDefinitionEditorScreen.tsx`)
- **Participant scope selector.** It is locked when occurrences exist. Choosing `APPLICANT`:
  - hides and clears the ID-type pickers and "Registration required";
  - shows the applicant-only controls.
- **Event dates.** Required on save; legacy events are prompted for them.
- **Per activity:**
  - window dates;
  - **effect** select, filtered by scope;
  - **decision options** editor (value, label, target status), for `SET_STATUS`;
  - **eligible statuses** multi-select;
  - **input fields** editor (key, label, type, required, options, `refAllowedStatuses`), in a new `components/events/InputFieldsEditor.tsx`;
  - **notify-on-record** rule picker, reusing the existing rule picker.
- **Client-side validation** mirrors the backend for good UX: one `CREATE_PARTICIPANT` and it is first; `SET_STATUS` has options. Backend errors are still shown inline.
- **Helpers:** new `src/utils/eventWindows.ts` (window resolution, "open today" checks, and date-range validation) and `src/utils/eventEffects.ts` (effects allowed per scope, staff-only effects, and labels).

**Occurrence management** (`OccurrenceManagementScreen.tsx`)
- Create takes start and end dates, defaulting to the event's dates for `APPLICANT` events.
- "Generate for date range" stays for `REPEATING` events, with single-day windows.
- End date can be edited while the occurrence is not closed.
- `ActivityOverrideEditor.tsx` gains window overrides and **input option toggles** (`disabledInputOptions`, e.g. single occupancy on or off).
- For `APPLICANT` occurrences, Scan and Registrations actions and reconciliation are hidden. `EventOccurrenceTabNavigator` shows Progress and Log only.

**Tests:** `src/utils/__tests__/eventWindows.test.ts` and `eventEffects.test.ts`.

### 5.4 Phase M4 — Events Home quick controls
- `EventsHomeScreen.tsx` loads occurrences with `activeOn=today`, so multi-day occurrences are included.
- Each occurrence card shows:
  - **Start** when it is `PLANNED` and today is inside its window;
  - **Complete** and **Cancel** (with optional reason) when it is `ACTIVE`.
- The buttons:
  - require `MANAGE_EVENT_OCCURRENCES`;
  - ask for confirmation through `components/artifacts/ConfirmDialog.tsx`;
  - are disabled offline and on read-only tours;
  - show `outstandingMandatoryCount` after Complete;
  - refresh the list.
- New helper: `src/utils/occurrenceQuickActions.ts` (`getQuickActions(occurrence, today, permissions, online)`).
- **Tests:** `src/utils/__tests__/occurrenceQuickActions.test.ts`.

### 5.5 Phase M5 — Applicants screen (web-first)
- New `src/screens/events/ApplicantsScreen.tsx`.
- Registered in `src/navigation/AppNavigator.tsx` and in `src/navigation/modules.ts` (Events section), visible with `MANAGE_APPLICANTS`. Also linked from `EventsHomeScreen` "Manage".

**Web layout**
- Filter bar: status chips with counts, search (name, P-ID, Rider ID).
- Table columns: P-ID, name, status, applied date, last change, roommate (with a **mutual** badge), add-ons, Rider ID, personal-code warning.
- Row selection, with a detail drawer showing status history and activity inputs.

**Mobile fallback:** a list with a detail modal. Actions are per item, with bulk select kept simple.

**Actions are driven by configuration, not hard-coded**
- The screen loads the tour's `APPLICANT` event(s) and their `ACTIVE` occurrence.
- For each applicant, it offers each `SET_STATUS` decision option whose activity is eligible for that status and whose window is open, plus `ALLOCATE_RIDER_ID` and staff `WITHDRAW_PARTICIPANT`.
- Helper: `src/utils/applicantActions.ts`.

**Bulk actions**
- Run sequentially, calling the record endpoint once per selected applicant.
- Show a progress bar and a per-item result summary (success, or the error code mapped to a message).
- Bulk allocation sorts by P-ID number so Rider IDs follow application order.

**Allocate Rider ID**
- Shows a preview of the next ID from the tour's format.
- Optional manual Rider ID for a single applicant.
- Warns, without blocking, when `personalCode` is missing, with a link to the Personal Codes screen filtered to this tour.

**Status labels and colours:** `src/utils/applicantStatus.ts`.

**Tests:** `src/utils/__tests__/applicantActions.test.ts` (eligibility by status, window and permission; bulk ordering) and `applicantStatus.test.ts`.

### 5.6 Phase M6 — ID formats in Define/Update Tour (web-first)
- `src/screens/admin/TourManagementScreen.tsx` gets a new **ID formats** section, for ADMINISTRATOR only (Super User sees it read-only, matching the screen's current behaviour).
- It shows the `DEFAULT` format and the tour override, and lets the administrator edit both (prefix, start, max, padding).
- It previews the next IDs, e.g. `P1 → P2` and `R001`.
- When `idSequenceLocked` is set, the override is read-only and a banner says the tour has started issuing IDs.
- Client checks mirror the backend: prefix A–Z only and 1–4 characters; the two prefixes differ.
- New component `src/components/tour/IdFormatEditor.tsx`. Helper `src/utils/idFormat.ts` (`formatId`, `validateIdFormat`).
- **Tests:** `src/utils/__tests__/idFormat.test.ts`.

### 5.7 Phase M7 — Personal Codes screen (ADMINISTRATOR only, web-first)
- New `src/screens/admin/PersonalCodesScreen.tsx`.
- Registered in `AppNavigator.tsx` and `modules.ts` (Admin section). It is visible only with `MANAGE_PERSONAL_CODES`, and the route itself also checks the permission.
- **Web layout:**
  - search box;
  - "Missing code only" toggle;
  - tour filter (current tour or all);
  - paged table (name, email, personal code);
  - inline edit with save and clear.
- The format hint comes from the `ID_CODE_FORMAT` config the app already loads (`appConfigStore.ts`).
- Backend errors (`PERSONAL_CODE_ALREADY_EXISTS`, invalid format, `PROFILE_CHANGED`) are shown inline on the row.
- After a successful save, the name-directory refresh is triggered (`nameDirectoryApi`) so the QR personal-code mapping stays current for active tours.
- **Mobile fallback:** a searchable list with an edit modal.
- **Tests:** `src/utils/__tests__/personalCode.test.ts` (normalization and format hint from `ID_CODE_FORMAT`) and `src/constants/__tests__` role-map assertions for the two new permissions.

### 5.8 Phase M8 — Notifications
- `src/screens/admin/NotificationRemindersScreen.tsx` gets a new reminder type **Applicant activity**: pick event, occurrence and activity, then choose "Window open" or "Reminder". It shows the recipient count returned by the backend.
- `src/utils/notificationRouting.ts`: `APPLICANT_REVIEW_PENDING` opens `ApplicantsScreen` for the tour.
- **Tests:** additions to the notification routing util tests.

### 5.9 Documentation updates (tour-mgmt-app)
| Document | Update |
|---|---|
| `docs/requirements/applicants-registration.md` (**new**) | Applicants screen, decisions, fee marking, allocation, bulk behaviour, warnings |
| `docs/requirements/events-hotels-baggage.md` | Participant scope; event and occurrence dates, windows, effects, inputs; quick controls; gate-model self-service (resolves conflict 2) |
| `docs/requirements/tour-setup.md` | ID formats section; PLANNING-tour event writes |
| `docs/requirements/id-codes.md` | Personal Codes screen |
| `docs/requirements/core-and-roles.md` | `MANAGE_APPLICANTS`, `MANAGE_PERSONAL_CODES` |
| `docs/requirements/notifications.md` | Applicant activity reminders; routing |
| `docs/design/events.md` | Editor and occurrence changes; Events Home quick actions; Applicants screen design (web-first and mobile) |
| `docs/design/tour-setup.md` | ID format editor; write-guard rule for PLANNING + provisioned |
| `docs/design/rider-profile.md` | Personal Codes screen |
| `docs/guides/project-structure.md` | New screens, components, utils, API adapters |
| `docs/user-guide/README.md` | Organizer how-to: build the registration event, run decisions, allocate IDs, maintain personal codes |
| `docs/README.md` | Index entry for the new requirement page |

---

## 6. tour-rider-app implementation plan

> Repository: `/home/vijaydev/tour-rider-app` (Expo 57 / React Native 0.86 / TypeScript, Jest tests under `tests/`).
>
> Follow `.github/copilot-instructions.md`:
> - read the requirements first;
> - flag structure changes;
> - add no UI tests;
> - use backend permission names.
>
> Self-service decisions use the backend-calculated flags; the app never recomputes inheritance.

### 6.1 Phase R1 — Types and API adapters
**Types**
- `src/types/`: `ApplicantStatus`, `MyApplication` (from `GET /applicants/me`), `RegistrationOpenTour`.
- Event types gain the new definition, activity and occurrence fields, plus bootstrap `participant` and per-activity `eligible`, `windowOpen` and `enabledInputOptions`.

**API adapters** (`src/services/api/`)
- `tourApi.ts`: `getRegistrationOpenTours()` → `GET /v1/tours/registration-open`.
- `applicantApi.ts` (**new**): `getMyApplication(tourId)` → `GET /v1/tours/{tourId}/applicants/me` (a 404 means "not applied").
- `eventApi.ts`: `createSelfRecord` accepts `inputs`; progress accepts the P-ID path.
- **Remove** `tourRegistrationApi.ts` (retired endpoint) and its test.

**Tests** (`tests/services/`): `applicantApi.test.ts`, `tourApi.test.ts` (open tours), and `eventApi.test.ts` (self-record `inputs`, P-ID progress path).

### 6.2 Phase R2 — Registration journey (mounted)
**Navigation**
- New `src/navigation/RegistrationStackNavigator.tsx`, registered in `MainDrawerNavigator.tsx` / `DrawerContent.tsx` as **Join a Tour**.
- The stack works by `tourId` parameter and does **not** depend on the tour context, because `PLANNING` tours are never in `/tours/active`.

**Screens** (rework the existing unmounted screens in `src/screens/tour/` rather than duplicating them)
1. **`TourListScreen.tsx` → "Open tours".**
   - Lists `registration-open` tours.
   - Also lists the rider's applications from `GET /v1/profile/{profileId}/tours` (rows with a `preRegistrationId`), showing each status.
2. **`TourDetailsScreen.tsx`.**
   - Tour summary, registration event name and dates.
   - **Pre-register** when the rider has not applied and the entry activity is eligible, open and self-service.
   - **View my registration** otherwise.
3. **`TourRegistrationScreen.tsx` → "Pre-register".**
   - Confirmation with intent wording ("not a guaranteed place").
   - Renders the entry activity's `inputFields`, if any.
   - Submits `POST …/self-records` on the `CREATE_PARTICIPANT` activity, then shows the issued P-ID.
   - The old experience/medical form is removed; that data belongs to the profile.
4. **New `src/screens/tour/MyRegistrationScreen.tsx`.**
   - Status chip, P-ID and Rider ID (when allocated).
   - Timeline of the event's activities with window dates and state (done, open, upcoming, closed, not eligible).
   - Actions for eligible, open, self-service activities:
     - roommate (enter a P-ID);
     - add-on opt-ins (only enabled options);
     - withdraw (with a confirm dialog).
   - Shows the latest submitted inputs, which can be resubmitted while the window is open.
   - Pull-to-refresh, and refresh after every action, as `EventDetailsScreen` does today.

**Supporting pieces**
- New `src/components/events/ActivityInputForm.tsx`: a generic renderer and validator for `TEXT`, `SELECT`, `MULTI_SELECT`, `BOOLEAN` and `PARTICIPANT_REF` (P-ID entry with a format hint from the tour's ID format, when the tour response provides it).
- New `src/utils/registrationPresentation.ts`: status labels and colours, timeline states, and available actions (combining the backend flags `selfServiceAllowed`, `eligible` and `windowOpen`).
- `src/utils/eventPresentation.ts`: map the new `APPLICANT`-related error codes in `EVENT_ERROR_MESSAGES`, and support multi-day occurrence windows on existing event cards.

**Separation from tour events**
- `EventsScreen.tsx` and `TourEventsScreen.tsx` exclude `participantScope = APPLICANT` events; those appear only in the registration journey.
- When the rider becomes `REGISTERED` and the tour becomes `ACTIVE`, the existing tour context and enrollment flow takes over unchanged. `TourContext` finds the new `TourRider` row through `GET /v1/tours/{tourId}/riders?profileId=`.

**Tests**
- `tests/utils/registrationPresentation.test.ts`: status presentation, timeline states, and action availability.
- `tests/utils/eventPresentation.test.ts`: new error mappings and multi-day windows.
- `tests/components/` logic-only tests for `ActivityInputForm` validation helpers. Extract them to a util if needed, so no UI tests are added.

### 6.3 Phase R3 — Notifications
- `src/navigation/notificationNavigation.ts`: add target `TourRegistration` (param `tourId`) → `MyRegistrationScreen`. The existing `RiderTours` target from older rules also routes there when `tourId` is present.
- **Tests:** notification-routing tests for the new target and the fallback.

### 6.4 Documentation updates (tour-rider-app)
| Document | Update |
|---|---|
| `docs/requirements/tours-and-registration.md` | Replace "implemented screens not currently linked" with the mounted registration journey: open tours, pre-register, my registration, roommate, add-ons, withdraw, statuses (resolves conflict 1). Retire the old registration-form description. |
| `docs/requirements/events-and-registration.md` | Applicant events are separate from tour events; multi-day occurrences and windows; backend-calculated self-service |
| `docs/requirements/notifications.md` | New notification types and the `TourRegistration` target |
| `docs/design/architecture.md` | Registration stack independent of tour context; handover to tour context after `REGISTERED` |
| `docs/design/events.md` | `ActivityInputForm`, applicant bootstrap fields, scope filtering |
| `docs/design/notifications.md` | Routing table update |
| `docs/user-guide/README.md` | Rider how-to: find a tour, pre-register, follow status, pick a roommate, add-ons, withdraw |
| `docs/README.md` | Index updates if pages are added or renamed |

---

## 7. Cross-repository delivery order

```mermaid
flowchart LR
    B1[Backend B1<br/>self-service fix] --> B2[Backend B2-B8<br/>dates, IDs, applicants,<br/>engine, APIs, notifications]
    B2 --> B9[Backend B9-B10<br/>simulator + smoke]
    B2 --> M[Mgmt App M1-M8]
    B2 --> R[Rider App R1-R3]
    B9 --> T[Joint test on dev:<br/>simulator data + smoke script<br/>+ both apps]
    M --> T
    R --> T
```

1. **Backend B1** can be released on its own. It also needs a small Mgmt App M2 change (self-service options).
2. **Backend B2–B8** fix the contract. `api-reference.md` is updated in the same change, so the client work can start from the documented contract.
3. **Mgmt App and Rider App** follow in parallel.
4. **Joint verification on dev:**
   - load `tour_registration.yaml` with the simulator;
   - run `scripts/smoke/tour_registration_smoke.py`;
   - walk through the journey manually in both apps: organizer builds the event, rider pre-registers, decisions, fee, roommate and add-on, allocation, personal code, and finally tour `ACTIVE`, where the normal rider flow appears.
