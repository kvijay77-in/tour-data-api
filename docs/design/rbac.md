# Role-based access control
_Last updated: 2026-12-13_

## Source of truth

`src/layers/common/rbac.py` is authoritative for backend permission names, group mappings, and dynamic pit-stop group behavior. Lambda handlers request API-level permissions; they do not authorize by comparing user-facing role names directly. API endpoints and their required permissions are listed in the [API reference](api-reference.md).

## Permission names

Use these exact permission values from the `Permission` enum:

`READ`, `CHECKIN`, `CHECKIN_MANUAL`, `RIDE_MANAGE`, `PIT_STOP_MANAGE`, `TOUR_MANAGE`, `USER_LIST`, `DASHBOARD`, `NOTIFICATION_MANAGE`, `RIDER_EXIT`, `ARTIFACT_MANAGE`, `RIDER_SELF_UPDATE`, `EVENT_MANAGE`, `EVENT_OCCURRENCE_MANAGE`, `EVENT_REGISTRATION_MANAGE`, `EVENT_SCAN`, `APPLICANT_MANAGE`, `PERSONAL_CODE_MANAGE`, `SELF_CHECKIN`, `HOTEL_ALLOC_MANAGE`, `USER_MANAGE`, `PAYMENT_VIEW`, `PAYMENT_MANAGE`, `PAYMENT_REFUND`, `PAYMENT_RECONCILE`, and `PAYMENT_SELF`.

## Default group mapping

| Cognito group | Permissions |
|---|---|
| `ADMINISTRATOR` | All management permissions listed above; not Rider-only `SELF_CHECKIN` or `PAYMENT_SELF` |
| `SUPER_USER` | `READ`, `CHECKIN`, `CHECKIN_MANUAL`, `PIT_STOP_MANAGE`, `USER_LIST`, `DASHBOARD`, `RIDER_EXIT`, `EVENT_OCCURRENCE_MANAGE`, `EVENT_REGISTRATION_MANAGE`, `EVENT_SCAN`, `APPLICANT_MANAGE`, `HOTEL_ALLOC_MANAGE`, `PAYMENT_VIEW` |
| `PS_<n>_USER` | `READ`, `CHECKIN`, `PIT_STOP_MANAGE`, `DASHBOARD`, `EVENT_SCAN` |
| `HOTEL_STAFF` | `READ`, `CHECKIN`, `EVENT_SCAN` |
| `GUEST` | `READ`, `DASHBOARD` |
| `RIDER` | `READ`, `RIDER_SELF_UPDATE`, `SELF_CHECKIN`, `PAYMENT_SELF` |

`PS_<n>_USER` is a dynamic group-name pattern. The deployment currently creates `PS_1_USER` through `PS_5_USER`; backend permission resolution recognizes valid numeric suffixes without code changes.

`EVENT_REGISTRATION_MANAGE` is granted to `ADMINISTRATOR` and `SUPER_USER`, the groups that hold `EVENT_OCCURRENCE_MANAGE`. `SELF_CHECKIN` is granted only to `RIDER`.

`APPLICANT_MANAGE` (tour registration: applicant list/get and staff records on `APPLICANT` events) is granted to `ADMINISTRATOR` and `SUPER_USER`. `PERSONAL_CODE_MANAGE` (personal-code search and update) is granted to `ADMINISTRATOR` only.

The staff event record and record-cancel handlers choose the permission from the event's `participantScope`: `APPLICANT` events require `APPLICANT_MANAGE` and skip tour-user activity assignment checks; `TOUR_RIDER` events require `EVENT_SCAN` with the assignment checks below. `SET_STATUS` and `ALLOCATE_RIDER_ID` activities are never recordable through Rider API self-service, whatever the self-service settings say.

## Payment permissions

| Permission | Groups | Allows |
|---|---|---|
| `PAYMENT_VIEW` | `ADMINISTRATOR`, `SUPER_USER` | Payment dashboards, orders, timelines and exports |
| `PAYMENT_MANAGE` | `ADMINISTRATOR` | Requests, offline payments, settings, merchant, per-tour enable, exception resolution |
| `PAYMENT_REFUND` | `ADMINISTRATOR` | Refunds |
| `PAYMENT_RECONCILE` | `ADMINISTRATOR` | Settlements, bank uploads, bank formats and matching |
| `PAYMENT_SELF` | `RIDER` | Paying own activities and requests, and reading own payments only |

`GET /v1/payments/config` needs only a signed-in user. Payment settings, merchant details and bank formats are stored in `AppConfig` but are never returned by `GET /v1/config`.

## Tour visibility by status

`GET /v1/tours` and `GET /v1/tours/{tourId}` (both APIs) return `PLANNING`, `PROVISIONING` and `CANCELLED` tours only to callers with `TOUR_MANAGE` (`ADMINISTRATOR`). Other callers do not see them in lists and get `404` for a single tour.

## Pit-stop stage restrictions

For regular check-ins and pit-stop open/close actions, a `PS_<n>_USER` is restricted to pit-stop stage `n`. A matching group does not authorize a `START` or `FINISH` stage. A user can hold multiple pit-stop groups. `ADMINISTRATOR` and `SUPER_USER` can manage any pit-stop stage. Any pit-stop group may submit a `Quit Riding` check-in regardless of its assigned stage.

## Permission resolution

The default effective-group priority is `ADMINISTRATOR`, `SUPER_USER`, the first pit-stop group in the claims, `HOTEL_STAFF`, then `GUEST`. When none of these priority groups is present, mapped non-priority groups use the compatibility union behavior in `get_user_permissions()`. Event scans may also be subject to tour assignment, assigned-activity, and hotel-match checks implemented by `require_event_assignment_access()`.

On Rider API check-in lists and event-progress reads, path `riderId` must match the caller's login-resolved TourRider row (or, for applicants, their pre-registration ID). Mismatches or unresolved identities return `403 NOT_OWN_DATA`. Rider self-service create/cancel operations never accept a client-supplied `riderId`.

## Cognito ownership

The backend SAM template creates and manages both platform pools: the management pool and the rider pool. The management pool is configurable to use an existing pool through the template parameters; the rider pool and its `RIDER` group are also defined in `template.yaml`. Cognito group creation and pool ownership are detailed in the [deployment guide](../guides/deployment.md#cognito-pools-test-users-and-groups).

Permissions come only from group claims, so a rider pool user needs the `RIDER` group. Self-registered riders are added to it automatically by the rider pool's PostConfirmation trigger (`AddRiderToGroupFunction`), which runs on sign-up confirmation and again on forgot-password confirmation, repairing an earlier miss. The group appears in the rider's next token. Users created with `AdminCreateUser` are not added at creation; add them manually (the trigger adds one only if that user later completes a forgot-password reset). A failed assignment does not block confirmation: it is logged at ERROR and raises the `RiderGroupAssignmentFailure` alarm.
