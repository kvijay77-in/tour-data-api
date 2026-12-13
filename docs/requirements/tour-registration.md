# Tour registration requirements
_Last updated: 2026-12-13_

This document is the source of truth for backend requirements for the tour registration workflow: how a rider applies for a tour and becomes a registered tour rider. The workflow is built on the generic [Event Engine](events.md).

## Goal

A rider using the Rider App can find a tour that is open for registration and apply for it. Organizers run the workflow as an **Event** whose steps are **Activities**. The tour must be defined and provisioned, and the event defined, before the workflow can run.

## Workflow

| Step | Who | Result |
|---|---|---|
| Pre-registration | Rider (self-service) or staff | Status `PRE_REGISTERED`; a **pre-registration ID** is issued. It identifies the applicant for the rest of the workflow. |
| Confirm participation | Staff | `CONFIRMED`, `WAIT_LISTED` or `NOT_ACCEPTED`. A wait-listed or not-accepted rider can later be moved to `CONFIRMED` (the special case). |
| Tour fee payment | Rider (pays in the app) or staff (records an offline payment) | `CONFIRMED` → `TOUR_FEE_PAID` when the payment succeeds. |
| Add-ons | Rider (pays in the app) or staff (records an offline payment) | Each priced add-on is its own optional activity that the rider pays for or opts out of; the status does not change. |
| Roommate selection | Rider or staff | A `TOUR_FEE_PAID` rider names another fee-paid rider by pre-registration ID. It is a preference; it need not be mutual. |
| Rider ID allocation | Staff | A Rider ID is issued, the tour rider record is created and the status becomes `REGISTERED`. |
| Withdrawal | Rider or staff | `WITHDRAWN` from any status before `REGISTERED`. Terminal for this tour. |

- The workflow runs over a long period. Each activity has its own date window inside the workflow's dates.
- Payments for the tour fee and add-ons follow the [Payments requirements](payments.md). A tour fee activity sets `TOUR_FEE_PAID` on success through its configured status; the transition table is still enforced.
- When payments are off for the tour, riders see the amount with "Pay at the organizer's desk", and staff complete the activity by recording an offline payment.
- Withdrawal does not refund payments; an ADMINISTRATOR refunds separately when needed.
- There is no tour capacity limit and no automatic promotion from the wait-list; organizers promote riders manually.
- Organizers make the final room allocation in the existing hotel allocation feature.

## Rules

- **Applicant events** run only on a provisioned tour in `OPEN` status (after `PLANNING`, before `ACTIVE`). An administrator opens the tour.
- An applicant event does not use ID types or QR codes, and has no event registration step: every applicant is a participant.
- The backend owns the status transition table. Event configuration chooses which transition an activity performs but cannot add transitions.
- Decisions and Rider ID allocation are **staff-only**, whatever the self-service flags say.
- A decision can be recorded again to change it (latest wins; the history is kept). Records that changed a status cannot be cancelled; a wrong decision is corrected with a new one.
- A rider profile can apply once per tour. The profile must be linkable to both the pre-registration ID and the Rider ID.
- Only `profileId` is guaranteed during registration; `personalCode` may be missing. Rider ID allocation warns when it is missing.
- Applicant decisions need the `APPLICANT_MANAGE` permission (ADMINISTRATOR and SUPER_USER). Pit-stop and hotel staff can never make them.

## ID formats

- The pre-registration ID and Rider ID formats are configurable in `AppConfig` (`ID_SEQUENCE`): a `DEFAULT` item used by all tours plus an optional `TOUR#<tourId>` override.
- Each format has a 1–4 letter prefix, a start number, a maximum and an optional zero padding. The defaults are `P1, P2, …` and `R1, R2, …` (maximum 999).
- Within a tour the two prefixes must differ. A tour's format is locked once it issues its first ID.
- Staff may enter a Rider ID manually; it must match the tour's format and be unused.

## Personal codes

- An ADMINISTRATOR-only function lets organizers search rider profiles (by name, email or code, by missing code, and by tour) and set or clear a profile's `personalCode`.
- The code must match the active ID code format and be unique. Setting a code does not require the rest of the profile to be complete.

## Notifications

- The rider is told when they pre-register, when their status changes and when a Rider ID is allocated.
- Administrators and super users are told when a new applicant is waiting for review.
- Staff can remind eligible applicants that an activity is open, or remind those who have not yet completed it.
- An activity may send a configured notification when it is recorded.
- Payment notifications (success, failure, requests, refunds) follow the [Payments requirements](payments.md#notifications).

## Event Engine changes required by this workflow

These are generic Event Engine capabilities (see [Events requirements](events.md)):

- Event definitions and occurrences have start and end dates; activities can have their own windows.
- Organizers start and end occurrences manually; the backend rejects a start outside the occurrence dates and records outside an activity window.
- Self-service follows the gate model: any explicit `false` wins.

See the [Tour registration design](../design/tour-registration.md) for the data flow and the [API reference](../design/api-reference.md#tour-registration) for the contracts.
