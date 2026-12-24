# API reference
_Last updated: 2026-12-24_

[← Architecture](architecture.md)

This document contains detailed API design, endpoint contracts, validations, and authorization rules for the Tour Data API.

This is the single source of truth for backend HTTP paths and request/response contracts. The backend permission-to-Cognito-group mapping is maintained in [RBAC](rbac.md).

## API Structure

**Base URL:** `https://api.{domain}` (payment endpoints have their own [base URLs](#base-urls))

**Authentication:** JWT tokens from Cognito User Pool

**Authorization:** Role-based access control (RBAC) enforced in Lambda

## Core Principles

1. **RESTful Design:** Standard HTTP methods and status codes
2. **Consistent Response Format:** All responses follow same structure
3. **Error Handling:** Descriptive error messages with proper status codes
4. **Versioning:** URI versioning (/v1/)
5. **Pagination:** For list operations (though not critical for this volume)

## Response Format

### Success Response
```json
{
  "success": true,
  "data": { ... },
  "timestamp": "2026-02-10T10:30:00Z"
}
```

### Error Response
```json
{
  "success": false,
  "error": {
    "code": "RIDER_NOT_FOUND",
    "message": "Rider R57 not found in tour TOT-2026"
  },
  "timestamp": "2026-02-10T10:30:00Z"
}
```

## API Endpoints

All routes below are shown with the deployed API version prefix (`/v1`).

### Endpoint Catalog

| Domain | Method | Path | Purpose | Function name | Contract | Example | Mgmt App | Rider App |
|---|---|---|---|---|---|---|---|---|
| Config | GET | `/v1/config` | Get enabled app configuration items | [config/get_config.py](../../src/functions/config/get_config.py) | [Config](#config) | [Example](#get-config) | ✅ | ✅ |
| Tours | GET | `/v1/tours/active` | Get all currently active tours | [tours/get_active.py](../../src/functions/tours/get_active.py) | [Tours](#tours) | [Example](#get-active-tours) | ✅ | ✅ |
| Tours | GET | `/v1/tours/{tourId}` | Get tour details | [tours/get_tour.py](../../src/functions/tours/get_tour.py) | [Tours](#tours) | [Example](#get-tour) | ✅ | ✅ |
| Tours | GET | `/v1/tours` | List tours | [tours/list_tours.py](../../src/functions/tours/list_tours.py) | [Tours](#tours) | [Example](#list-tours) | ✅ | ✅ |
| Tours | POST | `/v1/tours` | Create tour, optionally provision tables | [tours/create_tour.py](../../src/functions/tours/create_tour.py) | [Tours](#tours) | [Example](#create-tour) | ✅ | ❌ |
| Tours | PUT | `/v1/tours` | Update tour and optionally provision it for the first time | [tours/update_tour.py](../../src/functions/tours/update_tour.py) | [Tours](#tours) | [Example](#update-tour) | ✅ | ❌ |
| Tours | PUT | `/v1/tours/{tourId}/provision` | Re-provision missing tour tables | [tours/provision_tour.py](../../src/functions/tours/provision_tour.py) | [Tours](#tours) | [Example](#re-provision-tour-tables) | ✅ | ❌ |
| Tours | POST | `/v1/tours/{tourId}/archive` | Archive tour | [tours/archive_tour.py](../../src/functions/tours/archive_tour.py) | [Tours](#tours) | [Example](#archive-tour) | ✅ | ❌ |
| Tours | GET | `/v1/tours/registration-open` | List tours open for registration | [tours/list_registration_open.py](../../src/functions/tours/list_registration_open.py) | [Tour Registration](#tour-registration) | [Example](#list-tours-open-for-registration) | ❌ | ✅ |
| Riders | POST | `/v1/riders/profile` | Create rider profile | [riders/create_rider_profile.py](../../src/functions/riders/create_rider_profile.py) | [Riders](#riders) | [Example](#create-rider-profile) | ❌ | ✅ |
| Riders | POST | `/v1/riders/profile/{profileId}` | Create rider profile | [riders/create_rider_profile.py](../../src/functions/riders/create_rider_profile.py) | [Riders](#riders) | [Example](#create-rider-profile-with-path-profileid) | ❌ | ✅ |
| Riders | GET | `/v1/riders/link/{cognitoUserName}` | Get linked profile ID for a Cognito username | [riders/link_rider_cognito_user.py](../../src/functions/riders/link_rider_cognito_user.py) | [Riders](#riders) | [Example](#get-cognito-link) | ❌ | ✅ |
| Riders | POST | `/v1/riders/link/{cognitoUserName}` | Create Cognito username to profile mapping | [riders/link_rider_cognito_user.py](../../src/functions/riders/link_rider_cognito_user.py) | [Riders](#riders) | [Example](#create-cognito-link) | ❌ | ✅ |
| Riders | DELETE | `/v1/riders/link/{cognitoUserName}` | Delete Cognito username to profile mapping | [riders/link_rider_cognito_user.py](../../src/functions/riders/link_rider_cognito_user.py) | [Riders](#riders) | [Example](#delete-cognito-link) | ❌ | ✅ |
| Riders | GET | `/v1/riders/profile/{profileId}` | Get rider profile | [riders/get_rider_profile.py](../../src/functions/riders/get_rider_profile.py) | [Riders](#riders) | [Example](#get-rider-profile) | ✅ | ✅ |
| Riders | GET | `/v1/profile/{profileId}/tours` | List rider tour participation info across all tours for a profile | [riders/get_rider_tours.py](../../src/functions/riders/get_rider_tours.py) | [Riders](#riders) | [Example](#list-rider-tour-participations) | ✅ | ✅ |
| Riders | GET | `/v1/profile/{profileId}/tours/{tourId}` | Get rider tour participation info | [riders/get_rider_tour.py](../../src/functions/riders/get_rider_tour.py) | [Riders](#riders) | [Example](#get-rider-tour-participation) | ✅ | ✅ |
| Riders | PUT | `/v1/riders/profile/{profileId}` | Update rider profile | [riders/update_rider_profile.py](../../src/functions/riders/update_rider_profile.py) | [Riders](#riders) | [Example](#update-rider-profile) | ❌ | ✅ |
| Riders | POST | `/v1/riders/profile/{profileId}/picture` | Get profile picture upload URL | [riders/upload_profile_picture.py](../../src/functions/riders/upload_profile_picture.py) | [Riders](#riders) | [Example](#get-profile-picture-upload-url) | ❌ | ✅ |
| Riders | GET | `/v1/riders/profile/{profileId}/picture` | Get profile picture download URL | [riders/get_profile_picture.py](../../src/functions/riders/get_profile_picture.py) | [Riders](#riders) | [Example](#get-profile-picture-download-url) | ❌ | ✅ |
| Riders | GET | `/v1/tours/{tourId}/riders` | List tour riders | [riders/get_tour_riders.py](../../src/functions/riders/get_tour_riders.py) | [Riders](#riders) | [Example](#list-tour-riders) | ✅ | ❌ |
| Riders | GET | `/v1/tours/{tourId}/riders/names` | List tour riders with riderId, name, and personalCode | [riders/get_tour_rider_names.py](../../src/functions/riders/get_tour_rider_names.py) | [Riders](#riders) | [Example](#list-tour-rider-names) | ✅ | ❌ |
| Riders | GET | `/v1/tours/{tourId}/riders/{riderId}` | Get tour rider | [riders/get_tour_rider.py](../../src/functions/riders/get_tour_rider.py) | [Riders](#riders) | [Example](#get-tour-rider) | ✅ | ❌ |
| Riders | POST | `/v1/tours/{tourId}/riders/{riderId}/exit` | Mark rider as exited from tour | [riders/exit_tour_rider.py](../../src/functions/riders/exit_tour_rider.py) | [Riders](#riders) | [Example](#exit-rider) | ✅ | ❌ |
| Riders | POST | `/v1/tours/{tourId}/riders/{riderId}/exit/cancel` | Cancel rider exit and restore previous status | [riders/cancel_rider_exit.py](../../src/functions/riders/cancel_rider_exit.py) | [Riders](#riders) | [Example](#cancel-rider-exit) | ✅ | ❌ |
| Riders | POST | `/v1/tours/{tourId}/riders/{riderId}/baggage/release` | Mark retained baggage as released back to the rider | [riders/release_rider_baggage.py](../../src/functions/riders/release_rider_baggage.py) | [Riders](#riders) | [Example](#release-rider-baggage) | ✅ | ❌ |
| Riders | GET | `/v1/tours/{tourId}/riders/{riderId}/statistics` | Get rider statistics | [riders/get_rider_statistics.py](../../src/functions/riders/get_rider_statistics.py) | [Riders](#riders) | [Example](#get-rider-statistics) | ✅ | ❌ |
| Rider profile files | POST | `/v1/riders/profile/{profileId}/attributes/{key}/upload` | Generate a configured profile-attribute upload URL | [riders/upload_profile_attribute_file.py](../../src/functions/riders/upload_profile_attribute_file.py) | [Attribute upload/download](#attribute-uploaddownload-apis) | — | ✅ | ✅ |
| Rider profile files | GET | `/v1/riders/profile/{profileId}/attributes/{key}/download` | Generate a configured profile-attribute download URL | [riders/download_profile_attribute_file.py](../../src/functions/riders/download_profile_attribute_file.py) | [Attribute upload/download](#attribute-uploaddownload-apis) | — | ✅ | ✅ |
| Artifacts | POST | `/v1/artifacts/tour/presign-upload` | Generate presigned upload URL for a tour artifact | [artifacts/presign_tour_artifact_upload.py](../../src/functions/artifacts/presign_tour_artifact_upload.py) | [Artifacts](#artifacts) | [Example](#presign-tour-artifact-upload) | ✅ | ❌ |
| Artifacts | POST | `/v1/artifacts/ride/presign-upload` | Generate presigned upload URL for a ride artifact | [artifacts/presign_ride_artifact_upload.py](../../src/functions/artifacts/presign_ride_artifact_upload.py) | [Artifacts](#artifacts) | [Example](#presign-ride-artifact-upload) | ✅ | ❌ |
| Artifacts | DELETE | `/v1/artifacts/tour/{tourId}/{artifactId}` | Delete a tour artifact | [artifacts/delete_tour_artifact.py](../../src/functions/artifacts/delete_tour_artifact.py) | [Artifacts](#artifacts) | [Example](#delete-tour-artifact) | ✅ | ❌ |
| Artifacts | DELETE | `/v1/artifacts/ride/{tourId}/{rideId}/{artifactId}` | Delete a ride artifact | [artifacts/delete_ride_artifact.py](../../src/functions/artifacts/delete_ride_artifact.py) | [Artifacts](#artifacts) | [Example](#delete-ride-artifact) | ✅ | ❌ |
| Artifacts | GET | `/v1/tours/{tourId}/artifacts` | Get tour artifacts manifest | [artifacts/get_tour_artifacts.py](../../src/functions/artifacts/get_tour_artifacts.py) | [Artifacts](#artifacts) | [Example](#get-tour-artifacts) | ✅ | ✅ |
| Artifacts | GET | `/v1/tours/{tourId}/rides/{rideId}/artifacts` | Get ride artifacts manifest | [artifacts/get_ride_artifacts.py](../../src/functions/artifacts/get_ride_artifacts.py) | [Artifacts](#artifacts) | [Example](#get-ride-artifacts) | ✅ | ✅ |
| Rides | GET | `/v1/tours/{tourId}/rides/today` | Get today's ride | [rides/get_todays_ride.py](../../src/functions/rides/get_todays_ride.py) | [Rides](#rides) | [Example](#get-todays-ride) | ✅ | ✅ |
| Rides | GET | `/v1/tours/{tourId}/rides` | List rides | [rides/list_rides.py](../../src/functions/rides/list_rides.py) | [Rides](#rides) | [Example](#list-rides) | ✅ | ✅ |
| Rides | GET | `/v1/tours/{tourId}/rides/{rideId}` | Get ride | [rides/get_ride.py](../../src/functions/rides/get_ride.py) | [Rides](#rides) | [Example](#get-ride) | ✅ | ✅ |
| Rides | POST | `/v1/tours/{tourId}/rides` | Create ride | [rides/create_ride.py](../../src/functions/rides/create_ride.py) | [Rides](#rides) | [Example](#create-ride) | ✅ | ❌ |
| Rides | PUT | `/v1/tours/{tourId}/rides/{rideId}` | Update ride | [rides/update_ride.py](../../src/functions/rides/update_ride.py) | [Rides](#rides) | [Example](#update-ride) | ✅ | ❌ |
| Rides | POST | `/v1/tours/{tourId}/rides/{rideId}/stages/{stageNumber}/pitstop/open` | Open pit stop stage | [rides/open_pit_stop.py](../../src/functions/rides/open_pit_stop.py) | [Rides](#rides) | [Example](#open-pit-stop) | ✅ | ❌ |
| Rides | POST | `/v1/tours/{tourId}/rides/{rideId}/stages/{stageNumber}/pitstop/close` | Close pit stop stage | [rides/close_pit_stop.py](../../src/functions/rides/close_pit_stop.py) | [Rides](#rides) | [Example](#close-pit-stop) | ✅ | ❌ |
| Rides | POST | `/v1/tours/{tourId}/rides/open` | Open today's ride | [rides/open_ride.py](../../src/functions/rides/open_ride.py) | [Rides](#rides) | [Example](#open-todays-ride) | ✅ | ❌ |
| Rides | POST | `/v1/tours/{tourId}/rides/start` | Start today's ride | [rides/start_ride.py](../../src/functions/rides/start_ride.py) | [Rides](#rides) | [Example](#start-todays-ride) | ✅ | ❌ |
| Rides | POST | `/v1/tours/{tourId}/rides/{rideId}/close` | Close ride | [rides/close_ride.py](../../src/functions/rides/close_ride.py) | [Rides](#rides) | [Example](#close-ride) | ✅ | ❌ |
| Check-Ins | POST | `/v1/tours/{tourId}/checkins` | Create check-in | [checkins/create_checkin.py](../../src/functions/checkins/create_checkin.py) | [Check-Ins](#check-ins) | [Example](#create-check-in) | ✅ | ❌ |
| Check-Ins | GET | `/v1/tours/{tourId}/rides/{rideId}/checkins` | List ride check-ins | [checkins/get_ride_checkins.py](../../src/functions/checkins/get_ride_checkins.py) | [Check-Ins](#check-ins) | [Example](#list-ride-check-ins) | ✅ | ❌ |
| Check-Ins | GET | `/v1/tours/{tourId}/riders/{riderId}/checkins` | List all check-ins for a rider | [checkins/get_rider_checkins.py](../../src/functions/checkins/get_rider_checkins.py) | [Check-Ins](#check-ins) | [Example](#list-rider-check-ins) | ✅ | ✅ |
| Check-Ins | GET | `/v1/tours/{tourId}/riders/{riderId}/rides/{rideNo}/checkins` | List rider check-ins for a ride number | [checkins/get_rider_ride_checkins.py](../../src/functions/checkins/get_rider_ride_checkins.py) | [Check-Ins](#check-ins) | [Example](#list-rider-check-ins-for-ride-number) | ✅ | ✅ |
| Check-Ins | POST | `/v1/tours/{tourId}/rides/{rideId}/checkins/{checkInId}/cancel` | Cancel check-in (special update) | [checkins/cancel_checkin.py](../../src/functions/checkins/cancel_checkin.py) | [Check-Ins](#check-ins) | [Example](#cancel-check-in) | ✅ | ❌ |
| Check-Ins | POST | `/v1/tours/{tourId}/rides/{rideId}/self-checkins` | Create a check-in as the signed-in rider | [checkins/self_checkin.py](../../src/functions/checkins/self_checkin.py) | [Check-Ins](#check-ins) | [Example](#rider-self-check-in) | ❌ | ✅ |
| Check-Ins | POST | `/v1/tours/{tourId}/rides/{rideId}/self-checkins/{checkInId}/cancel` | Cancel an eligible check-in owned by the signed-in rider | [checkins/cancel_self_checkin.py](../../src/functions/checkins/cancel_self_checkin.py) | [Check-Ins](#check-ins) | [Example](#cancel-rider-self-check-in) | ❌ | ✅ |
| Check-Ins | GET | `/v1/tours/{tourId}/rides/{rideId}/dashboard` | Get dashboard payload | [checkins/get_dashboard_data.py](../../src/functions/checkins/get_dashboard_data.py) | [Check-Ins](#check-ins) | [Example](#get-ride-dashboard) | ✅ | ❌ |
| Check-Ins | GET | `/v1/tours/{tourId}/rides/{rideId}/dashboard/progress` | Get lightweight dashboard progress payload | [checkins/get_dashboard_progress.py](../../src/functions/checkins/get_dashboard_progress.py) | [Check-Ins](#check-ins) | [Example](#get-ride-dashboard-progress) | ✅ | ❌ |
| Check-Ins | GET | `/v1/tours/{tourId}/rides/{rideId}/riders/{riderId}/details` | Get rider popup details for selected ride | [riders/get_rider_ride_details.py](../../src/functions/riders/get_rider_ride_details.py) | [Check-Ins](#check-ins) | [Example](#get-rider-ride-details) | ✅ | ❌ |
| Events | GET | `/v1/tours/{tourId}/events` | List event definitions | [events/list_events.py](../../src/functions/events/list_events.py) | [Events](#events) | [Example](#list-events) | ✅ | ✅ |
| Events | GET | `/v1/tours/{tourId}/events/{eventId}` | Get event definition | [events/get_event.py](../../src/functions/events/get_event.py) | [Events](#events) | [Example](#get-event) | ✅ | ✅ |
| Events | POST | `/v1/tours/{tourId}/events` | Create event definition | [events/create_event.py](../../src/functions/events/create_event.py) | [Events](#events) | [Example](#create-event) | ✅ | ❌ |
| Events | PUT | `/v1/tours/{tourId}/events/{eventId}` | Update event definition | [events/update_event.py](../../src/functions/events/update_event.py) | [Events](#events) | [Example](#update-event) | ✅ | ❌ |
| Events | GET | `/v1/tours/{tourId}/events/{eventId}/occurrences` | List occurrences | [events/list_occurrences.py](../../src/functions/events/list_occurrences.py) | [Events](#events) | [Example](#list-occurrences) | ✅ | ✅ |
| Events | GET | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}` | Get occurrence | [events/get_occurrence.py](../../src/functions/events/get_occurrence.py) | [Events](#events) | [Example](#get-occurrence) | ✅ | ✅ |
| Events | POST | `/v1/tours/{tourId}/events/{eventId}/occurrences` | Create occurrence | [events/create_occurrence.py](../../src/functions/events/create_occurrence.py) | [Events](#events) | [Example](#create-occurrence) | ✅ | ❌ |
| Events | PUT | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}` | Update occurrence | [events/update_occurrence.py](../../src/functions/events/update_occurrence.py) | [Events](#events) | [Example](#update-occurrence) | ✅ | ❌ |
| Events | GET | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/activity-overrides` | Get activity overrides | [events/get_activity_overrides.py](../../src/functions/events/get_activity_overrides.py) | [Events](#events) | [Example](#get-activity-overrides) | ✅ | ❌ |
| Events | PUT | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/activity-overrides` | Update activity overrides | [events/update_activity_overrides.py](../../src/functions/events/update_activity_overrides.py) | [Events](#events) | [Example](#update-activity-override) | ✅ | ❌ |
| Events | POST | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/start` | Start occurrence | [events/start_occurrence.py](../../src/functions/events/start_occurrence.py) | [Events](#events) | [Example](#start-occurrence) | ✅ | ❌ |
| Events | POST | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/complete` | Complete occurrence | [events/complete_occurrence.py](../../src/functions/events/complete_occurrence.py) | [Events](#events) | [Example](#complete-occurrence) | ✅ | ❌ |
| Events | POST | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/cancel` | Cancel occurrence | [events/cancel_occurrence.py](../../src/functions/events/cancel_occurrence.py) | [Events](#events) | [Example](#cancel-occurrence) | ✅ | ❌ |
| Events | POST | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/records` | Create activity record | [events/create_activity_record.py](../../src/functions/events/create_activity_record.py) | [Events](#events) | [Example](#create-activity-record) | ✅ | ❌ |
| Events | POST | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/records/{recordId}/cancel` | Cancel activity record | [events/cancel_activity_record.py](../../src/functions/events/cancel_activity_record.py) | [Events](#events) | [Example](#cancel-activity-record) | ✅ | ❌ |
| Events | POST | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/registration` | Register the signed-in rider | [events/register_self.py](../../src/functions/events/register_self.py) | [Events](#events) | [Example](#rider-event-registration) | ❌ | ✅ |
| Events | DELETE | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/registration` | Unregister the signed-in rider | [events/unregister_self.py](../../src/functions/events/unregister_self.py) | [Events](#events) | [Example](#rider-event-unregistration) | ❌ | ✅ |
| Events | GET | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/registrations` | List occurrence registrations | [events/list_registrations.py](../../src/functions/events/list_registrations.py) | [Events](#events) | [Example](#list-event-registrations) | ✅ | ❌ |
| Events | PUT | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/registrations/{riderId}` | Register a rider as staff | [events/staff_register_rider.py](../../src/functions/events/staff_register_rider.py) | [Events](#events) | [Example](#staff-register-event-rider) | ✅ | ❌ |
| Events | DELETE | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/registrations/{riderId}` | Unregister a rider as staff | [events/staff_unregister_rider.py](../../src/functions/events/staff_unregister_rider.py) | [Events](#events) | [Example](#staff-unregister-event-rider) | ✅ | ❌ |
| Events | POST | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/self-records` | Record an activity as the signed-in rider | [events/create_self_record.py](../../src/functions/events/create_self_record.py) | [Events](#events) | [Example](#rider-self-record) | ❌ | ✅ |
| Events | POST | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/self-records/{recordId}/cancel` | Cancel the signed-in rider's activity record | [events/cancel_self_record.py](../../src/functions/events/cancel_self_record.py) | [Events](#events) | [Example](#cancel-rider-self-record) | ❌ | ✅ |
| Events | GET | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/dashboard` | Get event dashboard | [events/get_event_dashboard.py](../../src/functions/events/get_event_dashboard.py) | [Events](#events) | [Example](#get-event-dashboard) | ✅ | ❌ |
| Events | GET | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/dashboard/progress` | Get event dashboard progress | [events/get_event_dashboard_progress.py](../../src/functions/events/get_event_dashboard_progress.py) | [Events](#events) | [Example](#get-event-dashboard-progress) | ✅ | ❌ |
| Events | GET | `/v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/reconciliation` | Get event reconciliation payload | [events/get_reconciliation.py](../../src/functions/events/get_reconciliation.py) | [Events](#events) | [Example](#get-event-reconciliation) | ✅ | ❌ |
| Events | GET | `/v1/tours/{tourId}/events/bootstrap` | Get caller-aware event bootstrap payload | [events/get_bootstrap.py](../../src/functions/events/get_bootstrap.py) | [Events](#events) | [Example](#get-event-bootstrap) | ✅ | ✅ |
| Events | GET | `/v1/tours/{tourId}/riders/{riderId}/events/progress` | Get rider event progress | [events/get_rider_progress.py](../../src/functions/events/get_rider_progress.py) | [Events](#events) | [Example](#get-rider-event-progress) | ✅ | ✅ |
| Applicants | GET | `/v1/tours/{tourId}/applicants` | List tour applicants | [applicants/list_applicants.py](../../src/functions/applicants/list_applicants.py) | [Tour Registration](#tour-registration) | [Example](#list-tour-applicants) | ✅ | ❌ |
| Applicants | GET | `/v1/tours/{tourId}/applicants/{preRegistrationId}` | Get tour applicant | [applicants/get_applicant.py](../../src/functions/applicants/get_applicant.py) | [Tour Registration](#tour-registration) | [Example](#get-tour-applicant) | ✅ | ❌ |
| Applicants | GET | `/v1/tours/{tourId}/applicants/me` | Get the signed-in rider's application | [applicants/get_my_application.py](../../src/functions/applicants/get_my_application.py) | [Tour Registration](#tour-registration) | [Example](#get-my-application) | ❌ | ✅ |
| Hotels | GET | `/v1/tours/{tourId}/hotels` | List hotels | [hotels/list_hotels.py](../../src/functions/hotels/list_hotels.py) | [Hotels](#hotels) | [Example](#list-hotels) | ✅ | ❌ |
| Hotels | POST | `/v1/tours/{tourId}/hotels` | Create hotel | [hotels/create_hotel.py](../../src/functions/hotels/create_hotel.py) | [Hotels](#hotels) | [Example](#create-hotel) | ✅ | ❌ |
| Hotels | PUT | `/v1/tours/{tourId}/hotels/{hotelId}` | Update hotel | [hotels/update_hotel.py](../../src/functions/hotels/update_hotel.py) | [Hotels](#hotels) | [Example](#update-hotel) | ✅ | ❌ |
| Hotels | GET | `/v1/tours/{tourId}/hotelstays` | List hotel stays by date | [hotels/get_hotel_stays_by_date.py](../../src/functions/hotels/get_hotel_stays_by_date.py) | [Hotels](#hotels) | [Example](#list-hotel-stays-by-date) | ✅ | ❌ |
| Hotels | GET | `/v1/tours/{tourId}/riders/{riderId}/hotelstays` | List hotel stays for a rider | [hotels/get_hotel_stays_by_rider.py](../../src/functions/hotels/get_hotel_stays_by_rider.py) | [Hotels](#hotels) | [Example](#list-hotel-stays-for-rider) | ✅ | ✅ |
| Hotels | GET | `/v1/tours/{tourId}/hotels/{hotelId}/hotelstays` | List hotel stays for a hotel (optionally by date) | [hotels/get_hotel_stays_by_hotel.py](../../src/functions/hotels/get_hotel_stays_by_hotel.py) | [Hotels](#hotels) | [Example](#list-hotel-stays-for-hotel) | ✅ | ❌ |
| Hotels | PUT | `/v1/tours/{tourId}/hotelstays/{stayDate}/{riderId}` | Upsert a single-night room allocation | [hotels/update_hotel_stay.py](../../src/functions/hotels/update_hotel_stay.py) | [Hotels](#hotels) | [Example](#upsert-hotel-stay) | ✅ | ❌ |
| Hotels | POST | `/v1/tours/{tourId}/hotelstays/uploads/presign` | Generate upload URL for hotel allocations CSV | [hotels/presign_upload.py](../../src/functions/hotels/presign_upload.py) | [Hotels](#hotels) | [Example](#presign-hotel-allocation-upload) | ✅ | ❌ |
| Hotels | GET | `/v1/tours/{tourId}/hotelstays/uploads/{uploadId}` | Get hotel allocation upload status | [hotels/get_upload_status.py](../../src/functions/hotels/get_upload_status.py) | [Hotels](#hotels) | [Example](#get-hotel-allocation-upload-status) | ✅ | ❌ |
| Users | GET | `/v1/users/me` | Get current user claims | [users/get_current_user.py](../../src/functions/users/get_current_user.py) | [Users](#users) | [Example](#get-current-user) | ✅ | ✅ |
| Users | GET | `/v1/users/cognito` | List Cognito users with only `sub` and `name` | [users/list_cognito_users.py](../../src/functions/users/list_cognito_users.py) | [Users](#users) | [Example](#list-cognito-users) | ✅ | ❌ |
| Users | GET | `/v1/tours/{tourId}/users` | List tour users | [users/list_tour_users.py](../../src/functions/users/list_tour_users.py) | [Users](#users) | [Example](#list-tour-users) | ✅ | ❌ |
| Users | GET | `/v1/tours/{tourId}/users/me` | Get current user's Tour specific details | [users/get_current_tour_user.py](../../src/functions/users/get_current_tour_user.py) | [Users](#users) | [Example](#get-current-tour-user) | ✅ | ❌ |
| Users | POST | `/v1/tours/{tourId}/users` | Create a tour-scoped user assignment | [users/create_tour_user.py](../../src/functions/users/create_tour_user.py) | [Users](#users) | [Example](#create-tour-user) | ✅ | ❌ |
| Users | PUT | `/v1/tours/{tourId}/users/{userId}` | Update a tour-scoped user assignment | [users/update_tour_user.py](../../src/functions/users/update_tour_user.py) | [Users](#users) | [Example](#update-tour-user) | ✅ | ❌ |
| Admin UserMgmt | GET | `/v1/admin/usermgmt/roles` | List assignable Cognito groups | [users/list_role_groups.py](../../src/functions/users/list_role_groups.py) | [Admin User Management](#admin-user-management) | [Example](#list-role-groups) | ✅ | ❌ |
| Admin UserMgmt | GET | `/v1/admin/usermgmt/users` | List Cognito users with roles | [users/list_managed_users.py](../../src/functions/users/list_managed_users.py) | [Admin User Management](#admin-user-management) | [Example](#list-managed-users) | ✅ | ❌ |
| Admin UserMgmt | POST | `/v1/admin/usermgmt/users` | Create Cognito user and assign roles | [users/create_managed_user.py](../../src/functions/users/create_managed_user.py) | [Admin User Management](#admin-user-management) | [Example](#create-managed-user) | ✅ | ❌ |
| Admin UserMgmt | POST | `/v1/admin/usermgmt/users/{cognitoUserId}/enable` | Enable Cognito user | [users/enable_managed_user.py](../../src/functions/users/enable_managed_user.py) | [Admin User Management](#admin-user-management) | [Example](#enable-managed-user) | ✅ | ❌ |
| Admin UserMgmt | POST | `/v1/admin/usermgmt/users/{cognitoUserId}/disable` | Disable Cognito user | [users/disable_managed_user.py](../../src/functions/users/disable_managed_user.py) | [Admin User Management](#admin-user-management) | [Example](#disable-managed-user) | ✅ | ❌ |
| Admin UserMgmt | DELETE | `/v1/admin/usermgmt/users/{cognitoUserId}` | Delete Cognito user | [users/delete_managed_user.py](../../src/functions/users/delete_managed_user.py) | [Admin User Management](#admin-user-management) | [Example](#delete-managed-user) | ✅ | ❌ |
| Admin UserMgmt | PUT | `/v1/admin/usermgmt/users/{cognitoUserId}` | Update Cognito profile and roles | [users/update_managed_user.py](../../src/functions/users/update_managed_user.py) | [Admin User Management](#admin-user-management) | [Example](#update-managed-user) | ✅ | ❌ |
| Admin Profile Config | GET | `/v1/admin/config/{configType}` | List rider profile and ID sequence configuration entries | [config/get_admin_config.py](../../src/functions/config/get_admin_config.py) | [Admin profile-config APIs](#admin-profile-config-apis-tourdataapi-administrator) | — | ✅ | ❌ |
| Admin Riders | GET | `/v1/admin/riders/profiles` | Search rider profiles for personal-code administration | [riders/search_rider_profiles.py](../../src/functions/riders/search_rider_profiles.py) | [Tour Registration](#tour-registration) | [Example](#search-rider-profiles) | ✅ | ❌ |
| Admin Riders | PUT | `/v1/admin/riders/profile/{profileId}/personal-code` | Set or clear a profile's personal code | [riders/update_personal_code.py](../../src/functions/riders/update_personal_code.py) | [Tour Registration](#tour-registration) | [Example](#update-personal-code) | ✅ | ❌ |
| Admin Profile Config | PUT | `/v1/admin/config/{configType}/{configId}` | Create or update a rider profile configuration entry | [config/put_admin_config.py](../../src/functions/config/put_admin_config.py) | [Admin profile-config APIs](#admin-profile-config-apis-tourdataapi-administrator) | — | ✅ | ❌ |
| Notifications | POST | `/v1/notifications/devices` | Register/refresh current user device token | [notifications/register_device.py](../../src/functions/notifications/register_device.py) | [Notifications](#notifications) | [Example](#register-device) | ✅ | ✅ |
| Notifications | DELETE | `/v1/notifications/devices/{token}` | Delete current user device token | [notifications/delete_device.py](../../src/functions/notifications/delete_device.py) | [Notifications](#notifications) | [Example](#delete-device) | ✅ | ✅ |
| Notifications | GET | `/v1/notifications` | List inbox notifications | [notifications/get_notifications.py](../../src/functions/notifications/get_notifications.py) | [Notifications](#notifications) | [Example](#list-notifications) | ✅ | ✅ |
| Notifications | GET | `/v1/notifications/unread-count` | Get unread count | [notifications/get_unread_count.py](../../src/functions/notifications/get_unread_count.py) | [Notifications](#notifications) | [Example](#get-unread-count) | ✅ | ✅ |
| Notifications | PUT | `/v1/notifications/read` | Mark inbox as read up to timestamp | [notifications/mark_read.py](../../src/functions/notifications/mark_read.py) | [Notifications](#notifications) | [Example](#mark-notifications-read) | ✅ | ✅ |
| Notifications | POST | `/v1/notifications` | Trigger manual announcement via rule | [notifications/send_notification.py](../../src/functions/notifications/send_notification.py) | [Notifications](#notifications) | [Example](#create-notification-manual-announce) | ✅ | ❌ |
| Notifications | POST | `/v1/notifications/reminders` | Trigger a ride, event or applicant-activity reminder | [notifications/send_reminder.py](../../src/functions/notifications/send_reminder.py) | [Notifications](#notifications) | [Example](#send-check-in-reminder) | ✅ | ❌ |
| Notifications | GET | `/v1/admin/notification-rules` | List notification rules | [notifications/list_rules.py](../../src/functions/notifications/list_rules.py) | [Notifications](#notifications) | [Example](#list-notification-rules) | ✅ | ❌ |
| Notifications | GET | `/v1/admin/notification-rules/{ruleId}` | Get notification rule | [notifications/get_rule.py](../../src/functions/notifications/get_rule.py) | [Notifications](#notifications) | [Example](#get-notification-rule) | ✅ | ❌ |
| Notifications | POST | `/v1/admin/notification-rules` | Create notification rule | [notifications/create_rule.py](../../src/functions/notifications/create_rule.py) | [Notifications](#notifications) | [Example](#create-notification-rule) | ✅ | ❌ |
| Notifications | PUT | `/v1/admin/notification-rules/{ruleId}` | Update notification rule | [notifications/update_rule.py](../../src/functions/notifications/update_rule.py) | [Notifications](#notifications) | [Example](#update-notification-rule) | ✅ | ❌ |
| Notifications | DELETE | `/v1/admin/notification-rules/{ruleId}` | Delete notification rule | [notifications/delete_rule.py](../../src/functions/notifications/delete_rule.py) | [Notifications](#notifications) | [Example](#delete-notification-rule) | ✅ | ❌ |
| Notifications (legacy) | GET | `/v1/tours/{tourId}/notifications` | Legacy per-tour notification list; unsupported by the current table schema | [notifications/list_notifications.py](../../src/functions/notifications/list_notifications.py) | [Notifications](#notifications) | — | ✅ | ✅ |
| Notifications (legacy) | POST | `/v1/tours/{tourId}/notifications` | Legacy per-tour notification creation; unsupported by the current table schema | [notifications/create_notification.py](../../src/functions/notifications/create_notification.py) | [Notifications](#notifications) | — | ✅ | ✅ |
| Notifications (legacy) | PUT | `/v1/tours/{tourId}/notifications/{notificationId}` | Legacy per-tour read-state update; unsupported by the current table schema | [notifications/update_notification.py](../../src/functions/notifications/update_notification.py) | [Notifications](#notifications) | — | ✅ | ❌ |
| Payments | GET | `/v1/payments/config` | Get the payment switch, mode and merchant display name | [payments/get_payment_config.py](../../src/functions/payments/get_payment_config.py) | [Payments](#payments) | [Example](#get-payment-config) | ✅ | ✅ |
| Payments | POST | `/v1/tours/{tourId}/payments/orders` | Start paying for an activity | [payments/create_payment_order.py](../../src/functions/payments/create_payment_order.py) | [Payments](#payments) | [Example](#create-activity-payment-order) | ❌ | ✅ |
| Payments | POST | `/v1/tours/{tourId}/payments/orders/{orderId}/attempts` | Pay a request, or retry a payment | [payments/create_payment_attempt.py](../../src/functions/payments/create_payment_attempt.py) | [Payments](#payments) | [Example](#create-payment-attempt) | ❌ | ✅ |
| Payments | GET | `/v1/tours/{tourId}/payments/orders/{orderId}` | Get one order (rider: own; management: with timeline) | [payments/get_my_payment_order.py](../../src/functions/payments/get_my_payment_order.py), [payments/get_payment_order.py](../../src/functions/payments/get_payment_order.py) | [Payments](#payments) | [Example](#get-payment-order) | ✅ | ✅ |
| Payments | GET | `/v1/tours/{tourId}/payments/me` | List the rider's orders for a tour | [payments/list_my_tour_payments.py](../../src/functions/payments/list_my_tour_payments.py) | [Payments](#payments) | [Example](#list-my-tour-payments) | ❌ | ✅ |
| Payments | GET | `/v1/payments/me` | List the rider's orders across tours | [payments/list_my_payments.py](../../src/functions/payments/list_my_payments.py) | [Payments](#payments) | [Example](#list-my-payments) | ❌ | ✅ |
| Payments | POST | `/v1/payments/mock/simulate` | Drive a mock gateway outcome (dev and test) | [payments/mock_simulate.py](../../src/functions/payments/mock_simulate.py) | [Payments](#payments) | [Example](#simulate-mock-payment) | ✅ | ✅ |
| Payments | GET | `/v1/payments/settings` | Get payment settings | [payments/get_payment_settings.py](../../src/functions/payments/get_payment_settings.py) | [Payments](#payments) | [Example](#get-payment-settings) | ✅ | ❌ |
| Payments | PUT | `/v1/payments/settings` | Update payment settings (switch, mode, tuning) | [payments/put_payment_settings.py](../../src/functions/payments/put_payment_settings.py) | [Payments](#payments) | [Example](#update-payment-settings) | ✅ | ❌ |
| Payments | GET | `/v1/payments/merchant` | Get the merchant account and credential status | [payments/get_payment_merchant.py](../../src/functions/payments/get_payment_merchant.py) | [Payments](#payments) | [Example](#get-payment-merchant) | ✅ | ❌ |
| Payments | PUT | `/v1/payments/merchant` | Update the merchant account | [payments/put_payment_merchant.py](../../src/functions/payments/put_payment_merchant.py) | [Payments](#payments) | [Example](#update-payment-merchant) | ✅ | ❌ |
| Payments | PUT | `/v1/tours/{tourId}/payments/enabled` | Enable or disable payments for a tour | [payments/set_tour_payments_enabled.py](../../src/functions/payments/set_tour_payments_enabled.py) | [Payments](#payments) | [Example](#set-tour-payments-enabled) | ✅ | ❌ |
| Payments | GET | `/v1/tours/{tourId}/payments/summary` | Get payment totals for a tour | [payments/get_payment_summary.py](../../src/functions/payments/get_payment_summary.py) | [Payments](#payments) | [Example](#get-payment-summary) | ✅ | ❌ |
| Payments | GET | `/v1/tours/{tourId}/payments/orders` | List and search a tour's orders | [payments/list_payment_orders.py](../../src/functions/payments/list_payment_orders.py) | [Payments](#payments) | [Example](#list-payment-orders) | ✅ | ❌ |
| Payments | GET | `/v1/tours/{tourId}/payments/export` | Export a tour's orders as CSV | [payments/export_payment_orders.py](../../src/functions/payments/export_payment_orders.py) | [Payments](#payments) | [Example](#export-payment-orders) | ✅ | ❌ |
| Payments | POST | `/v1/tours/{tourId}/payments/offline-payments` | Record a cash or bank-transfer payment | [payments/record_offline_payment.py](../../src/functions/payments/record_offline_payment.py) | [Payments](#payments) | [Example](#record-offline-payment) | ✅ | ❌ |
| Payments | POST | `/v1/tours/{tourId}/payments/requests` | Request a payment from participants | [payments/create_payment_requests.py](../../src/functions/payments/create_payment_requests.py) | [Payments](#payments) | [Example](#create-payment-requests) | ✅ | ❌ |
| Payments | POST | `/v1/tours/{tourId}/payments/requests/{orderId}/cancel` | Cancel an unpaid request | [payments/cancel_payment_request.py](../../src/functions/payments/cancel_payment_request.py) | [Payments](#payments) | [Example](#cancel-payment-request) | ✅ | ❌ |
| Payments | POST | `/v1/tours/{tourId}/payments/reminders` | Send a payment due reminder | [payments/send_payment_reminder.py](../../src/functions/payments/send_payment_reminder.py) | [Payments](#payments) | [Example](#send-payment-reminder) | ✅ | ❌ |
| Payments | POST | `/v1/tours/{tourId}/payments/orders/{orderId}/refunds` | Refund all or part of a payment | [payments/create_payment_refund.py](../../src/functions/payments/create_payment_refund.py) | [Payments](#payments) | [Example](#create-refund) | ✅ | ❌ |
| Payments | POST | `/v1/tours/{tourId}/payments/orders/{orderId}/refunds/{refundId}/retry` | Retry a failed gateway refund | [payments/retry_payment_refund.py](../../src/functions/payments/retry_payment_refund.py) | [Payments](#payments) | [Example](#retry-refund) | ✅ | ❌ |
| Payments | GET | `/v1/payments/exceptions` | List cases that need an organizer | [payments/list_payment_exceptions.py](../../src/functions/payments/list_payment_exceptions.py) | [Payments](#payments) | [Example](#list-payment-exceptions) | ✅ | ❌ |
| Payments | POST | `/v1/payments/exceptions/{exceptionId}/resolve` | Resolve an exception with a note | [payments/resolve_payment_exception.py](../../src/functions/payments/resolve_payment_exception.py) | [Payments](#payments) | [Example](#resolve-payment-exception) | ✅ | ❌ |
| Payments | GET | `/v1/payments/settlements` | List gateway settlements | [payments/list_settlements.py](../../src/functions/payments/list_settlements.py) | [Payments](#payments) | [Example](#list-settlements) | ✅ | ❌ |
| Payments | GET | `/v1/payments/settlements/{settlementId}` | Get a settlement with its lines | [payments/get_settlement.py](../../src/functions/payments/get_settlement.py) | [Payments](#payments) | [Example](#get-settlement) | ✅ | ❌ |
| Payments | GET | `/v1/payments/bank-formats` | List bank CSV formats | [payments/list_bank_formats.py](../../src/functions/payments/list_bank_formats.py) | [Payments](#payments) | [Example](#list-bank-formats) | ✅ | ❌ |
| Payments | PUT | `/v1/payments/bank-formats/{formatId}` | Create or update a bank CSV format | [payments/put_bank_format.py](../../src/functions/payments/put_bank_format.py) | [Payments](#payments) | [Example](#update-bank-format) | ✅ | ❌ |
| Payments | POST | `/v1/payments/bank-uploads` | Get an upload URL for a bank statement | [payments/presign_bank_upload.py](../../src/functions/payments/presign_bank_upload.py) | [Payments](#payments) | [Example](#create-bank-upload) | ✅ | ❌ |
| Payments | GET | `/v1/payments/bank-uploads` | List bank statement uploads | [payments/list_bank_uploads.py](../../src/functions/payments/list_bank_uploads.py) | [Payments](#payments) | [Example](#list-bank-uploads) | ✅ | ❌ |
| Payments | GET | `/v1/payments/bank-uploads/{uploadId}` | Get upload status and row errors | [payments/get_bank_upload.py](../../src/functions/payments/get_bank_upload.py) | [Payments](#payments) | [Example](#get-bank-upload) | ✅ | ❌ |
| Payments | GET | `/v1/payments/bank-lines` | List bank statement lines | [payments/list_bank_lines.py](../../src/functions/payments/list_bank_lines.py) | [Payments](#payments) | [Example](#list-bank-lines) | ✅ | ❌ |
| Payments | POST | `/v1/payments/bank-lines/{lineId}/match` | Match a line manually or confirm a suggestion | [payments/match_bank_line.py](../../src/functions/payments/match_bank_line.py) | [Payments](#payments) | [Example](#match-bank-line) | ✅ | ❌ |
| Payments | POST | `/v1/payments/bank-lines/{lineId}/unmatch` | Undo a match | [payments/unmatch_bank_line.py](../../src/functions/payments/unmatch_bank_line.py) | [Payments](#payments) | [Example](#unmatch-bank-line) | ✅ | ❌ |
| Payments | POST | `/v1/payments/bank-lines/{lineId}/ignore` | Ignore a line with a reason | [payments/ignore_bank_line.py](../../src/functions/payments/ignore_bank_line.py) | [Payments](#payments) | [Example](#ignore-bank-line) | ✅ | ❌ |
| Payments | GET | `/v1/payments/reconciliation/report` | Get the reconciliation report | [payments/get_reconciliation_report.py](../../src/functions/payments/get_reconciliation_report.py) | [Payments](#payments) | [Example](#get-reconciliation-report) | ✅ | ❌ |
| Payments callback | POST | `/v1/payments/callbacks/{provider}` | Gateway provider webhook (public, signature-verified) | [payments/payment_callback.py](../../src/functions/payments/payment_callback.py) | [Payments](#payments) | [Example](#payment-gateway-callback) | ❌ | ❌ |

### Request Contract Tables

#### Config

| Endpoint | Path Params | Query Params | Body Attributes | Validation / Business Rules |
|---|---|---|---|---|
| `GET /v1/config` | None | `configType` (optional) | None | `configType` accepts `ALL` (default when omitted), any single config type (e.g. `ID_CODE_FORMAT`, `ID_CODE_TYPE`, `ARTIFACTS`, `HOTEL_UPLOAD`), or a comma-separated list of types; values are normalized to uppercase; returns enabled items only; response `data` includes both `items` and top-level `definitionsVersion`; `ALL` combined with other values returns `400 BAD_REQUEST`; returns `404 INVALID_CONFIG_TYPE` ("Missing or Invalid configType") when no enabled rows exist for the requested type(s); supports `If-None-Match` and `304 Not Modified`; the `PAYMENT` and `BANK_CSV_FORMAT` types are never returned (they are served only by the permission-checked [payment APIs](#payments)) |

#### Tours

| Endpoint | Path Params | Query Params | Body Attributes | Validation / Business Rules |
|---|---|---|---|---|
| `GET /v1/tours/active` | None | None | None | No body required; returns all ACTIVE tours as `{ "tours": [...], "count": N }` (same structure as `GET /v1/tours`); returns `404 NO_ACTIVE_TOUR` when none are active; each tour always returns `selfQuitRidingAllowed` (`false` when absent in storage) |
| `GET /v1/tours/{tourId}` | `tourId` (required) | None | None | `tourId`: 3-50 chars, starts with letter/number, allowed `[a-zA-Z0-9_.-]`; always returns `selfQuitRidingAllowed` (`false` when absent in storage), `registrationOpen` (`false` unless the tour is `OPEN`), `idSequenceLocked`, `preRegistrationSeq` and `riderSeq` (read-only); `PLANNING`, `PROVISIONING` and `CANCELLED` tours return `404` to callers other than `ADMINISTRATOR` |
| `GET /v1/tours` | None | `status` (optional), `includeCancelled` (optional, default false) | None | `status` in `PLANNING, PROVISIONING, OPEN, ACTIVE, COMPLETED, ARCHIVED, CANCELLED`; `PLANNING`, `PROVISIONING` and `CANCELLED` tours are returned to `ADMINISTRATOR` only (other callers get them filtered out, so filtering on one returns an empty list); `CANCELLED` tours are left out unless `status=CANCELLED` or `includeCancelled=true`; `includeCancelled` is ignored when `status` is supplied; each tour always returns `selfQuitRidingAllowed` (`false` when absent in storage); `registrationOpen`, when present, is `false` unless the tour is `OPEN` |
| `POST /v1/tours` | None | None | Required: `tourId, name, startDate, endDate, rideCount`; Optional: `description, selfQuitRidingAllowed` (default `false`), `provisioning` | `tourId` format + uniqueness; dates `YYYY-MM-DD`; `endDate >= startDate`; `rideCount` must be a positive integer (total rides planned for the tour, may exceed the number of tour days); `selfQuitRidingAllowed` must be boolean; `provisioning` is boolean, defaults to `false`, is not stored in TourMaster, and provisions 15 tour tables only when `true`; successful provisioning sets `provisionedAt` |
| `PUT /v1/tours` | None | None | Required: `tourId`; Optional: `name, startDate, endDate, description, rideCount, status, selfQuitRidingAllowed, provisioning` | Tour must exist; `tourId` format; dates `YYYY-MM-DD`; `endDate >= startDate`; `rideCount` must be a positive integer; `status` in `PLANNING, PROVISIONING, OPEN, ACTIVE, COMPLETED, ARCHIVED, CANCELLED` (transitions are not enforced; set `OPEN` to start registration, `CANCELLED` to cancel); `selfQuitRidingAllowed` must be boolean when supplied; `provisioning` is boolean and defaults to `false`; when `provisioning=false`, only TourMaster is updated; when `provisioning=true`, provisioning is allowed only when `provisionedAt` is absent, then it creates 15 tables and sets `provisionedAt`; repeat provisioning is rejected |
| `PUT /v1/tours/{tourId}/provision` | `tourId` (required) | None | None | Tour must exist and have `provisionedAt`; reruns idempotent provisioning to create only missing or newly defined table types, including `EventRegistration`, `TourApplicant` and `Payment`; does not modify TourMaster, including `provisionedAt` |
| `POST /v1/tours/{tourId}/archive` | `tourId` (required) | `exportToS3` (optional, default true; the `Payment` table is exported even when `false`), `deleteTables` (optional, default true) | None | Tour exists; status must be `ACTIVE`, `COMPLETED` or `CANCELLED`; ARCHIVED cannot be archived again; a payment order in progress or a pending refund returns `409 PAYMENTS_NOT_SETTLED` and nothing is exported or deleted; archiving a `CANCELLED` tour appends `CANCELLED TOUR` to `description`; a failed export returns `500 ARCHIVE_EXPORT_FAILED` and stops without deleting that table or the remaining ones; run the request again to continue |

#### Riders

| Endpoint | Path Params | Query Params | Body Attributes | Validation / Business Rules |
|---|---|---|---|---|
| `POST /v1/riders/profile` | None | None | Config-driven body. Top-level keys map to CORE attributes (storage-path first, then key), optional `attributes` map for ATTRIBUTES-scope values, optional `definitionsVersion`. | Creates profile with auto-generated `profileId`; validates enabled profile definitions from AppConfig; optional attribute `null` clears value; SELECT accepts LOV value or label (case-insensitive) and stores LOV value; riders cannot write `adminOnly` attributes; duplicate email rejected (`EMAIL_ALREADY_EXISTS`); duplicate personalCode rejected (`PERSONAL_CODE_ALREADY_EXISTS`); stale `definitionsVersion` returns `409 PROFILE_DEFINITIONS_CHANGED`. |
| `POST /v1/riders/profile/{profileId}` | `profileId` (optional override route) | None | Required: `name, email, phone, emergencyContact, dateOfBirth, gender, address`; Optional: `personalCode, dietaryPreference` | Same validation as profile create; uses provided path `profileId` instead of auto-generating one; conflict on existing `profileId` returns `PROFILE_ALREADY_EXISTS` |
| `GET /v1/riders/link/{cognitoUserName}` | `cognitoUserName` (required) | None | None | Returns linked `profileId`; `404` if mapping does not exist |
| `POST /v1/riders/link/{cognitoUserName}` | `cognitoUserName` (required) | None | None | Creates mapping row with generated `profileId` UUID; duplicate `cognitoUserName` rejected (`COGNITO_USER_ALREADY_LINKED`) |
| `DELETE /v1/riders/link/{cognitoUserName}` | `cognitoUserName` (required) | None | None | Deletes mapping row; returns `404` if mapping does not exist |
| `GET /v1/riders/profile/{profileId}` | `profileId` (required) | None | None | `profileId` must exist |
| `GET /v1/profile/{profileId}/tours` | `profileId` (required) | None | None | Returns all RiderTours records for the profileId using partition key query (no `tourId` filter) |
| `GET /v1/profile/{profileId}/tours/{tourId}` | `profileId, tourId` (required) | None | None | `tourId` format: 3-50 chars, starts with letter/number, allowed `[a-zA-Z0-9_.-]`; returns one RiderTours record for the key pair |
| `PUT /v1/riders/profile/{profileId}` | `profileId` (required) | None | Partial config-driven body: submit only changed keys; optional `attributes` map; optional `definitionsVersion`. | Merges submitted values without deleting unsent keys; required checks run against merged result; top-level unknown keys return `422 UNKNOWN_OR_DISABLED_ATTRIBUTE`; `photoS3Key` must be a non-empty S3 key under `riders/{profileId}/photo/` (or legacy `profiles/{profileId}/`); stale `definitionsVersion` returns `409 PROFILE_DEFINITIONS_CHANGED`; ownership violations on RiderApi return `403 PROFILE_ACCESS_DENIED`. |
| `POST /v1/riders/profile/{profileId}/picture` | `profileId` (required) | None | Optional: `contentType` | `profileId` must exist, except for a rider uploading to their own linked profile before creating it; `contentType` in `image/jpeg, image/png`; default `image/jpeg` |
| `GET /v1/riders/profile/{profileId}/picture` | `profileId` (required) | `expiresIn` (optional) | None | `profileId` must exist and have `photoS3Key` set, else `404`; `expiresIn` is an integer between 60 and 3600 seconds, default 300; returns presigned `downloadUrl` |
| `GET /v1/tours/{tourId}/riders` | `tourId` (required) | None | None | `tourId` format rule |
| `GET /v1/tours/{tourId}/riders/names` | `tourId` (required) | None | None | Returns lightweight list with `riderId`, `name`, and `personalCode`; requires authenticated user with `READ` permission |
| `GET /v1/tours/{tourId}/riders/{riderId}` | `tourId, riderId` (required) | None | None | `tourId` format; `riderId` format `R1..R999` |
| `POST /v1/tours/{tourId}/riders/{riderId}/exit` | `tourId, riderId` (required) | None | Required: `baggageDisposition`; Optional: `note` | Updates existing row only; sets `status=EXITED`, `prevStatus=<previous status>`, `exitedAt`, `exitedBy`, and `updatedAt`; `baggageDisposition` must be `RETAINED` or `WITH_RIDER` (else `400 BAGGAGE_DISPOSITION_REQUIRED`); `note` is stored as `baggageExitNote`; returns `409 RIDER_ALREADY_EXITED` when already exited; requires `RIDER_EXIT` permission (`ADMINISTRATOR` and `SUPER_USER` only) |
| `POST /v1/tours/{tourId}/riders/{riderId}/exit/cancel` | `tourId, riderId` (required) | None | None | Valid only when current status is `EXITED`; restores `status` from `prevStatus`; removes `prevStatus`, `exitedAt`, `exitedBy`, and associated baggage-exit metadata; returns `400 INVALID_EXIT_CANCEL_INVOCATION` for non-EXITED status; requires `RIDER_EXIT` permission (`ADMINISTRATOR` and `SUPER_USER` only) |
| `POST /v1/tours/{tourId}/riders/{riderId}/baggage/release` | `tourId, riderId` (required) | None | Optional: `note` | Valid only when the rider's baggage status is `RETAINED`; transitions baggage state to `WITH_RIDER`, stores `note` as `baggageExitNote`, and records release audit metadata; requires `RIDER_EXIT` permission (`ADMINISTRATOR` and `SUPER_USER` only) |
| `GET /v1/tours/{tourId}/riders/{riderId}/statistics` | `tourId, riderId` (required) | None | None | `tourId` + `riderId` format rules; rider must exist in tour |

#### Events

| Endpoint | Path Params | Query Params | Body Attributes | Validation / Business Rules |
|---|---|---|---|---|
| `GET /v1/tours/{tourId}/events` | `tourId` (required) | None | None | Requires `READ`; returns all event definitions for the tour |
| `GET /v1/tours/{tourId}/events/{eventId}` | `tourId, eventId` (required) | None | None | Requires `READ`; `eventId` format `EVT-...`; returns `404 EVENT_NOT_FOUND` when absent |
| `POST /v1/tours/{tourId}/events` | `tourId` (required) | None | Required: `eventId, eventName, eventType, location, sequenceEnforced, defaultAllowedTypeCodes, activities, startDate, endDate`; Optional: `registrationEnabled` and `selfServiceAllowed` (both default `false`), `participantScope` (`TOUR_RIDER` default, or `APPLICANT`), `notificationConfig` | Requires `EVENT_MANAGE`; both flags must be JSON booleans when supplied; `endDate >= startDate`; `eventType` in `SINGLE, REPEATING`; each activity requires `activityId, name, sequenceNo` (optional `enabled, mandatory, allowedTypeCodes, allowOptOut, prerequisiteActivityIds, restrictToAssignedUsers, variantOptions, notes, selfServiceAllowed, effect, decisionOptions, eligibleStatuses, inputFields, opensOn, closesOn, notifyOnRecordRuleId, payment`); activity `selfServiceAllowed` is a boolean or `null`; effective permission uses the gate model (any explicit `false` at event, activity, occurrence or override denies; staff-only effects deny; otherwise the activity value, else the event value, must be `true`); activity windows must fall inside the event dates; see [Activity extensions](#activity-extensions) for effect, input and `APPLICANT` rules; validates event/activity IDs, allowed type codes (must be enabled `ID_CODE_TYPE` config), and ascending `sequenceNo`; duplicate event IDs rejected; unknown legacy fields are ignored and never stored |
| `PUT /v1/tours/{tourId}/events/{eventId}` | `tourId, eventId` (required) | None | Optional: `eventName, eventType, location, sequenceEnforced, registrationEnabled, selfServiceAllowed, defaultAllowedTypeCodes, activities, startDate, endDate, participantScope` | Requires `EVENT_MANAGE`; supplied flags must be booleans; same event/activity validations and self-service resolution as create for supplied fields; on a `REPEATING` event, changing the dates returns `409 OCCURRENCES_OUTSIDE_RANGE` when an open occurrence would fall outside them; on a `SINGLE` event the planned or active occurrence moves with the dates (see [Single events](#single-events)): `409 START_DATE_LOCKED`, `409 EVENT_TYPE_LOCKED`, `409 EVENT_UPDATE_CONFLICT`; unknown legacy fields are ignored and never stored; [payment activities](#payment-activities) that have payment orders are locked (`409 PAYMENT_LOCKED`) |
| `GET /v1/tours/{tourId}/events/{eventId}/occurrences` | `tourId, eventId` (required) | `date` (optional), `status` (optional), `activeOn` (optional `YYYY-MM-DD`) | None | Requires `READ`; lists occurrences for the event, filterable by start date, status, and `activeOn` (occurrences whose `startDate..endDate` covers the date); every item returns `startDate` and `endDate` (older occurrences read as one-day windows) |
| `GET /v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}` | `tourId, eventId, occurrenceId` (required) | None | None | Requires `READ`; `occurrenceId` format `EVT-...#YYYY-MM-DD#seq`, or `EVT-...#SINGLE#seq` for an occurrence of a `SINGLE` event; treat it as opaque |
| `POST /v1/tours/{tourId}/events/{eventId}/occurrences` | `tourId, eventId` (required) | None | Required: `startDate, endDate, seq` (`date` is accepted as the start date; when sent with `startDate` it must match); Optional: `selfServiceAllowed, linkedOccurrenceRef` | Requires `EVENT_OCCURRENCE_MANAGE`; `endDate >= startDate`, both inside the event dates; `date` is the `startDate`; on a [`SINGLE` event](#single-events) a non-cancelled occurrence returns `409 SINGLE_OCCURRENCE_EXISTS` and the dates must equal the event dates (`400 VALIDATION_ERROR`); `selfServiceAllowed` accepts a boolean or `null`; omitted or `null` leaves it unset (inherit from activity/event); duplicate occurrence rejected; `activityOverrides` cannot be set on create — use the activity-overrides endpoint below after the occurrence exists |
| `PUT /v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}` | `tourId, eventId, occurrenceId` (required) | None | Optional: `selfServiceAllowed, linkedOccurrenceRef, endDate` | Requires `EVENT_OCCURRENCE_MANAGE`; `endDate` cannot be cleared and must stay inside the event dates, and on a `SINGLE` event must equal the event `endDate`; supplied `selfServiceAllowed` accepts a boolean or `null` (remove stored override and inherit from activity/event); omission preserves the current value; rejects with `409 OCCURRENCE_CLOSED` when the occurrence is `COMPLETED`/`CANCELLED`; does not accept `date`, `seq`, or `activityOverrides` |
| `GET/PUT /v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/activity-overrides` | `tourId, eventId, occurrenceId` (required) | None | For PUT: `activityId` (required); Optional: `enabled, selfServiceAllowed, skipped, allowedTypeCodes, note, opensOn, closesOn, disabledInputOptions` | GET requires `READ`; `opensOn`/`closesOn` must fall inside the occurrence dates; `disabledInputOptions` maps a `SELECT`/`MULTI_SELECT` input key to option values switched off for this occurrence; PUT is a single-activity upsert (not a full-list replace) requiring `EVENT_OCCURRENCE_MANAGE`; payment fields (`payment`, `amountPaise`, `onSuccessStatus`) are rejected with `422 PAYMENT_NOT_OVERRIDABLE`; nullable `selfServiceAllowed` clears that override; omitting all optional fields removes the override entry |
| `POST /v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/start` | `tourId, eventId, occurrenceId` (required) | None | None | Requires `EVENT_OCCURRENCE_MANAGE`; occurrence transitions to `ACTIVE`; today (UTC) must fall inside `startDate..endDate` or returns `409 OCCURRENCE_OUTSIDE_WINDOW`; `startedAt` is always server-set, no client override; for `APPLICANT` events updates `TourMaster.registrationOpen`/`registrationEventId` |
| `POST /v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/complete` | `tourId, eventId, occurrenceId` (required) | None | None | Requires `EVENT_OCCURRENCE_MANAGE`; occurrence transitions to `COMPLETED`; `completedAt` is always server-set, no client override; for `APPLICANT` events recomputes `TourMaster.registrationOpen` |
| `POST /v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/cancel` | `tourId, eventId, occurrenceId` (required) | None | Optional: `cancelReason` | Requires `EVENT_OCCURRENCE_MANAGE`; occurrence transitions to `CANCELLED`; `cancelledAt` is always server-set, no client override; for `APPLICANT` events recomputes `TourMaster.registrationOpen` |
| `POST /v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/records` | `tourId, eventId, occurrenceId` (required) | None | Required: `activityId, method, timestamp`, and `participantId` (alias `riderId`) except for `CREATE_PARTICIPANT`; Optional: `typeCode, outcome, variantSelected, inputs`; `APPLICANT` events also: `profileId` (`CREATE_PARTICIPANT`), `decision` (`SET_STATUS`), `manualRiderId` (`ALLOCATE_RIDER_ID`), `note` | Requires `EVENT_SCAN`, or `APPLICANT_MANAGE` for `APPLICANT` events (see [Tour Registration](#tour-registration)); occurrence must be `ACTIVE`; the timestamp date must fall inside the activity window or returns `409 ACTIVITY_WINDOW_CLOSED`; `inputs` are validated against the activity `inputFields` (`422 INVALID_INPUT`); responses add `participantId`; when `registrationEnabled=true`, the rider must be registered or receives `403 RIDER_NOT_REGISTERED_FOR_EVENT`; `typeCode` is required unless `outcome=OPTED_OUT`; sequence and activity restrictions enforced; a [payment activity](#payment-activities) returns `409 USE_OFFLINE_PAYMENT` |
| `POST /v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/records/{recordId}/cancel` | `tourId, eventId, occurrenceId, recordId` (required) | None | Optional: `cancelReason` | Requires `EVENT_SCAN`, or `APPLICANT_MANAGE` for `APPLICANT` events; retains the record and marks it cancelled with audit fields; records with an applicant effect, `statusAfter` or `allocatedRiderId` return `409 EFFECT_RECORD_NOT_CANCELLABLE`; cancelling the latest `CAPTURE_INPUT` record of an applicant removes its input snapshot; a record created by a payment returns `409 PAYMENT_RECORD_NOT_CANCELLABLE` |
| `POST /v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/registration` | `tourId, eventId, occurrenceId` (required) | None | No body fields; `riderId` is resolved from the Rider API login | Requires Rider API `READ`; event registration must be enabled and occurrence `PLANNED`; returns `201` on create or `200` with the existing record when repeated |
| `DELETE /v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/registration` | `tourId, eventId, occurrenceId` (required) | None | No body fields; `riderId` is resolved from the Rider API login | Requires Rider API `READ`; same enabled/`PLANNED` checks as register; absent registration returns `404 REGISTRATION_NOT_FOUND` |
| `GET /v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/registrations` | `tourId, eventId, occurrenceId` (required) | None | None | Requires `EVENT_REGISTRATION_MANAGE`; returns registration items with rider name and audit fields; when registration is disabled returns `registrationEnabled: false`, count `0`, and an empty list |
| `PUT /v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/registrations/{riderId}` | `tourId, eventId, occurrenceId, riderId` (required) | None | None | Requires `EVENT_REGISTRATION_MANAGE`; rider must be on the tour and not `EXITED`/`WITHDRAWN`; same enabled/`PLANNED` checks; writes `source: STAFF`; repeat registration returns the existing row |
| `DELETE /v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/registrations/{riderId}` | `tourId, eventId, occurrenceId, riderId` (required) | None | None | Requires `EVENT_REGISTRATION_MANAGE`; same enabled/`PLANNED` checks; absent registration returns `404 REGISTRATION_NOT_FOUND` |
| `POST /v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/self-records` | `tourId, eventId, occurrenceId` (required) | None | Required: `activityId`; Optional: `timestamp, outcome` (default `COMPLETED`; `COMPLETED` or `OPTED_OUT`), `variantSelected`, `inputs` | Requires Rider API `SELF_CHECKIN`; caller identity supplies `riderId` (for `APPLICANT` events the caller's pre-registration ID, or the caller's `profileId` for `CREATE_PARTICIPANT`); today (UTC) must fall inside the activity window; staff-only effects are never allowed; occurrence must be `ACTIVE`; calculated activity permission must be true; enabled registration requires a registration row; reuses staff record sequence, prerequisite, opt-out, variant, and duplicate validation; method is `SELF_SERVICE`, `typeCode` is absent and no allowed-ID-type lookup is performed; completing a [payment activity](#payment-activities) returns `409 PAYMENT_REQUIRED` (opting out is unchanged) |
| `POST /v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/self-records/{recordId}/cancel` | `tourId, eventId, occurrenceId, recordId` (required) | None | Optional: `cancelReason` | Requires Rider API `SELF_CHECKIN`; record must belong to caller (applicants: their pre-registration ID), occurrence must be `ACTIVE`, and calculated activity self-service permission must remain true; staff-created own records may also be cancelled; effect records return `409 EFFECT_RECORD_NOT_CANCELLABLE` and payment records `409 PAYMENT_RECORD_NOT_CANCELLABLE` |
| `GET /v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/dashboard` | `tourId, eventId, occurrenceId` (required) | None | None | Requires `DASHBOARD`; aggregated occurrence dashboard payload (see [Get Event Dashboard](#get-event-dashboard)); `400` on invalid path IDs, `404 OCCURRENCE_NOT_FOUND`; supports `If-None-Match` and `304 Not Modified`; for `APPLICANT` events participants are the tour's applicants (registered = not `WITHDRAWN`), `pending` counts only status-eligible applicants, the summary adds `participantScope` and `statusCounts`, and rider rows add `participantId`, `allocatedRiderId` and `statusLabel` |
| `GET /v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/dashboard/progress` | `tourId, eventId, occurrenceId` (required) | None | None | Requires `DASHBOARD`; lightweight refresh contract with `eventId`, `occurrenceId`, `records`, `cancelled`, `summary`, `dataVersion`, and [`paymentPending`](#pending-payment-entries) for `PAYMENT_VIEW` (see [Get Event Dashboard Progress](#get-event-dashboard-progress)); excludes `event`, `occurrence` and `riders`; supports `If-None-Match` and `304 Not Modified` |
| `GET /v1/tours/{tourId}/events/{eventId}/occurrences/{occurrenceId}/reconciliation` | `tourId, eventId, occurrenceId` (required) | None | None | Requires `DASHBOARD`; returns `400 NOT_APPLICABLE` for `APPLICANT` events; returns `loadedCount`, `unloadedCount`, and `missingRiderIds` (riders with a bag loaded but not unloaded); only non-cancelled, non-`OPTED_OUT` records with a `typeCode` at each occurrence's last enabled activity are counted; `400 NO_LINKED_OCCURRENCE` when the occurrence has no `linkedOccurrenceRef` |
| `GET /v1/tours/{tourId}/events/bootstrap` | `tourId` (required) | None | None | Requires `READ`; event definitions include `registrationEnabled` and `participantScope`; returns occurrences whose `endDate` is today or later; each `activitySelfService` entry adds `opensOn`, `closesOn`, `windowOpen` and, for option inputs, `enabledInputOptions`, and for payment activities `payment: { amountPaise, description }`; Rider API response adds caller `registered` per occurrence and calculated `selfServiceAllowed` per activity/occurrence; for `APPLICANT` occurrences the Rider API adds `participant` (`preRegistrationId, status, statusLabel, riderId`, or `null`) and per-activity `eligible`; a rider with no `TourRider` row receives only `APPLICANT` events and empty baggage/hotel data |
| `GET /v1/tours/{tourId}/riders/{riderId}/events/progress` | `tourId, riderId` (required) | `eventId` (optional) | None | Requires `READ`; Rider API path `riderId` must match the caller or returns `403 NOT_OWN_DATA`; returns each non-cancelled record's `method` (plus `paymentOrderId` and `lateCompletion` on payment records) and effective registration status per occurrence |

#### Activity extensions

Optional activity fields (event create/update) used by the [tour registration](tour-registration.md) workflow and by `CAPTURE_INPUT` activities in either scope:

| Field | Rules |
|---|---|
| `effect` | `NONE` (default, not stored), `CAPTURE_INPUT`, `CREATE_PARTICIPANT`, `SET_STATUS`, `WITHDRAW_PARTICIPANT`, `ALLOCATE_RIDER_ID`. All but `NONE`/`CAPTURE_INPUT` require `participantScope=APPLICANT`. `SET_STATUS` and `ALLOCATE_RIDER_ID` are staff-only. |
| `decisionOptions` | `SET_STATUS` only, required: non-empty list of `{value, label, targetStatus}`; `value` 1-30 `A-Z0-9_`; `targetStatus` an applicant status. |
| `eligibleStatuses` | `APPLICANT` only: applicant statuses that may record the activity (default: all except `REGISTERED`, `WITHDRAWN`). |
| `inputFields` | Required for `CAPTURE_INPUT`; 1-10 of `{key, label, type, required, options, refAllowedStatuses, maxLength}`. `type` in `TEXT` (`maxLength` ≤ 2000, default 500), `SELECT`, `MULTI_SELECT` (`options` `{value, label}`, ≤ 30), `BOOLEAN`, `PARTICIPANT_REF` (`APPLICANT` only; value is another applicant's pre-registration ID whose status is in `refAllowedStatuses`). |
| `opensOn`, `closesOn` | Optional `YYYY-MM-DD` activity window inside the event dates. |
| `notifyOnRecordRuleId` | Optional notification rule sent to the participant's profile after a record (`APPLICANT` events). |
| `payment` | Optional `{enabled, amountPaise, description, onSuccessStatus?}`; see [Payment activities](#payment-activities). |

Rules for `participantScope=APPLICANT`: `registrationEnabled` must be false; `defaultAllowedTypeCodes` and activity `allowedTypeCodes` must be empty; at most one `CREATE_PARTICIPANT` activity, which must have the lowest `sequenceNo` and no prerequisites. `participantScope` cannot change once the event has occurrences (`409 SCOPE_LOCKED`). Repeatable effects (`SET_STATUS`, `CAPTURE_INPUT`) skip the duplicate-record check. `OPTED_OUT` is accepted only for `NONE` or `CAPTURE_INPUT` activities with `allowOptOut`.

##### Payment activities

An activity of either scope can be completed by paying for it ([design](events.md#payment-activities)).

| `payment` field | Rules |
|---|---|
| `enabled` | Required boolean. The other rules on the activity apply only when `true` |
| `amountPaise` | Required when enabled. Integer from 100 to `PAYMENT/SETTINGS.maxAmountPaise` (`50000000` until set). The maximum is checked on new and changed `payment` blocks |
| `description` | Required when enabled; 1-200 characters |
| `onSuccessStatus` | Optional, `APPLICANT` events only. A status the transition table allows from every `eligibleStatuses` value (from every default status when unset); never `REGISTERED` or `WITHDRAWN` |

Unknown fields and invalid values are `400 VALIDATION_ERROR`. An enabled payment also requires:

- `effect` `NONE` or `CAPTURE_INPUT`, no required `inputFields`, no `variantOptions` and no per-option prices (`422 PAYMENT_NOT_ALLOWED_FOR_EFFECT`): paying collects no inputs or variant.
- `selfServiceAllowed` not `false` (`422 PAYMENT_REQUIRES_SELF_SERVICE`); it is stored as `true`. The **event's** `selfServiceAllowed` must also be `true` for riders to pay: it defaults to `false`, which pauses payment like any explicit `false`.

A payment activity is recorded at most once per participant and occurrence, `CAPTURE_INPUT` included. The definition returns the read-only `paymentLockedAt` and `paymentLockedActivityIds` (activities with a payment order); changing the `payment` of a locked activity or removing the activity is `409 PAYMENT_LOCKED` (`details.activityIds`). The same code is returned when a payment starts while the definition is being saved: reload and retry.

#### Tour Registration

| Endpoint | Path Params | Query Params | Body Attributes | Validation / Business Rules |
|---|---|---|---|---|
| `GET /v1/tours/registration-open` | None | None | None | Rider API, requires `READ`; returns `{tours, count}` for provisioned `OPEN` tours with `registrationOpen=true` (`tourId, name, description, startDate, endDate, status, registrationEventId`), sorted by `startDate` |
| `GET /v1/tours/{tourId}/applicants` | `tourId` (required) | `status`, `search` (≤ 100 chars; name, email, personal code, pre-registration or Rider ID), `limit` (1-100, default 50), `nextToken` | None | TourDataApi, requires `APPLICANT_MANAGE`; returns `tourId, items, count, total, statusCounts, nextToken`; items omit `statusHistory` and add `statusLabel, name, email, personalCode, missingPersonalCode, participantRefs` (`{eventId, activityId, fieldKey, value, mutual}`) |
| `GET /v1/tours/{tourId}/applicants/{preRegistrationId}` | `tourId, preRegistrationId` (required) | None | None | TourDataApi, requires `APPLICANT_MANAGE`; full applicant including `statusHistory`; `404 APPLICANT_NOT_FOUND` |
| `GET /v1/tours/{tourId}/applicants/me` | `tourId` (required) | None | None | Rider API, requires `READ`; the caller's applicant row (resolved from the login); audit actor fields are removed and `statusHistory` keeps `status, at, source, eventId, activityId, decision`; `404 APPLICATION_NOT_FOUND` when the caller has not applied |
| `GET /v1/admin/riders/profiles` | None | `search` (≤ 100 chars; name, email, code), `missingPersonalCode` (`true`/`false`), `tourId` (applicants and riders of one tour), `limit` (1-100, default 50), `nextToken` | None | TourDataApi, requires `PERSONAL_CODE_MANAGE` (ADMINISTRATOR); returns `{items, count, nextToken}`; items contain only `profileId, name, email, personalCode, updatedAt, missingPersonalCode` |
| `PUT /v1/admin/riders/profile/{profileId}/personal-code` | `profileId` (required) | None | Required: `personalCode` (string, or `null`/empty to clear) | TourDataApi, requires `PERSONAL_CODE_MANAGE`; upper-cased and trimmed; `^[A-Z0-9]{1,20}$` and, when an enabled `SUBSTRING` `ID_CODE_FORMAT` exists, its length; unique (`409 PERSONAL_CODE_ALREADY_EXISTS`); written conditionally on the code read (`409 PROFILE_CHANGED`); sets `personalCodeUpdatedAt/By`; `404 PROFILE_NOT_FOUND`; returns the profile summary |

Applicant activities are recorded through the event record endpoints. Staff calls (`POST .../records`) on `APPLICANT` events require `APPLICANT_MANAGE`, `method=MANUAL` and no `typeCode`; rider calls use `POST .../self-records`. The tour must be provisioned and `OPEN` (`409 TOUR_NOT_IN_REGISTRATION`).

| Effect | Extra body fields | Result |
|---|---|---|
| `CREATE_PARTICIPANT` | Staff: `profileId` (required). Rider: none (caller profile). | Issues the pre-registration ID; creates the applicant (`PRE_REGISTERED`) and `RiderTours` row. `409 ALREADY_APPLIED` when the profile already applied or is a tour rider; `404 PROFILE_NOT_FOUND`. |
| `SET_STATUS` | `decision` (required, a `decisionOptions` value), `note` | Applies the option's `targetStatus`; `409 INVALID_STATUS_TRANSITION` when not allowed from the current status. |
| `WITHDRAW_PARTICIPANT` | `note` | Status `WITHDRAWN`. |
| `ALLOCATE_RIDER_ID` | `manualRiderId` (optional) | Issues the next free Rider ID (or validates the manual one: `400 INVALID_ID_FORMAT`, `409 RIDER_ID_TAKEN`), creates `TourRider` (`REGISTERED`) and sets the applicant to `REGISTERED`. |
| `CAPTURE_INPUT` | `inputs` (required per `inputFields`) | Stores the inputs; latest snapshot kept on the applicant. |

The response is `201` with the record plus `participantId` and `participant` (the updated applicant without history). Other errors: `404 APPLICATION_NOT_FOUND` (rider) / `PARTICIPANT_NOT_FOUND` (staff), `403 PARTICIPANT_STATUS_NOT_ELIGIBLE`, `403 STAFF_ONLY_ACTIVITY`, `422 INVALID_INPUT`, `422 PARTICIPANT_REF_NOT_ELIGIBLE`, `409 APPLICANT_STATUS_CHANGED`, `409 ID_SEQUENCE_EXHAUSTED`, `409 ID_SEQUENCE_CONFLICT`.

The retired `POST /v1/tours/{tourId}/riders` (temporary `PENDING-` rider IDs) is replaced by this workflow.

#### Hotels

| Endpoint | Path Params | Query Params | Body Attributes | Validation / Business Rules |
|---|---|---|---|---|
| `GET /v1/tours/{tourId}/hotels` | `tourId` (required) | None | None | Requires `READ`; lists hotel master records only |
| `POST /v1/tours/{tourId}/hotels` | `tourId` (required) | None | Required: `hotelId, name, city, address`; Optional: `contact, notes` | Requires `HOTEL_ALLOC_MANAGE`; `hotelId` format `HTL-AAA-99`; duplicate hotel rejected |
| `PUT /v1/tours/{tourId}/hotels/{hotelId}` | `tourId, hotelId` (required) | None | Optional: `name, city, address, contact, notes` | Requires `HOTEL_ALLOC_MANAGE`; updates supplied fields only |
| `GET /v1/tours/{tourId}/hotelstays` | `tourId` (required) | `date` (required) | None | Requires `READ`; returns `RoomAllocation` rows for one stay date |
| `GET /v1/tours/{tourId}/riders/{riderId}/hotelstays` | `tourId, riderId` (required) | None | None | Requires `READ`; returns hotel stays for a rider |
| `GET /v1/tours/{tourId}/hotels/{hotelId}/hotelstays` | `tourId, hotelId` (required) | `date` (optional) | None | Requires `READ`; returns hotel stays for one hotel, filtered to `date` when supplied; sorted by `roomNo`, `riderId` |
| `PUT /v1/tours/{tourId}/hotelstays/{stayDate}/{riderId}` | `tourId, stayDate, riderId` (required) | None | Required: `hotelId, roomNo`; Optional: `roomCapacity, sharingWith, checkInDate, checkOutDate` | Requires `HOTEL_ALLOC_MANAGE`; validates reciprocal sharing and room-capacity constraints |
| `POST /v1/tours/{tourId}/hotelstays/uploads/presign` | `tourId` (required) | None | None | Requires `HOTEL_ALLOC_MANAGE`; returns `uploadId`, presigned CSV upload URL, and S3 key |
| `GET /v1/tours/{tourId}/hotelstays/uploads/{uploadId}` | `tourId, uploadId` (required) | None | None | Requires `HOTEL_ALLOC_MANAGE`; returns upload processing status |

#### Users

| Endpoint | Path Params | Query Params | Body Attributes | Validation / Business Rules |
|---|---|---|---|---|
| `GET /v1/users/me` | None | None | None | Returns current JWT claims as seen by the API (`emailVerified` as boolean); returns `401` for missing/invalid claims |
| `GET /v1/users/cognito` | None | None | None | Requires `READ` (any authenticated user group); returns only `sub` and `name` per Cognito user from the management user pool |
| `GET /v1/tours/{tourId}/users` | `tourId` (required) | `role` (optional) | None | Requires `USER_LIST`; `tourId` format; `role` in `ADMINISTRATOR, SUPER_USER, HOTEL_STAFF, GUEST, RIDER`, or `PS_<n>_USER`; lists tour-scoped user assignments |
| `GET /v1/tours/{tourId}/users/me` | `tourId` (required) | None | None | Requires `READ`; returns the caller's own `User-{tourId}` record (keyed by JWT `sub`); `404 USER_NOT_FOUND` if the caller has no tour-scoped record |
| `POST /v1/tours/{tourId}/users` | `tourId` (required) | None | Required: `userId, role`; Optional: `status, assignedStage, hotelId, eventAssignments, assignedActivityIds` | Requires `USER_MANAGE`; `userId` must be a valid Cognito sub and an existing managed user (`404 USER_NOT_FOUND` otherwise); `username`/`email`/`name` are snapshotted from the Cognito profile, not taken from the request body; validates referenced hotels/events |
| `PUT /v1/tours/{tourId}/users/{userId}` | `tourId, userId` (required) | None | Optional: `username, email, name, role, status, assignedStage, hotelId, eventAssignments, assignedActivityIds` | Requires `USER_MANAGE`; validates supplied referenced hotels/events and updates only provided fields |

#### Artifacts

| Endpoint | Path Params | Query Params | Body Attributes | Validation / Business Rules |
|---|---|---|---|---|
| `POST /v1/artifacts/tour/presign-upload` | None | None | Required: `tourId, artifactId`; Optional: `contentType` (default `application/pdf`) | Requires `ARTIFACT_MANAGE`; `tourId` must exist; artifact type must be configured under `ARTIFACTS` with `category=tour`; `contentType` must be in the allow-list; upserts metadata (increments `version` on re-upload) and returns `200` with a presigned S3 `put_object` URL valid for 300 seconds |
| `POST /v1/artifacts/ride/presign-upload` | None | None | Required: `tourId, rideId, artifactId`; Optional: `contentType` (default `application/pdf`) | Requires `ARTIFACT_MANAGE`; `tourId` and `rideId` must exist; artifact type must be configured with `category=ride`; `contentType` must be in the allow-list; upserts metadata (increments `version` on re-upload) and returns `200` with a presigned `put_object` URL valid for 300 seconds |
| `DELETE /v1/artifacts/tour/{tourId}/{artifactId}` | `tourId, artifactId` (required) | None | None | Requires `ARTIFACT_MANAGE`; deletes the S3 object and corresponding `Artifacts-{tourId}` table record; returns `404` when not found |
| `DELETE /v1/artifacts/ride/{tourId}/{rideId}/{artifactId}` | `tourId, rideId, artifactId` (required) | None | None | Requires `ARTIFACT_MANAGE`; deletes the ride-scoped S3 object and metadata; returns `404` when not found |
| `GET /v1/tours/{tourId}/artifacts` | `tourId` (required) | `artifactId` (optional), `expiresIn` (optional) | None | Requires `READ` on both APIs; `tourId` must exist; returns `artifactId, s3Key, contentType, version, title, downloadUrl, expiresIn, createdAt, updatedAt`; category is `tour` by endpoint, `title` is the display name/description, and file name is derived from the final `s3Key` path component; `artifactId` filters to one item; `expiresIn` is 60-3600 seconds (default 900); empty list if none |
| `GET /v1/tours/{tourId}/rides/{rideId}/artifacts` | `tourId, rideId` (required) | `artifactId` (optional), `expiresIn` (optional) | None | Requires `READ` on both APIs; `tourId` and `rideId` must exist; returns `artifactId, s3Key, contentType, version, title, downloadUrl, expiresIn, createdAt, updatedAt`; category is `ride` by endpoint, `title` is the display name/description, and file name is derived from the final `s3Key` path component; `artifactId` filters to one item; `expiresIn` is 60-3600 seconds (default 900); empty list if none |

#### Rides

| Endpoint | Path Params | Query Params | Body Attributes | Validation / Business Rules |
|---|---|---|---|---|
| `GET /v1/tours/{tourId}/rides/today` | `tourId` (required) | None | None | `tourId` format; 404 `NO_ACTIVE_RIDE` when no ride for current UTC date; includes calculated `selfService`: `quitRidingAllowed` (ride override → tour → false), `notRidingAllowed` (START-stage value → false), and ordered `stages` entries with `stageNumber`, `stageId`, `stageType`, `checkInAllowed` (stage override → ride override → START/FINISH true, PIT_STOP false) |
| `GET /v1/tours/{tourId}/rides` | `tourId` (required) | `status` (optional) | None | `tourId` format; `status` in `OPEN, STARTED, PLANNED, ACTIVE, COMPLETED, CLOSED`; date filter not implemented |
| `GET /v1/tours/{tourId}/rides/{rideId}` | `tourId, rideId` (required) | None | None | `tourId` format; `rideId` format `RIDE###`; includes the same calculated `selfService` object and fields documented for `/rides/today` |
| `POST /v1/tours/{tourId}/rides` | `tourId` (required) | None | Required: `rideId, date, rideNo, name, startLocation, finishLocation, totalDistance, flagOffTime, stages`; Optional: `openTime, closeTime, floats, description, selfCheckInAllowed, selfQuitRidingAllowed`; each stage may include `selfCheckInAllowed`; START may include `selfNotRidingAllowed` (default `false`) | date `YYYY-MM-DD`; `flagOffTime/openTime/closeTime` `HH:MM`; `totalDistance > 0`; `rideNo` positive integer; ride-level policy fields accept JSON booleans or `null` (unset, use inheritance); stage policy fields must be JSON booleans; stages must be sequential with exactly one START first and exactly one FINISH last; all intermediate stages are PIT_STOP; `selfNotRidingAllowed` is rejected on non-START stages with `400 VALIDATION_ERROR`; `estimatedOpenTime` and `pitStopDuration` allowed only for PIT_STOP; `pitStopStatus/openedAt/closedAt` are system-managed; floats must contain unique positive `floatNo` values and valid stage numbers; tour status `PLANNING/OPEN/ACTIVE`; duplicate `rideId` rejected |
| `PUT /v1/tours/{tourId}/rides/{rideId}` | `tourId, rideId` (required) | None | At least one of: `name, date, rideNo, startLocation, finishLocation, totalDistance, flagOffTime, openTime, closeTime, stages, floats, description, status, selfCheckInAllowed, selfQuitRidingAllowed`; supplied stages accept the same stage policy fields as create | date/time/number checks when fields present; ride-level policy fields accept booleans or `null` (remove stored override and inherit); omission preserves the current value; stage policy fields must be booleans; `status` in `OPEN, STARTED, PLANNED, ACTIVE, COMPLETED, CLOSED`; when `stages` is supplied it must have exactly one START first and one FINISH last and all intermediate stages PIT_STOP; stage updates preserve live pit-stop runtime state; `floats` follows the same validation rules as create |
| `POST /v1/tours/{tourId}/rides/{rideId}/stages/{stageNumber}/pitstop/open` | `tourId, rideId, stageNumber` (required) | None | None | Caller requires `PIT_STOP_MANAGE`; stage must exist, be `PIT_STOP`, and caller must hold matching `PS_<n>_USER` role unless SUPER_USER/ADMINISTRATOR; ride status must be `STARTED`; sets `pitStopStatus=OPEN` and `openedAt` |
| `POST /v1/tours/{tourId}/rides/{rideId}/stages/{stageNumber}/pitstop/close` | `tourId, rideId, stageNumber` (required) | None | None | Caller requires `PIT_STOP_MANAGE`; same stage rules as open; ride status must be `STARTED`; pit stop must already be `OPEN`; sets `pitStopStatus=CLOSED` and `closedAt` |
| `POST /v1/tours/{tourId}/rides/open` | `tourId` (required) | None | None | Finds ride for current UTC date and sets status to `OPEN`; rejects if already `OPEN`; no `rideId` accepted |
| `POST /v1/tours/{tourId}/rides/start` | `tourId` (required) | None | None | Finds ride for current UTC date and sets status to `STARTED`; rejects if already `STARTED`; no `rideId` accepted |
| `POST /v1/tours/{tourId}/rides/{rideId}/close` | `tourId, rideId` (required) | None | None | Ride must exist and must not already be `CLOSED` |

#### Check-Ins

| Endpoint | Path Params | Query Params | Body Attributes | Validation / Business Rules |
|---|---|---|---|---|
| `POST /v1/tours/{tourId}/checkins` | `tourId` (required) | None | Required: `riderId, rideId, method`; Conditionally Required: `stageNumber` (normal/float check-ins), `floatNo` (when `isFloat=true`); Optional: `isNotRiding, isFloat, isQuitRiding, timestamp, notes` | `method` in `QR_SCAN, MANUAL, FALLBACK`; MANUAL requires `CHECKIN_MANUAL`; timestamp ISO UTC `Z`; `isNotRiding`, `isFloat`, and `isQuitRiding` are mutually exclusive; `floatNo` must be a positive integer when `isFloat=true`; `stageNumber` required unless status is Not Riding or Quit Riding; rider exists in tour; duplicate and status conflict checks enforced (`DUPLICATE_CHECKIN`, `DUPLICATE_NOT_RIDING`, `RIDER_NOT_RIDING`, `RIDER_QUIT_RIDING`, `RIDE_CLOSED`); cancelled check-ins are ignored during these validations |
| `POST /v1/tours/{tourId}/rides/{rideId}/self-checkins` | `tourId, rideId` (required) | None | Exactly one of `stageNumber` (integer), `isNotRiding: true`, or `isQuitRiding: true`; Optional: `timestamp` (ISO 8601 UTC, defaults to server time), `notes`; no other fields, including `riderId` | Rider API only; requires `SELF_CHECKIN`; caller identity is Cognito username → link → profileId → active TourRider row; tour must be ACTIVE; ride must exist, be dated today in UTC, and be OPEN or STARTED; caller must not have a non-cancelled Quit Riding check-in; stage permission resolves stage → ride → START/FINISH true, PIT_STOP false, and pit stops must be OPEN; Not Riding requires START-stage permission and ride OPEN; Quit Riding requires ride/tour permission, ride STARTED, and no active FINISH check-in; then normal duplicate/sequence checks apply; stored method is `SELF_SERVICE`, checkedInBy is profileId, `isFloat` is never set |
| `POST /v1/tours/{tourId}/rides/{rideId}/self-checkins/{checkInId}/cancel` | `tourId, rideId, checkInId` (required) | None | No client `riderId`; cancellation reason is not accepted | Rider API only; requires `SELF_CHECKIN`; checks active tour, active tour membership, today's ride and OPEN/STARTED status; record must belong to caller; Quit Riding is always rejected with `403 QUIT_RIDING_CANCEL_NOT_ALLOWED`; a stage or Not Riding record may be cancelled only while its calculated permission remains enabled; shared cancel logic preserves the record and records `cancelledBy` as the caller profileId |
| `GET /v1/tours/{tourId}/rides/{rideId}/checkins` | `tourId, rideId` (required) | None | None | `tourId` + `rideId` format rules; ride must exist; cancelled check-ins are excluded from the response; each check-in keeps core audit attribute `checkedInBy` |
| `GET /v1/tours/{tourId}/riders/{riderId}/checkins` | `tourId, riderId` (required) | None | None | `tourId` + `riderId` format rules; rider must be registered in tour; Rider API requires the path rider to match the caller or returns `403 NOT_OWN_DATA`; cancelled records excluded; missing CheckIn table returns `200` with an empty list; returned records include `method, checkedInBy, stageNumber, stageId, isNotRiding, isQuitRiding, timestamp` |
| `GET /v1/tours/{tourId}/riders/{riderId}/rides/{rideNo}/checkins` | `tourId, riderId, rideNo` (required) | None | None | `tourId` + `riderId` format rules; `rideNo` positive integer; rider must be registered in tour; Rider API requires the path rider to match the caller or returns `403 NOT_OWN_DATA`; cancelled records excluded; missing check-in data returns `200` with an empty list; returned records include `method, checkedInBy, stageNumber, stageId, isNotRiding, isQuitRiding, timestamp` |
| `POST /v1/tours/{tourId}/rides/{rideId}/checkins/{checkInId}/cancel` | `tourId, rideId, checkInId` (required) | None | Required: `status, prevStatus` | Invocation is valid only when `status` contains `CANCELLED` (case-insensitive); updates only `status`, `prevStatus`, `cancelledBy`, and `cancelledAt`; any non-cancel status returns `INVALID_CANCEL_INVOCATION` |
| `GET /v1/tours/{tourId}/rides/{rideId}/dashboard` | `tourId, rideId` (required) | None | None | `tourId` + `rideId` format rules; ride must exist; supports `If-None-Match` and `304 Not Modified` |
| `GET /v1/tours/{tourId}/rides/{rideId}/dashboard/progress` | `tourId, rideId` (required) | None | None | Lightweight refresh contract with `rideId`, `checkIns`, `cancelled`, `summary`, `dataVersion`; `checkIns` retains active (non-cancelled) entries, `cancelled` contains cancelled check-in entries, and both lists keep core attribute `checkedInBy`; excludes `ride` and `riders`; supports `If-None-Match` and `304 Not Modified` |
| `GET /v1/tours/{tourId}/rides/{rideId}/riders/{riderId}/details` | `tourId, rideId, riderId` (required) | None | None | Returns popup-focused rider fields plus selected-ride `checkInTimeline`; cancelled entries excluded; returns `404` when ride or rider does not exist; supports `If-None-Match` and `304 Not Modified` |

#### Admin User Management

All endpoints below require caller role `ADMINISTRATOR` and are backed by the management Cognito User Pool.

| Endpoint | Path Params | Query Params | Body Attributes | Validation / Business Rules |
|---|---|---|---|---|
| `GET /v1/admin/usermgmt/roles` | None | None | None | Returns dynamic groups from management user pool, sorted lexicographically |
| `GET /v1/admin/usermgmt/users` | None | `role` (optional), `enabled` (optional), `limit` (optional), `nextToken` (optional) | None | `role` must exist in user-pool groups; `enabled` must be boolean string |
| `POST /v1/admin/usermgmt/users` | None | None | Required: `email, roles`; Optional: `phoneNumber, name` | `email` valid; `phoneNumber` E.164 when present; `roles` non-empty valid groups; role assignment failure triggers rollback + `ROLE_ASSIGNMENT_CONFLICT` |
| `POST /v1/admin/usermgmt/users/{cognitoUserId}/enable` | `cognitoUserId` (required UUID) | None | None | Idempotent success for already enabled users |
| `POST /v1/admin/usermgmt/users/{cognitoUserId}/disable` | `cognitoUserId` (required UUID) | None | None | Idempotent success for already disabled users |
| `DELETE /v1/admin/usermgmt/users/{cognitoUserId}` | `cognitoUserId` (required UUID) | None | None | Deletes the Cognito user directly with `AdminDeleteUser`; SDK/API flow does not require a prior disable |
| `PUT /v1/admin/usermgmt/users/{cognitoUserId}` | `cognitoUserId` (required UUID) | None | At least one of: `email, phoneNumber, name, roles` | `roles` when provided is full replacement set; empty `phoneNumber`/`name` clears Cognito attribute |

#### Notifications

| Endpoint | Path Params | Query Params | Body Attributes | Validation / Business Rules |
|---|---|---|---|---|
| `POST /v1/notifications/devices` | None | None | Required: `token, platform` | `platform` in `ios,android`; identity from JWT claims only; idempotent upsert; if token exists under a different user it is moved |
| `DELETE /v1/notifications/devices/{token}` | `token` (required) | None | None | Deletes only current user's token; always returns `204` |
| `GET /v1/notifications` | None | `since` (optional ISO), `limit` (optional) | None | Merges audiences derived from JWT identity and tour context; returns `{items, unreadCount}` with `isRead` from per-user state row. Each item's `target` is `{screen, paramKeys, params?}`; `params` holds text values of the listed ID keys and every one is optional ([Target parameters](notifications.md#34-target-parameters)) |
| `GET /v1/notifications/unread-count` | None | None | None | Returns current unread count based on `lastReadAt` state |
| `PUT /v1/notifications/read` | None | None | Optional: `readAt` | Upserts `STATE#<profileId|sub>/STATE` item; defaults `readAt` to now |
| `POST /v1/notifications` | None | None | Required: `ruleId`; Optional: `tourId, context, audiences` | TourDataApi only, requires `NOTIFICATION_MANAGE`; invokes notification framework |
| `POST /v1/notifications/reminders` | None | None | Required: `reminderType, tourId`; For ride reminder: `rideId`; For event reminder: `eventId, occurrenceId`; For `APPLICANT_ACTIVITY`: `eventId, occurrenceId, activityId, ruleId`; Optional: `ruleId` | TourDataApi only, requires `NOTIFICATION_MANAGE`; event reminders execute only when event definition allows reminders; `APPLICANT_ACTIVITY` requires `ruleId` `APPLICANT_ACTIVITY_OPEN` (all status-eligible applicants) or `APPLICANT_ACTIVITY_REMINDER` (eligible applicants with no record for the activity yet), sends one notification with `PROFILE#` audience overrides capped at 1000 recipients, and returns `truncated` when the cap was reached |
| `GET /v1/admin/notification-rules` | None | None | None | TourDataApi only, requires `NOTIFICATION_MANAGE` |
| `GET /v1/admin/notification-rules/{ruleId}` | `ruleId` (required) | None | None | TourDataApi only, requires `NOTIFICATION_MANAGE` |
| `POST /v1/admin/notification-rules` | None | None | Rule object | TourDataApi only, requires `NOTIFICATION_MANAGE`; validates enums/audiences/templates and sets `version=1` by default |
| `PUT /v1/admin/notification-rules/{ruleId}` | `ruleId` (required) | None | Rule object | TourDataApi only, requires `NOTIFICATION_MANAGE`; strict validation; increments `version` |
| `DELETE /v1/admin/notification-rules/{ruleId}` | `ruleId` (required) | None | None | TourDataApi only, requires `NOTIFICATION_MANAGE` |
| `GET /v1/tours/{tourId}/notifications` (legacy; unsupported) | `tourId` (required) | `type` (optional), `riderId` (optional) | None | Present on TourDataApi and RiderApi; handler accepts the `NotificationType` enum and would list broadcast notifications unless a rider is specified. It queries the retired `TypeCreatedAtIndex` when `type` is supplied; see the schema warning below. |
| `POST /v1/tours/{tourId}/notifications` (legacy; unsupported) | `tourId` (required) | None | Required: `type, title, message`; Optional: `targetRiderId, expiresAt` | Present on TourDataApi and RiderApi; requires `NOTIFICATION_MANAGE`; handler writes the legacy `notificationId/readBy` record shape, which is not supported by the current table schema. |
| `PUT /v1/tours/{tourId}/notifications/{notificationId}` (legacy; unsupported) | `tourId, notificationId` (required) | None | Required: `profileId` | TourDataApi only; handler marks `profileId` in legacy `readBy` state. The current table key does not match this handler's lookup. |

#### Payments

> **Status: agreed contract, partly built, not yet deployed.** Built (phase B2): the config, settings, merchant and per-tour enable endpoints, and `paymentsEnabled` on tour responses; (phase B4) the mock simulate endpoint; (phase B6) the rider order, attempt and own-payment endpoints; (phase B7) the gateway callback; (phase B5) the event definition, record, bootstrap and progress [changes to existing APIs](#changes-to-existing-apis-for-payments); (phase B8) offline payments, payment requests and their cancel, and the management summary, order list, order details and export; (phase B9) refunds and their retry, reversal events, and the exceptions list and resolve; (phase B10) the status poller and the settlement list and details; (phase B11) bank formats, bank uploads and lines and the reconciliation report; (phase B12) the due reminder; (phase B13) the tour archive check. Design: [Payments](payments.md).

##### Base URLs

Payments has its own HTTP APIs. Paths are relative to these base URLs, not to the existing API base URLs.

| API | Base URL comes from | Token | Used by |
|---|---|---|---|
| `PaymentsRiderApi` | SSM `/tour-data-api/<env>/rider/payments-api-endpoint` ([Client app configuration](client-configuration.md)) | Rider pool JWT | Rider app |
| `PaymentsMgmtApi` | SSM `/tour-data-api/<env>/mgmt/payments-api-endpoint` | Management pool JWT | Management app |
| `PaymentCallbackApi` | Stack output `PaymentCallbackEndpoint`, entered in the provider dashboard | None; provider signature | Gateway provider |

Where a path exists on both APIs, the base URL decides the caller type and the response.

##### Conventions

- **Envelope:** the standard [success and error envelopes](#response-format). The two CSV responses return `text/csv` without an envelope; their errors use the error envelope.
- **Money:** integers in paise; currency is `INR`. **Times:** ISO 8601 UTC with `Z`. **Dates:** `YYYY-MM-DD`.
- **`Idempotency-Key`:** a UUID header, required on `POST` for orders, attempts, offline payments, requests and refunds (`400 IDEMPOTENCY_KEY_REQUIRED`). Create it once per user action and reuse it on network retries. A repeat within 24 hours returns the first successful result; the same key with a different path or body is `422 IDEMPOTENCY_KEY_REUSED`. A failed request is not stored, so it can be retried with the same key. A repeat while the first request is still running is `409 PAYMENT_STATE_CHANGED`. Keys belong to their caller. Other endpoints ignore it.
- **Paging:** `limit` (1-100, default 50) and an opaque `nextToken`; the response's `nextToken` is `null` on the last page.
- **CORS:** `PaymentsRiderApi` follows `RiderApi`; `PaymentsMgmtApi` follows [management web CORS](#management-web-browser-cors) and also allows `Idempotency-Key`; the callback API has no CORS.
- **IDs:** `ord_…`, `att_…`, `rfd_…`, `exc_…`, `upl_…`, `stl_…` are opaque strings, as is `lineId`. `eventId`/`occurrenceId` containing `#` must be URL-encoded in paths.
- **Permissions:** `PAYMENT_VIEW`, `PAYMENT_MANAGE`, `PAYMENT_REFUND`, `PAYMENT_RECONCILE` (management) and `PAYMENT_SELF` (riders, own data only). Another rider's order is `404`, not `403`.

##### Shared shapes

**Order**

```json
{
  "orderId": "ord_01JF3K8QZ4", "purpose": "ACTIVITY", "tourId": "TOT-2027",
  "participantType": "APPLICANT", "participantId": "P12", "profileId": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f",
  "eventId": "EVT-REGISTRATION", "occurrenceId": "EVT-REGISTRATION#2026-12-01#1", "activityId": "ACT-003",
  "activityKey": "EVT-REGISTRATION#2026-12-01#1#ACT-003",
  "title": "Tour fee", "notes": null, "amountPaise": 2500000, "currency": "INR",
  "status": "PAID", "displayStatus": "PARTLY_REFUNDED", "paidPaise": 2500000, "refundedPaise": 500000,
  "flags": [], "expiresAt": null, "paidAt": "2026-12-05T10:02:11Z",
  "createdAt": "2026-12-05T10:00:40Z", "updatedAt": "2026-12-06T08:00:00Z",
  "latestAttempt": {
    "attemptId": "att_01JF3K8R7M", "channel": "UPI_INTENT", "status": "SUCCESS", "provider": "mock", "mode": "MOCK",
    "utr": "412345678901", "maskedVpa": "ri****@okaxis", "failureCode": null,
    "offlineMethod": null, "offlineReference": null, "paidOn": null, "createdAt": "2026-12-05T10:00:41Z"
  },
  "refunds": [
    { "refundId": "rfd_01JF5B2C9D", "attemptId": "att_01JF3K8R7M", "amountPaise": 500000, "status": "SUCCESS",
      "mode": "GATEWAY", "createdAt": "2026-12-06T07:59:00Z" }
  ]
}
```

| Field | Values and rules |
|---|---|
| `purpose` | `ACTIVITY` or `REQUEST`. For requests the event, occurrence, activity and `activityKey` fields are `null` |
| `participantType`, `participantId` | `TOUR_RIDER` or `APPLICANT`, with the ID the order was created with. An applicant's order keeps the pre-registration ID after a Rider ID is allocated |
| `status` | `OPEN`, `IN_PROGRESS`, `PAID`, `EXPIRED`, `CANCELLED`, `REVERSED` |
| `displayStatus` | Same as `status`, except a `PAID` order shows `PARTLY_REFUNDED` or `REFUNDED` |
| `paidPaise` | Total of all successful attempts; a reversed one is deducted. It exceeds `amountPaise` when a duplicate payment was received, and is non-zero on an `EXPIRED` or `CANCELLED` order that was paid late |
| `flags` | `LATE_COMPLETION`, `DUPLICATE`, `OVERPAID` |
| `latestAttempt` | The attempt that paid the order once it is `PAID` or `REVERSED`, otherwise the newest attempt; `null` when there is none |
| Attempt `channel` | `UPI_INTENT` or `OFFLINE` (`provider` and `mode` are `null` for offline; `offlineMethod` is `CASH` or `BANK_TRANSFER`) |
| Attempt `status` | `INITIATED`, `PENDING`, `SUCCESS`, `FAILED`, `EXPIRED`, `UNKNOWN`, `REVERSED` |
| Attempt `failureCode` | `USER_CANCELLED`, `DECLINED`, `INSUFFICIENT_FUNDS`, `TIMEOUT`, `RISK_REJECTED`, `GATEWAY_ERROR`, `UNKNOWN` |
| Refund `status`, `mode` | `REQUESTED`, `PENDING`, `SUCCESS`, `FAILED`; `GATEWAY` or `OUTSIDE_GATEWAY` |

Rider responses omit `profileId`, refund reasons, staff actors and the timeline. Every management response with an order includes `profileId`, and the order list adds `participantName`. Management order **details** add `participantName`, `attempts[]` (all attempts), `reversals[]` (`reversalId`, `attemptId`, `type` `REVERSAL`/`DISPUTE`, `status` `OPEN`/`WON`/`LOST`/`REVERSED`, `amountPaise`, `occurredAt`), `timeline[]`, and `reason`, `reference`, `requestedBy` on each refund. A timeline entry is `{ at, type, actor, from, to, details }`; `actor` is `SYSTEM`, `GATEWAY`, a staff `sub` or a `profileId`. Clients show an unknown `type` as it is.

**Session** (returned with a new or still-pending attempt). `payload` is provider-specific and passed unchanged to the app's launcher:

```json
{ "attemptId": "att_01JF3K8R7M", "provider": "mock", "mode": "MOCK", "expiresAt": "2026-12-05T10:15:41Z",
  "payload": { "mockSessionId": "mock_ses_01JF3K8R7M", "providerOrderRef": "mock_ord_01JF3K8R7M", "amountPaise": 2500000,
               "payeeName": "Cycling Tour (Mock)", "upiIntentUri": "upi://pay?pa=mock@upi&am=25000.00&cu=INR" } }
```

##### Request contracts

Rider endpoints (`PaymentsRiderApi`, `PAYMENT_SELF`):

| Endpoint | Path Params | Query Params | Body Attributes | Validation / Business Rules |
|---|---|---|---|---|
| `POST /v1/tours/{tourId}/payments/orders` | `tourId` | None | Required: `eventId, occurrenceId, activityId` | `Idempotency-Key`. Payments must be available (`409 PAYMENTS_DISABLED`) and the activity must require payment (`409 PAYMENT_NOT_REQUIRED`). All self-record checks run first and return their usual [event errors](#error-codes) unchanged. The amount comes from the activity; no amount is accepted. One order per participant per activity per occurrence: `409 ALREADY_PAID`; `409 ORDER_NOT_PAYABLE` for an `EXPIRED`, `CANCELLED` or `REVERSED` order; a still-pending attempt is returned with `200`. Returns `201 { order, session }`. `occurrenceId` must belong to `eventId` (`404 OCCURRENCE_NOT_FOUND`); unknown body fields are `400 VALIDATION_ERROR`. `403 RIDER_NOT_IN_TOUR` when the login has no rider profile. When the provider already reports the pending attempt as paid, the payment is completed and the answer is `409 ALREADY_PAID`. `409 PAYMENT_STATE_CHANGED` when that result cannot be applied (poll the order), or another request is working on the order. `502 PAYMENT_GATEWAY_ERROR`, `503 PAYMENT_PROVIDER_NOT_CONFIGURED`. Rate limited (`429 PAYMENT_RATE_LIMITED`, `details.retryAfterSeconds`) |
| `POST /v1/tours/{tourId}/payments/orders/{orderId}/attempts` | `tourId, orderId` | None | None | `Idempotency-Key`. Own order. Same switch, rate limit and, for activity orders, self-record checks. `409 ALREADY_PAID`; `409 ORDER_NOT_PAYABLE` for `EXPIRED`, `CANCELLED` or `REVERSED`. A request past its `expiresAt` is `409 ORDER_NOT_PAYABLE`. A still-pending attempt is returned with `200`; otherwise `201 { order, session }`. The `409 PAYMENT_STATE_CHANGED`, `502` and `503` cases are those of order creation |
| `GET /v1/tours/{tourId}/payments/orders/{orderId}` | `tourId, orderId` | None | None | Own order only. Returns `{ order }`. Poll this after the UPI app returns |
| `GET /v1/tours/{tourId}/payments/me` | `tourId` | None | None | Returns `{ orders }`: the caller's activity and request orders under their pre-registration ID and Rider ID, newest first |
| `GET /v1/payments/me` | None | `limit`, `nextToken` | None | Returns `{ orders, nextToken }` across tours; each order adds `tourName` |

Both APIs:

| Endpoint | Path Params | Query Params | Body Attributes | Validation / Business Rules |
|---|---|---|---|---|
| `GET /v1/payments/config` | None | None | None | Any signed-in user. `{ enabled, mode, merchantDisplayName }`; `enabled` is the platform switch combined with the allowed modes. A tour is payable when `enabled` and the tour's `paymentsEnabled` are both true |
| `POST /v1/payments/mock/simulate` | None | None | Required: `tourId, orderId, attemptId, outcome` | Deployed only where `MOCK` is an allowed mode. Rider: own order (`PAYMENT_SELF`); management: `PAYMENT_MANAGE`. An unknown order, or another rider's, is `404 PAYMENT_ORDER_NOT_FOUND`. The attempt must be a `mock` attempt of the order (`400 VALIDATION_ERROR`); unknown fields are rejected. `outcome`: `SUCCESS`, `FAILURE`, `PENDING` (no callback; succeeds after `mock.refundDelaySeconds`), `CANCEL`, `TIMEOUT`; test outcomes `DROP_CALLBACK`, `DUPLICATE_SUCCESS`, `LATE_SUCCESS` (expired, then success), `REVERSAL`, `REFUND_FAIL` (a later gateway refund of the attempt fails). Callbacks per outcome: [Mock gateway](payments.md#mock-gateway). Returns `202 { attemptId, outcome }`; the result arrives through the callback or the status poller. `502 PAYMENT_GATEWAY_ERROR` when the callback cannot be delivered (send the outcome again); `503 PAYMENT_PROVIDER_NOT_CONFIGURED`, with nothing changed, when the callback URL or signing secret is missing |

Management setup (`PaymentsMgmtApi`, `PAYMENT_MANAGE`):

| Endpoint | Path Params | Query Params | Body Attributes | Validation / Business Rules |
|---|---|---|---|---|
| `GET /v1/payments/settings` | None | None | None | Returns the settings with `allowedModes` |
| `PUT /v1/payments/settings` | None | None | Any of: `enabled, mode, maxAmountPaise, sessionTtlMinutes, pollIntervalMinutes, pollBackoffMinutes, pollLimitHours, settlementFetchHourIst, settlementMissingAfterDays, riderRateLimit, mock` | Partial update. `mode` must be in `allowedModes` (`422 MODE_NOT_ALLOWED`). `enabled` boolean; `maxAmountPaise` ≥ 100; other numbers are positive integers; `pollBackoffMinutes` is a list of 1-50 positive integers; `settlementFetchHourIst` 0-23; `riderRateLimit` is `{ count, windowMinutes }`; `mock` is `{ feeBps, taxBps, refundDelaySeconds }`; nested objects are replaced whole. Unknown fields and an empty body are `400 VALIDATION_ERROR`. `409 PAYMENT_STATE_CHANGED` when somebody else saved in between. Audited; takes effect within 60 seconds. Returns the settings |
| `GET /v1/payments/merchant` | None | None | None | Merchant fields plus `credentials { provider, mode, configured, missing[] }`. Parameter names only; values are never read or returned |
| `PUT /v1/payments/merchant` | None | None | Any of: `merchantId, displayName, payeeVpa, settlementAccountMasked, provider, contactName, contactEmail, contactPhone` | Partial update, audited. `payeeVpa` in `name@handle` form; `settlementAccountMasked` may show at most the last 4 digits (after mask characters `X`, `x`, `*`, `-` or space; up to 34 characters). `provider` is lower-case letters, digits and hyphens (≤ 30); `merchantId`, `displayName` and `contactName` ≤ 100; `contactEmail` an email address; `contactPhone` 7-20 digits, spaces or hyphens with an optional leading `+`. Values are non-empty strings; unknown fields are `400 VALIDATION_ERROR`; `409 PAYMENT_STATE_CHANGED` when somebody else saved in between. No credentials are accepted |
| `PUT /v1/tours/{tourId}/payments/enabled` | `tourId` | None | Required: `enabled` (boolean) | `404 TOUR_NOT_FOUND`, `409 TOUR_NOT_PROVISIONED` (never provisioned, or archived). Returns `{ tourId, paymentsEnabled }`. The tour update API does not accept `paymentsEnabled` |

Management orders, requests and refunds (`PaymentsMgmtApi`):

| Endpoint | Path Params | Query Params | Body Attributes | Validation / Business Rules |
|---|---|---|---|---|
| `GET /v1/tours/{tourId}/payments/summary` | `tourId` | None | None | `PAYMENT_VIEW`. `404 TOUR_NOT_FOUND`. Returns `tourId`, `totals`, `byActivity[]` (per `eventId` and `activityId`, with `title`), `byRequest[]` (grouped by `title`), each with `collectedPaise, pendingPaise, failedPaise, refundedPaise, netPaise`, and `openExceptions`. `collected` = `paidPaise` of every order, whatever its status; `failed` = amount of `OPEN` orders whose newest attempt `FAILED` or `EXPIRED`; `pending` = amount of other `OPEN` and `IN_PROGRESS` orders; `net` = collected − refunded |
| `GET /v1/tours/{tourId}/payments/orders` | `tourId` | `status`, `purpose`, `eventId`, `activityId`, `participantId`, `from`, `to` (created date, inclusive), `q` (≤ 100), `limit`, `nextToken` | None | `PAYMENT_VIEW`. `404 TOUR_NOT_FOUND`. Returns `{ orders, nextToken }`, newest first; each order adds `participantName`. `status` is the stored status, not `displayStatus`. `q` matches part of the name, participant ID, UTR or offline reference, ignoring case. A tour without payment tables returns no orders |
| `GET /v1/tours/{tourId}/payments/orders/{orderId}` | `tourId, orderId` | None | None | `PAYMENT_VIEW`. Returns `{ order }` with the management details |
| `GET /v1/tours/{tourId}/payments/export` | `tourId` | Same filters as the list, without paging | None | `PAYMENT_VIEW`. `text/csv`, newest first. `status` is `displayStatus`; `channel` and `utr` are those of `latestAttempt`; cells starting with `=`, `+`, `-`, `@`, tab or carriage return are escaped with `'` |
| `POST /v1/tours/{tourId}/payments/offline-payments` | `tourId` | None | Either `orderId`, or `eventId, occurrenceId, activityId, participantType, participantId`; and `method, reference, paidOn` (all text) | `PAYMENT_MANAGE`; `Idempotency-Key`. Allowed when payments are off. `method` `CASH`/`BANK_TRANSFER`; `reference` 1-100 characters; `paidOn` a date not after today (UTC). A 12-digit bank-transfer reference is also stored as the `utr`. The amount is the order or activity amount. The activity must be enabled and its occurrence `ACTIVE`; registration or applicant status, prerequisite, sequence and duplicate checks apply with their usual [event errors](#error-codes). The activity window and self-service permission do not apply; a payment recorded after the window closed is flagged `LATE_COMPLETION`. `participantType` must match the event (`400 VALIDATION_ERROR`). `404 TOUR_NOT_FOUND`, `404 PAYMENT_ORDER_NOT_FOUND`, `409 TOUR_NOT_PROVISIONED`, `409 ALREADY_PAID`, `409 ORDER_NOT_PAYABLE` (also a request past `expiresAt`). While an online attempt is in progress the provider is asked first: still pending is `409 PAYMENT_IN_PROGRESS`, paid completes that payment and answers `409 ALREADY_PAID`, failed or expired lets the offline payment go ahead, unreachable is `502 PAYMENT_GATEWAY_ERROR`. `paidAt` is when it was recorded. Returns `201 { order }` |
| `POST /v1/tours/{tourId}/payments/requests` | `tourId` | None | Required: `participants[] {participantType, participantId}, title, amountPaise, expiresAt`; Optional: `notes` | `PAYMENT_MANAGE`; `Idempotency-Key`. Payments must be available (`409 PAYMENTS_DISABLED`). Tour `OPEN`, `ACTIVE` or `COMPLETED` (`409 TOUR_NOT_OPEN_FOR_REQUESTS`). 1-200 participants without repeats; `title` 1-100, `notes` 1-500; `amountPaise` 100 to `maxAmountPaise`; `expiresAt` in the future, stored to the second. All participants are validated before anything is written (`404 PARTICIPANT_NOT_FOUND`, `details.participants`). Returns `201 { orders }` in the order of `participants`. If the call fails part way, repeat it with the same key: it completes the batch without duplicates |
| `POST /v1/tours/{tourId}/payments/requests/{orderId}/cancel` | `tourId, orderId` | None | Optional: `reason` (1-500) | `PAYMENT_MANAGE`. Only an `OPEN` request (`409 REQUEST_NOT_CANCELLABLE`, also for an activity order); allowed when payments are off. `404 PAYMENT_ORDER_NOT_FOUND`. The reason is stored and not returned. Returns `{ order }` |
| `POST /v1/tours/{tourId}/payments/reminders` | `tourId` | None | Either `orderIds[]`, or `eventId, activityId` | `PAYMENT_MANAGE`. `orderIds`: 1-1000. Recipients have an `OPEN`, unexpired request or an unpaid activity they could pay today (occurrence `ACTIVE`, window open, self-service, eligibility, prerequisites and sequence); a payment in progress and an opted-out participant are left out. At most 1000 recipients. `409 PAYMENTS_DISABLED` while payments are off, `404 TOUR_NOT_FOUND`, `404 PAYMENT_ORDER_NOT_FOUND` (`details.orderIds`), `404 EVENT_NOT_FOUND` or `ACTIVITY_NOT_FOUND`, `409 PAYMENT_NOT_REQUIRED`, `409 TOUR_NOT_PROVISIONED`. No `Idempotency-Key`: each call sends a new reminder. Returns `{ recipients, truncated }` |
| `POST /v1/tours/{tourId}/payments/orders/{orderId}/refunds` | `tourId, orderId` | None | Required: `amountPaise, reason, mode`; `reference` for `OUTSIDE_GATEWAY`; Optional: `attemptId` | `PAYMENT_REFUND`; `Idempotency-Key`. `attemptId` picks the payment to refund (needed to refund a duplicate); default is the attempt that paid the order. `amountPaise` ≤ what that attempt paid less its successful and pending refunds (`422 REFUND_EXCEEDS_PAID`). `GATEWAY` only for UPI attempts (`422 REFUND_MODE_NOT_ALLOWED`). `reason` 1-500. `OUTSIDE_GATEWAY` is `SUCCESS` at once; `GATEWAY` starts `PENDING`, or is `FAILED` when the provider call fails (retry it). `reference` (1-100) is rejected for `GATEWAY`; an `attemptId` of another order is `400 VALIDATION_ERROR`. `404 TOUR_NOT_FOUND`, `404 PAYMENT_ORDER_NOT_FOUND`, `409 PAYMENT_STATE_CHANGED` when another refund or a reversal got in first, `503 PAYMENT_PROVIDER_NOT_CONFIGURED`. Allowed when payments are off. Returns `201 { refund, order }` |
| `POST /v1/tours/{tourId}/payments/orders/{orderId}/refunds/{refundId}/retry` | `tourId, orderId, refundId` | None | None | `PAYMENT_REFUND`. Only a `FAILED` gateway refund (`409 PAYMENT_STATE_CHANGED`). Keeps the `refundId`. The amount rules are checked again (`422 REFUND_EXCEEDS_PAID`). `404 PAYMENT_REFUND_NOT_FOUND`. Returns `{ refund }`, `PENDING`, or `FAILED` when the provider call fails again |

Exceptions and reconciliation (`PaymentsMgmtApi`):

| Endpoint | Path Params | Query Params | Body Attributes | Validation / Business Rules |
|---|---|---|---|---|
| `GET /v1/payments/exceptions` | None | `tourId`, `type`, `status` (`OPEN` default, `RESOLVED`), `limit`, `nextToken` | None | `PAYMENT_VIEW`. Returns `{ exceptions, nextToken }`. `type`: `UNKNOWN_ATTEMPT`, `DUPLICATE_PAYMENT`, `OVERPAYMENT`, `LATE_COMPLETION`, `STATUS_NOT_APPLIED`, `REFUND_FAILED`, `REVERSAL`, `DISPUTE`, `SETTLEMENT_MISSING`, `SETTLEMENT_MISMATCH`, `SETTLEMENT_UNKNOWN`, `BANK_LINE_UNMATCHED`. `BANK_LINE_UNMATCHED` entries (unmatched and suggested lines) are listed only for callers with `PAYMENT_RECONCILE`, have a `lineId` and no `exceptionId`, and clear when the line is matched or ignored; they are left out when `tourId` is given or `status` is `RESOLVED`. Each entry is `{ exceptionId, type, status, tourId, orderId, details, createdAt, note, resolvedAt, resolvedBy }` (a bank line: `{ type, status, lineId, tourId, orderId, details { uploadId }, createdAt }`), newest first; `tourId` and `orderId` are `null` when the case belongs to no tour |
| `POST /v1/payments/exceptions/{exceptionId}/resolve` | `exceptionId` | None | Required: `note` (1-500) | `PAYMENT_MANAGE`. `404 PAYMENT_EXCEPTION_NOT_FOUND`; `409 PAYMENT_STATE_CHANGED` when already resolved. Returns `{ exception }`. Resolving records the note; it moves no money |
| `GET /v1/payments/settlements` | None | `from`, `to`, `status` (`UNMATCHED`, `SUGGESTED`, `MATCHED` bank match), `limit`, `nextToken` | None | `PAYMENT_RECONCILE`. Returns `{ settlements, nextToken }`, the latest settlement `date` first. `from`/`to` are settlement dates (`YYYY-MM-DD`, inclusive) |
| `GET /v1/payments/settlements/{settlementId}` | `settlementId` | None | None | `PAYMENT_RECONCILE`. Returns `{ settlement }` with `lines[]`; line `type` `PAYMENT`/`REFUND`, `result` `SETTLED`, `AMOUNT_MISMATCH` or `UNKNOWN`; a refund line has negative amounts, and an `UNKNOWN` line has `null` `tourId`, `orderId` and `attemptId`. `404 SETTLEMENT_NOT_FOUND` |
| `GET /v1/payments/bank-formats` | None | None | None | `PAYMENT_RECONCILE`. Returns `{ formats }` |
| `PUT /v1/payments/bank-formats/{formatId}` | `formatId` (`[A-Z0-9_-]{1,40}`) | None | Required: `headers {date, type, description, debit, credit}, headerRowIndex, delimiter, dateFormats[], decimalSeparator, referencePatterns, maxFileBytes` | `PAYMENT_RECONCILE`. Creates or replaces. `referencePatterns` is `{ utr, settlementId: { <provider>: pattern } }`; each pattern is a valid regular expression of at most 200 characters (its first group is the reference, else the whole match); `maxFileBytes` ≤ 5242880. `headers` are five different column names; `headerRowIndex` 0-100; `delimiter` one character; 1-5 `dateFormats` of `DD`, `MM` or `MMM`, and `YYYY` or `YY` (ISO 8601 dates are always accepted); `decimalSeparator` `.` or `,`. Returns `{ format }` |
| `POST /v1/payments/bank-uploads` | None | None | Required: `formatId, fileName, sha256` (hex) | `PAYMENT_RECONCILE`. `fileName` 1-255 characters. `404 BANK_FORMAT_NOT_FOUND`; `409 BANK_FILE_DUPLICATE` when the file was already processed (`details.uploadId`). Returns `{ uploadId, uploadUrl, expiresAt }`; `PUT` the file with `Content-Type: text/csv` within 15 minutes |
| `GET /v1/payments/bank-uploads` | None | `limit`, `nextToken` | None | `PAYMENT_RECONCILE`. Returns `{ uploads, nextToken }`, newest first |
| `GET /v1/payments/bank-uploads/{uploadId}` | `uploadId` | None | None | `PAYMENT_RECONCILE`. `status`: `PENDING`, `PROCESSING`, `COMPLETED`, `REJECTED`, `FAILED`. `REJECTED` lists `rowErrors[] {row, code, message}` (`row` 0 = whole file, 1 = first line after the header; the first 200, with the total in `errorCount`) and nothing is applied. `counts` is `null` until `COMPLETED`. A `FAILED` upload may have imported some lines; uploading the file again imports the rest. `404 BANK_UPLOAD_NOT_FOUND` |
| `GET /v1/payments/bank-lines` | None | `status` (`MATCHED`, `SUGGESTED`, `UNMATCHED`, `IGNORED`, `MANUAL`), `uploadId`, `from`, `to`, `limit`, `nextToken` | None | `PAYMENT_RECONCILE`. Returns `{ lines, nextToken }`, the latest transaction `date` first; `from`/`to` are transaction dates. `SUGGESTED` lines carry `suggestions[]` targets; each `history` entry is `{ at, actor, action, from, to, targets?, reason? }` with `action` `AUTO_MATCHED`, `SUGGESTED`, `MATCHED`, `UNMATCHED` or `IGNORED` |
| `POST /v1/payments/bank-lines/{lineId}/match` | `lineId` | None | Required: `targets[] {type, id}`, with `tourId, orderId` for `OFFLINE_ATTEMPT` and `REFUND` | `PAYMENT_RECONCILE`. `type` `SETTLEMENT`, `OFFLINE_ATTEMPT` or `REFUND`; several targets only for offline attempts. Credits match settlements or offline attempts; debits match outside-gateway refunds. Confirming a suggestion is a match with its targets. An amount difference is allowed and reported as short or excess. At most 50 targets; `OFFLINE_ATTEMPT` must be a bank transfer and `REFUND` one made outside the gateway. `404 BANK_LINE_NOT_FOUND`, `SETTLEMENT_NOT_FOUND`, `PAYMENT_ORDER_NOT_FOUND` or `PAYMENT_REFUND_NOT_FOUND`. `409 BANK_LINE_ALREADY_MATCHED` for a matched line; `409 PAYMENT_STATE_CHANGED` for an ignored line (unmatch it first) or a target that another line has. Returns `{ line }` with status `MANUAL` |
| `POST /v1/payments/bank-lines/{lineId}/unmatch` | `lineId` | None | None | `PAYMENT_RECONCILE`. Returns the line to `UNMATCHED` (`409 PAYMENT_STATE_CHANGED` when it has no match and is not ignored) |
| `POST /v1/payments/bank-lines/{lineId}/ignore` | `lineId` | None | Required: `reason` (1-500) | `PAYMENT_RECONCILE`. An unmatched or suggested line only (`409 BANK_LINE_ALREADY_MATCHED`) |
| `GET /v1/payments/reconciliation/report` | None | `from`, `to` (required), `format` (`json` default, `csv`) | None | `PAYMENT_RECONCILE`. `json`: `credits` and `debits`, each with `matched`, `unmatched`, `ignored` (`{ count, amountPaise }`), plus `shortPaise`, `excessPaise`. `csv`: one row per bank line |

Gateway callback (`PaymentCallbackApi`):

| Endpoint | Path Params | Query Params | Body Attributes | Validation / Business Rules |
|---|---|---|---|---|
| `POST /v1/payments/callbacks/{provider}` | `provider` | None | Provider-defined | No JWT. The provider's signature is checked before the body has any effect (`401 PAYMENT_SIGNATURE_INVALID`). Body ≤ 64 KB (`413 PAYLOAD_TOO_LARGE`); unknown provider `404 PAYMENT_PROVIDER_UNKNOWN`. Throttled. Repeats return `200` and change nothing; `200` is returned only after the change is stored, otherwise `500` so the provider retries. A result for an unknown reference, or with an amount that differs from the attempt's, is `200`, logged and not applied. A refund or reversal event is applied in the same way; a reversal that arrives before its payment's success is `500`. Mock headers: `X-Mock-Timestamp` and `X-Mock-Signature` (HMAC-SHA256 of `<timestamp>.<raw body>`, 5-minute window) |

##### Changes to existing APIs for payments

These apply to the existing management and rider base URLs.

| Where | Change |
|---|---|
| Tour responses (`/v1/tours*`) | Add `paymentsEnabled` (boolean, `false` when never set) |
| Event definition create, update, get | Activity may carry `payment: { enabled, amountPaise, description, onSuccessStatus? }`. `amountPaise` ≥ 100 and ≤ `maxAmountPaise`; `description` ≤ 200. Full rules, errors and the per-activity lock: [Payment activities](#payment-activities) |
| Activity override update | Payment fields are rejected (`422 PAYMENT_NOT_OVERRIDABLE`) |
| Event bootstrap | A payment activity adds `payment: { amountPaise, description }` |
| Records and rider progress | New `method` value `PAYMENT` (offline payments use `MANUAL`); payment records add `paymentOrderId` and may have `lateCompletion: true` |
| Rider self-record | Completing a payment activity is `409 PAYMENT_REQUIRED`; opting out is unchanged |
| Staff record and scan | On a payment activity `409 USE_OFFLINE_PAYMENT` |
| Record cancel (staff and rider) | A payment record is `409 PAYMENT_RECORD_NOT_CANCELLABLE` |
| Tour archive | `409 PAYMENTS_NOT_SETTLED` while an order is `IN_PROGRESS` or a refund is `REQUESTED` or `PENDING` ([Archive Tour](#archive-tour)) |

### API Examples

#### Example Conventions

- **Headers:** every request needs `Authorization: Bearer <Cognito JWT>`. Requests with a body also need `Content-Type: application/json`.
- **Responses:** examples show only the `data` value of the success envelope (`{"success": true, "data": ..., "timestamp": ...}`) along with the HTTP status. Fields that hold `null` in DynamoDB come back as `null`. Optional fields that were never set are left out.
- **IDs containing `#`:** `occurrenceId` and event `recordId` must be URL-encoded (`#` → `%23`) when used as path parameters. Check-in IDs are server-generated UUIDs and do not require encoding. For example, `EVT-BAGLOAD#2026-02-12#1` becomes `EVT-BAGLOAD%232026-02-12%231`.
- **Conditional GETs:** endpoints that return an `ETag` header (config, ride dashboard, dashboard progress, rider ride details, event bootstrap, event dashboard, event dashboard progress) accept `If-None-Match: <ETag>`. If the ETag matches, they return `304 Not Modified` with an empty body.
- **Presigned URLs** are shortened with `...`. When uploading, send the same `Content-Type` that was used to sign the URL.
- **`{ ... }` placeholders** stand for an object shown in full in another example. The linked example is noted next to it.

Shared sample data used across the examples:

| Entity | Sample values |
|---|---|
| Tour | `TOT-2026` "Tour of Tamilnadu 2026", `2026-02-10` → `2026-02-17`, 8 rides |
| Riders | `R57` John Doe (`profileId` `3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f`, personalCode `D157`); `R12` Priya Raman (`profileId` `8a1d4f2b-6c3e-4f5a-9b7c-0d1e2f3a4b5c`, personalCode `P012`) |
| Ride | `RIDE001` "Geneva to Lausanne" on `2026-02-11`, stages `S000` Start / `S001` PS1 / `S002` Finish, float `1` → stage `1` |
| Event | `EVT-BAGLOAD` "Baggage Loading", occurrence `EVT-BAGLOAD#2026-02-12#1`, linked to `EVT-BAGUNLOAD#2026-02-12#1` |
| Hotel | `HTL-MDU-01` Madurai Residency, room `204` shared by `R57` and `R12` |
| Mgmt users | Asha Kumar, `ADMINISTRATOR`, sub `7c9e6679-7425-40de-944b-e07fc1f90ae7`; Ravi Shankar, `HOTEL_STAFF`, sub `5d2f8b3e-1c4a-4e6b-9f7d-2a3b4c5d6e7f`; Meena Iyer, `PS_1_USER`, sub `9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d` |

#### Config Examples

##### Get Config

```http
GET /v1/config?configType=ID_CODE_FORMAT
If-None-Match: "5f2b3c8d9e0a1b2c3d4e5f6a7b8c9d0e"
```

Response `200 OK` (header `ETag: "0a6d1e7c4b3f2a19e8d7c6b5a4f3e2d1"`):
```json
{
  "items": [
    {
      "configType": "ID_CODE_FORMAT",
      "configId": "SUBSTRING",
      "enabled": true,
      "description": "Substring based extraction for production QR payloads",
      "version": 1,
      "updatedAt": "2026-01-02T00:00:00Z",
      "updatedBy": "seed-script",
      "config": {
        "method": "SUBSTRING",
        "idCode": { "startPosition": 12, "length": 5 },
        "idCodeType": { "startPosition": 1, "length": 1 },
        "personalCode": { "startPosition": 2, "length": 4 }
      }
    }
  ]
}
```

Items returned for `configType=ID_CODE_TYPE,ARTIFACTS` have the same envelope. For example:
```json
{
  "items": [
    {
      "configType": "ARTIFACTS",
      "configId": "ride-plan",
      "enabled": true,
      "description": "Tour of Tamil Nadu - Ride Plan",
      "version": 1,
      "updatedAt": "2026-01-02T00:00:00Z",
      "updatedBy": "seed-script",
      "config": { "category": "tour" }
    },
    {
      "configType": "ID_CODE_TYPE",
      "configId": "3",
      "enabled": true,
      "description": "ID code type mapping for code 3",
      "version": 1,
      "updatedAt": "2026-01-02T00:00:00Z",
      "updatedBy": "seed-script",
      "config": { "code": "3", "type": "BAGGAGE", "name": "Baggage 1", "description": "Baggage type 1" }
    }
  ]
}
```

#### Tours Examples

##### Get Active Tours

```http
GET /v1/tours/active
```

Response `200 OK` (all ACTIVE tours, same structure as [List Tours](#list-tours)):
```json
{
  "tours": [
    {
      "tourId": "TOT-2026",
      "name": "Tour of Tamilnadu 2026",
      "startDate": "2026-02-10",
      "endDate": "2026-02-17",
      "status": "ACTIVE",
      "rideCount": 8,
      "selfQuitRidingAllowed": false,
      "paymentsEnabled": false,
      "description": "Annual coastal cycling tour",
      "provisionedAt": "2026-01-05T09:01:30Z",
      "createdAt": "2026-01-05T09:00:00Z",
      "updatedAt": "2026-02-09T18:00:00Z"
    }
  ],
  "count": 1
}
```

Response `404 Not Found` when no tour is active: error code `NO_ACTIVE_TOUR`.

##### Get Tour

```http
GET /v1/tours/TOT-2026
```

Response `200 OK`: returns a single tour object (the same shape as one entry in `tours` from [Get Active Tours](#get-active-tours)).

##### List Tours

```http
GET /v1/tours?status=ACTIVE
```

Tour status flow: `PLANNING` → `PROVISIONING` → `OPEN` → `ACTIVE` → `COMPLETED` → `ARCHIVED`; `CANCELLED` may be set at any point. Provisioning returns the tour to `PLANNING`; an `ADMINISTRATOR` moves it to `OPEN` with [Update Tour](#update-tour).

An `ADMINISTRATOR` can list cancelled tours with `GET /v1/tours?status=CANCELLED` (only cancelled) or `GET /v1/tours?includeCancelled=true` (all tours, cancelled included).

Response `200 OK`:
```json
{
  "tours": [
    {
      "tourId": "TOT-2026",
      "name": "Tour of Tamilnadu 2026",
      "startDate": "2026-02-10",
      "endDate": "2026-02-17",
      "status": "ACTIVE",
      "rideCount": 8,
      "selfQuitRidingAllowed": false,
      "paymentsEnabled": false,
      "description": "Annual coastal cycling tour",
      "provisionedAt": "2026-01-05T09:01:30Z",
      "createdAt": "2026-01-05T09:00:00Z",
      "updatedAt": "2026-02-09T18:00:00Z"
    }
  ],
  "count": 1
}
```

##### Create Tour

```http
POST /v1/tours
```
```json
{
  "tourId": "TOT-2026",
  "name": "Tour of Tamilnadu 2026",
  "startDate": "2026-02-10",
  "endDate": "2026-02-17",
  "rideCount": 8,
  "selfQuitRidingAllowed": false,
  "description": "Annual coastal cycling tour",
  "provisioning": true
}
```

Response `201 Created`. `provisioning` is not stored. `provisionedAt` is only present when `provisioning=true`:
```json
{
  "tourId": "TOT-2026",
  "name": "Tour of Tamilnadu 2026",
  "startDate": "2026-02-10",
  "endDate": "2026-02-17",
  "status": "PLANNING",
  "rideCount": 8,
  "selfQuitRidingAllowed": false,
  "paymentsEnabled": false,
  "createdAt": "2026-01-05T09:00:00Z",
  "updatedAt": "2026-01-05T09:01:30Z",
  "description": "Annual coastal cycling tour",
  "provisionedAt": "2026-01-05T09:01:30Z"
}
```

##### Update Tour

`TOT-2026` is already provisioned, so `provisioning` must be `false` or left out. Use [Re-provision Tour Tables](#re-provision-tour-tables) to add missing tables.

```http
PUT /v1/tours
```
```json
{
  "tourId": "TOT-2026",
  "status": "ACTIVE",
  "selfQuitRidingAllowed": true,
  "provisioning": false
}
```

Response `200 OK`:
```json
{
  "tour": {
    "tourId": "TOT-2026",
    "name": "Tour of Tamilnadu 2026",
    "startDate": "2026-02-10",
    "endDate": "2026-02-17",
    "status": "ACTIVE",
    "rideCount": 8,
    "selfQuitRidingAllowed": true,
    "paymentsEnabled": false,
    "description": "Annual coastal cycling tour",
    "provisionedAt": "2026-01-05T09:01:30Z",
    "createdAt": "2026-01-05T09:00:00Z",
    "updatedAt": "2026-02-09T18:00:00Z"
  },
  "provisioning": false,
  "provisionedTables": []
}
```

##### Re-provision Tour Tables

```http
PUT /v1/tours/TOT-2026/provision
```

Response `200 OK`. `provisionedTables` lists only the tables created by this call (`<stack>-<TableType>-<tourId>`):
```json
{
  "tour": {
    "tourId": "TOT-2026",
    "name": "Tour of Tamilnadu 2026",
    "startDate": "2026-02-10",
    "endDate": "2026-02-17",
    "status": "ACTIVE",
    "rideCount": 8,
    "selfQuitRidingAllowed": false,
    "paymentsEnabled": false,
    "description": "Annual coastal cycling tour",
    "provisionedAt": "2026-01-05T09:01:30Z",
    "createdAt": "2026-01-05T09:00:00Z",
    "updatedAt": "2026-02-09T18:00:00Z"
  },
  "provisionedTables": [
    "dev-Hotel-TOT-2026",
    "dev-RoomAllocation-TOT-2026"
  ]
}
```

##### Archive Tour

```http
POST /v1/tours/TOT-2026/archive?exportToS3=true&deleteTables=true
```

Response `200 OK`. Only non-empty tables are exported. `deletedTables` is a count:
```json
{
  "tour": {
    "tourId": "TOT-2026",
    "name": "Tour of Tamilnadu 2026",
    "startDate": "2026-02-10",
    "endDate": "2026-02-17",
    "status": "ARCHIVED",
    "rideCount": 8,
    "selfQuitRidingAllowed": false,
    "paymentsEnabled": false,
    "description": "Annual coastal cycling tour",
    "provisionedAt": "2026-01-05T09:01:30Z",
    "createdAt": "2026-01-05T09:00:00Z",
    "updatedAt": "2026-03-01T10:00:00Z",
    "archivedAt": "2026-03-01T10:00:00Z",
    "archiveExportKeys": {
      "TourRider": "archives/TOT-2026/TourRider.json",
      "Ride": "archives/TOT-2026/Ride.json",
      "CheckIn": "archives/TOT-2026/CheckIn.json",
      "EventRegistration": "archives/TOT-2026/EventRegistration.json"
    }
  },
  "exportedTables": ["TourRider", "Ride", "CheckIn", "EventRegistration"],
  "deletedTables": 15
}
```

A tour with a payment order in progress or a refund that is not final is not archived, whatever the query parameters; nothing is exported or deleted. The `Payment` table is exported even with `exportToS3=false`, and the export is kept for 8 years. See [Tour archive](payments.md#tour-archive).

Response `409 Conflict`:
```json
{
  "success": false,
  "error": {
    "code": "PAYMENTS_NOT_SETTLED",
    "message": "The tour has payments or refunds that are not final. Archive it once they are.",
    "details": {
      "ordersInProgress": 1,
      "refundsPending": 0
    }
  },
  "timestamp": "2026-03-01T10:00:00Z"
}
```

If an export fails, archiving stops and the tour status is unchanged. Tables processed before the failure are already exported and deleted. `details.deletedTables` counts them. Fix the cause and send the same request again to continue; `exportedTables` then includes the exports from earlier runs.

Response `500 Internal Server Error`:
```json
{
  "success": false,
  "error": {
    "code": "ARCHIVE_EXPORT_FAILED",
    "message": "Export of the Ride table failed, so archiving stopped without deleting it. Fix the issue and run archive again to continue.",
    "details": {
      "failedTable": "Ride",
      "deletedTables": 1
    }
  },
  "timestamp": "2026-03-01T10:00:00Z"
}
```

#### Riders Examples

##### Create Rider Profile

```http
POST /v1/riders/profile
```
```json
{
  "name": "John Doe",
  "email": "john@example.com",
  "phone": "+1234567890",
  "emergencyContact": {
    "name": "Jane Doe",
    "phone": "+0987654321",
    "relation": "Spouse"
  },
  "dateOfBirth": "1990-01-15",
  "gender": "Male",
  "address": {
    "line1": "123 Main St",
    "line2": "Apartment 4B",
    "city": "Chennai",
    "state": "Tamil Nadu",
    "country": "India",
    "postalCode": "600001"
  },
  "dietaryPreference": "VEG",
  "personalCode": "d157"
}
```

Response `201 Created` (`profileId` auto-generated, `personalCode` uppercased):
```json
{
  "profileId": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f",
  "name": "John Doe",
  "email": "john@example.com",
  "phone": "+1234567890",
  "emergencyContact": {
    "name": "Jane Doe",
    "phone": "+0987654321",
    "relation": "Spouse"
  },
  "dateOfBirth": "1990-01-15",
  "gender": "Male",
  "dietaryPreference": "VEG",
  "address": {
    "line1": "123 Main St",
    "line2": "Apartment 4B",
    "city": "Chennai",
    "state": "Tamil Nadu",
    "country": "India",
    "postalCode": "600001"
  },
  "createdAt": "2026-01-10T08:15:00Z",
  "updatedAt": "2026-01-10T08:15:00Z",
  "personalCode": "D157"
}
```

##### Create Rider Profile With Path profileId

Uses the path `profileId` instead of generating one, for example the ID returned by [Create Cognito Link](#create-cognito-link).

```http
POST /v1/riders/profile/CUSTOM-PROFILE-001
```
```json
{
  "name": "John Doe",
  "email": "john.custom@example.com",
  "phone": "+1234567890",
  "emergencyContact": {
    "name": "Jane Doe",
    "phone": "+0987654321",
    "relation": "Spouse"
  },
  "dateOfBirth": "1990-01-15",
  "gender": "Male",
  "address": {
    "line1": "123 Main St",
    "city": "Chennai",
    "country": "India",
    "postalCode": "600001"
  },
  "personalCode": "d220"
}
```

Response `201 Created`. `dietaryPreference` is returned as `null` when it isn't supplied:
```json
{
  "profileId": "CUSTOM-PROFILE-001",
  "name": "John Doe",
  "email": "john.custom@example.com",
  "phone": "+1234567890",
  "emergencyContact": {
    "name": "Jane Doe",
    "phone": "+0987654321",
    "relation": "Spouse"
  },
  "dateOfBirth": "1990-01-15",
  "gender": "Male",
  "dietaryPreference": null,
  "address": {
    "line1": "123 Main St",
    "city": "Chennai",
    "country": "India",
    "postalCode": "600001"
  },
  "createdAt": "2026-02-10T10:30:00Z",
  "updatedAt": "2026-02-10T10:30:00Z",
  "personalCode": "D220"
}
```

Conflict response when `profileId` already exists (`409`, full envelope):
```json
{
  "success": false,
  "error": {
    "code": "PROFILE_ALREADY_EXISTS",
    "message": "Rider profile 'CUSTOM-PROFILE-001' already exists"
  },
  "timestamp": "2026-02-10T10:30:00Z"
}
```

##### Get Cognito Link

```http
GET /v1/riders/link/c1536d0a-e071-707f-571e-9526433c84ac
```

Response `200 OK`:
```json
{
  "profileId": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f"
}
```

##### Create Cognito Link

```http
POST /v1/riders/link/c1536d0a-e071-707f-571e-9526433c84ac
```

Response `201 Created` (new `profileId` generated for the rider-app user):
```json
{
  "cognitoUserName": "c1536d0a-e071-707f-571e-9526433c84ac",
  "profileId": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f"
}
```

##### Delete Cognito Link

```http
DELETE /v1/riders/link/c1536d0a-e071-707f-571e-9526433c84ac
```

Response `200 OK`:
```json
{
  "cognitoUserName": "c1536d0a-e071-707f-571e-9526433c84ac",
  "deleted": true
}
```

##### Get Rider Profile

```http
GET /v1/riders/profile/3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f
```

Response `200 OK`:
```json
{
  "profileId": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f",
  "name": "John Doe",
  "email": "john@example.com",
  "phone": "+1234567890",
  "emergencyContact": {
    "name": "Jane Doe",
    "phone": "+0987654321",
    "relation": "Spouse"
  },
  "dateOfBirth": "1990-01-15",
  "gender": "Male",
  "dietaryPreference": "VEG",
  "address": {
    "line1": "123 Main St",
    "line2": "Apartment 4B",
    "city": "Chennai",
    "state": "Tamil Nadu",
    "country": "India",
    "postalCode": "600001"
  },
  "personalCode": "D157",
  "photoS3Key": "profiles/3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f/0b7d4e2a-9c1f-4a8e-b6d3-5f2e1a7c9d40.jpg",
  "createdAt": "2026-01-10T08:15:00Z",
  "updatedAt": "2026-01-12T19:05:00Z"
}
```

##### List Rider Tour Participations

```http
GET /v1/profile/3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f/tours
```

Response `200 OK` (items are `RiderTours` records as stored; see [Data model](data-model.md)):
```json
{
  "profileId": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f",
  "count": 1,
  "tours": [
    {
      "profileId": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f",
      "tourId": "TOT-2026",
      "appliedOn": "2025-12-01T10:00:00Z",
      "confirmedOn": "2025-12-20T10:00:00Z",
      "tourFeePaidOn": "2026-01-05T12:00:00Z",
      "registeredOn": "2026-01-15T10:00:00Z",
      "riderId": "R57",
      "status": "REGISTERED",
      "updatedAt": "2026-01-15T10:00:00Z"
    }
  ]
}
```

##### Get Rider Tour Participation

```http
GET /v1/profile/3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f/tours/TOT-2026
```

Response `200 OK`: a single `RiderTours` record, the same object as the `tours[0]` item in [List Rider Tour Participations](#list-rider-tour-participations).

##### Update Rider Profile

Every request must include all mandatory profile fields. This example also saves the `photoS3Key` returned by [Get Profile Picture Upload URL](#get-profile-picture-upload-url).

```http
PUT /v1/riders/profile/3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f
```
```json
{
  "name": "John Doe",
  "email": "john@example.com",
  "phone": "+1234567890",
  "emergencyContact": {
    "name": "Jane Doe",
    "phone": "+0987654321",
    "relation": "Spouse"
  },
  "dateOfBirth": "1990-01-15",
  "gender": "Male",
  "address": {
    "line1": "123 Main St",
    "line2": "Apartment 4B",
    "city": "Chennai",
    "state": "Tamil Nadu",
    "country": "India",
    "postalCode": "600001"
  },
  "photoS3Key": "profiles/3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f/0b7d4e2a-9c1f-4a8e-b6d3-5f2e1a7c9d40.jpg"
}
```

Response `200 OK`: the full updated profile, the same object as [Get Rider Profile](#get-rider-profile).

##### Get Profile Picture Upload URL

```http
POST /v1/riders/profile/3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f/picture
```
```json
{
  "contentType": "image/jpeg"
}
```

Response `200 OK`:
```json
{
  "uploadUrl": "https://<photos-bucket>.s3.amazonaws.com/profiles/3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f/0b7d4e2a-9c1f-4a8e-b6d3-5f2e1a7c9d40.jpg?X-Amz-Algorithm=AWS4-HMAC-SHA256&...",
  "photoS3Key": "profiles/3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f/0b7d4e2a-9c1f-4a8e-b6d3-5f2e1a7c9d40.jpg",
  "contentType": "image/jpeg",
  "expiresIn": 300,
  "profileId": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f"
}
```

##### Get Profile Picture Download URL

```http
GET /v1/riders/profile/3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f/picture?expiresIn=600
```

Response `200 OK`:
```json
{
  "downloadUrl": "https://<photos-bucket>.s3.amazonaws.com/profiles/3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f/0b7d4e2a-9c1f-4a8e-b6d3-5f2e1a7c9d40.jpg?X-Amz-Algorithm=AWS4-HMAC-SHA256&...",
  "photoS3Key": "profiles/3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f/0b7d4e2a-9c1f-4a8e-b6d3-5f2e1a7c9d40.jpg",
  "expiresIn": 600,
  "profileId": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f"
}
```

##### List Tour Riders

```http
GET /v1/tours/TOT-2026/riders
```

Response `200 OK`. Each rider includes its full `profile` and a copy of `personalCode`:
```json
{
  "riders": [
    {
      "riderId": "R57",
      "profileId": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f",
      "status": "ACTIVE",
      "registeredAt": "2026-01-15T10:00:00Z",
      "createdAt": "2026-01-15T10:00:00Z",
      "updatedAt": "2026-01-20T09:00:00Z",
      "experienceLevel": "Intermediate",
      "specialRequirements": "Vegetarian meals",
      "profile": { ... },
      "personalCode": "D157"
    },
    {
      "riderId": "R12",
      "profileId": "8a1d4f2b-6c3e-4f5a-9b7c-0d1e2f3a4b5c",
      "status": "ACTIVE",
      "registeredAt": "2026-01-16T11:30:00Z",
      "createdAt": "2026-01-16T11:30:00Z",
      "updatedAt": "2026-01-20T09:00:00Z",
      "profile": {
        "profileId": "8a1d4f2b-6c3e-4f5a-9b7c-0d1e2f3a4b5c",
        "name": "Priya Raman",
        "email": "priya.raman@example.com",
        "phone": "+919840012345",
        "emergencyContact": {
          "name": "Karthik Raman",
          "phone": "+919840054321",
          "relation": "Brother"
        },
        "dateOfBirth": "1992-07-04",
        "gender": "Female",
        "dietaryPreference": "NON_VEG",
        "address": {
          "line1": "45 Race Course Road",
          "city": "Coimbatore",
          "country": "India",
          "postalCode": "641018"
        },
        "personalCode": "P012",
        "createdAt": "2026-01-11T09:00:00Z",
        "updatedAt": "2026-01-11T09:00:00Z"
      },
      "personalCode": "P012"
    }
  ],
  "count": 2,
  "tourId": "TOT-2026"
}
```
`R57.profile` is the object shown in [Get Rider Profile](#get-rider-profile).

##### List Tour Rider Names

```http
GET /v1/tours/TOT-2026/riders/names
```

Response `200 OK` (sorted by numeric rider ID):
```json
{
  "riders": [
    { "riderId": "R12", "name": "Priya Raman", "personalCode": "P012" },
    { "riderId": "R57", "name": "John Doe", "personalCode": "D157" }
  ],
  "count": 2,
  "tourId": "TOT-2026"
}
```

##### Get Tour Rider

```http
GET /v1/tours/TOT-2026/riders/R57
```

Response `200 OK`: the `R57` item from [List Tour Riders](#list-tour-riders), including `profile` and `personalCode`.

##### Exit Rider

```http
POST /v1/tours/TOT-2026/riders/R12/exit
```
```json
{
  "baggageDisposition": "RETAINED",
  "note": "Bag kept in support vehicle"
}
```

Response `200 OK`. With `WITH_RIDER`, the response has `baggageReleasedAt`/`baggageReleasedBy` instead of `baggageExitedAt`/`baggageExitedBy`:
```json
{
  "riderId": "R12",
  "profileId": "8a1d4f2b-6c3e-4f5a-9b7c-0d1e2f3a4b5c",
  "status": "EXITED",
  "registeredAt": "2026-01-16T11:30:00Z",
  "createdAt": "2026-01-16T11:30:00Z",
  "updatedAt": "2026-02-13T15:00:00Z",
  "prevStatus": "ACTIVE",
  "exitedAt": "2026-02-13T15:00:00Z",
  "exitedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "baggageStatus": "RETAINED",
  "baggageExitNote": "Bag kept in support vehicle",
  "baggageExitedAt": "2026-02-13T15:00:00Z",
  "baggageExitedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
}
```

##### Cancel Rider Exit

```http
POST /v1/tours/TOT-2026/riders/R12/exit/cancel
```

Response `200 OK`. `status` is restored from `prevStatus`, `baggageStatus` is reset to `ACTIVE`, and the exit and baggage audit fields are removed:
```json
{
  "riderId": "R12",
  "profileId": "8a1d4f2b-6c3e-4f5a-9b7c-0d1e2f3a4b5c",
  "status": "ACTIVE",
  "registeredAt": "2026-01-16T11:30:00Z",
  "createdAt": "2026-01-16T11:30:00Z",
  "updatedAt": "2026-02-14T09:00:00Z",
  "baggageStatus": "ACTIVE"
}
```

##### Release Rider Baggage

Valid only while `baggageStatus` is `RETAINED`, i.e. after [Exit Rider](#exit-rider) and before the exit is cancelled.

```http
POST /v1/tours/TOT-2026/riders/R12/baggage/release
```
```json
{
  "note": "Handed over at Madurai hotel"
}
```

Response `200 OK`:
```json
{
  "riderId": "R12",
  "profileId": "8a1d4f2b-6c3e-4f5a-9b7c-0d1e2f3a4b5c",
  "status": "EXITED",
  "registeredAt": "2026-01-16T11:30:00Z",
  "createdAt": "2026-01-16T11:30:00Z",
  "updatedAt": "2026-02-14T08:00:00Z",
  "prevStatus": "ACTIVE",
  "exitedAt": "2026-02-13T15:00:00Z",
  "exitedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "baggageStatus": "WITH_RIDER",
  "baggageExitNote": "Handed over at Madurai hotel",
  "baggageExitedAt": "2026-02-13T15:00:00Z",
  "baggageExitedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "baggageReleasedAt": "2026-02-14T08:00:00Z",
  "baggageReleasedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
}
```

##### Get Rider Statistics

```http
GET /v1/tours/TOT-2026/riders/R57/statistics
```

Response `200 OK`:
```json
{
  "riderId": "R57",
  "tourId": "TOT-2026",
  "totalRides": 8,
  "ridesCompleted": 1,
  "ridesNotCompleted": 0,
  "currentStreak": 1,
  "totalDistance": 65.5,
  "totalCheckins": 1,
  "quitRiding": false
}
```

#### Artifacts Examples

##### Presign Tour Artifact Upload

```http
POST /v1/artifacts/tour/presign-upload
```
```json
{
  "tourId": "TOT-2026",
  "artifactId": "ride-plan",
  "contentType": "application/pdf"
}
```

Response `200 OK`. `title` comes from the `ARTIFACTS` config `description`, and `version` increases on every re-upload:
```json
{
  "artifactFor": "TOT-2026",
  "artifactId": "ride-plan",
  "s3Key": "tours/TOT-2026/ride-plan.pdf",
  "contentType": "application/pdf",
  "uploadUrl": "https://<artifacts-bucket>.s3.amazonaws.com/tours/TOT-2026/ride-plan.pdf?X-Amz-Algorithm=AWS4-HMAC-SHA256&...",
  "expiresIn": 300,
  "version": 1,
  "title": "Tour of Tamil Nadu - Ride Plan"
}
```

##### Presign Ride Artifact Upload

```http
POST /v1/artifacts/ride/presign-upload
```
```json
{
  "tourId": "TOT-2026",
  "rideId": "RIDE001",
  "artifactId": "gpx-file",
  "contentType": "application/gpx+xml"
}
```

Response `200 OK`:
```json
{
  "artifactFor": "TOT-2026#RIDE001",
  "artifactId": "gpx-file",
  "s3Key": "tours/TOT-2026/rides/RIDE001/gpx-file.gpx",
  "contentType": "application/gpx+xml",
  "uploadUrl": "https://<artifacts-bucket>.s3.amazonaws.com/tours/TOT-2026/rides/RIDE001/gpx-file.gpx?X-Amz-Algorithm=AWS4-HMAC-SHA256&...",
  "expiresIn": 300,
  "version": 1,
  "title": "Ride route GPX File"
}
```

##### Delete Tour Artifact

```http
DELETE /v1/artifacts/tour/TOT-2026/ride-plan
```

Response `200 OK`:
```json
{
  "artifactFor": "TOT-2026",
  "artifactId": "ride-plan",
  "deleted": true,
  "s3Key": "tours/TOT-2026/ride-plan.pdf"
}
```

##### Delete Ride Artifact

```http
DELETE /v1/artifacts/ride/TOT-2026/RIDE001/gpx-file
```

Response `200 OK`:
```json
{
  "artifactFor": "TOT-2026#RIDE001",
  "artifactId": "gpx-file",
  "deleted": true,
  "s3Key": "tours/TOT-2026/rides/RIDE001/gpx-file.gpx"
}
```

##### Get Tour Artifacts

```http
GET /v1/tours/TOT-2026/artifacts?expiresIn=900
```

Response `200 OK`. `data` is an array, or `[]` when there are no artifacts:
```json
[
  {
    "artifactId": "ride-plan",
    "s3Key": "tours/TOT-2026/ride-plan.pdf",
    "contentType": "application/pdf",
    "version": 1,
    "title": "Tour of Tamil Nadu - Ride Plan",
    "downloadUrl": "https://<artifacts-bucket>.s3.amazonaws.com/tours/TOT-2026/ride-plan.pdf?X-Amz-Algorithm=AWS4-HMAC-SHA256&...",
    "expiresIn": 900,
    "createdAt": "2026-01-25T10:00:00Z",
    "updatedAt": "2026-01-25T10:00:00Z"
  }
]
```

##### Get Ride Artifacts

```http
GET /v1/tours/TOT-2026/rides/RIDE001/artifacts?artifactId=gpx-file
```

Response `200 OK`:
```json
[
  {
    "artifactId": "gpx-file",
    "s3Key": "tours/TOT-2026/rides/RIDE001/gpx-file.gpx",
    "contentType": "application/gpx+xml",
    "version": 1,
    "title": "Ride route GPX File",
    "downloadUrl": "https://<artifacts-bucket>.s3.amazonaws.com/tours/TOT-2026/rides/RIDE001/gpx-file.gpx?X-Amz-Algorithm=AWS4-HMAC-SHA256&...",
    "expiresIn": 900,
    "createdAt": "2026-01-26T10:00:00Z",
    "updatedAt": "2026-01-26T10:00:00Z"
  }
]
```

#### Rides Examples

##### Get Today's Ride

```http
GET /v1/tours/TOT-2026/rides/today
```

Response `200 OK`: the ride scheduled for the current UTC date, in the same shape as [Get Ride](#get-ride). Returns `404 NO_ACTIVE_RIDE` when no ride is scheduled today.

##### List Rides

```http
GET /v1/tours/TOT-2026/rides?status=STARTED
```

Response `200 OK`:
```json
{
  "rides": [ { ... } ],
  "count": 1,
  "tourId": "TOT-2026"
}
```
Each item in `rides` is a ride object as shown in [Get Ride](#get-ride).

##### Get Ride

```http
GET /v1/tours/TOT-2026/rides/RIDE001
```

Response `200 OK` (ride in progress with PS1 open):
```json
{
  "rideId": "RIDE001",
  "date": "2026-02-11",
  "rideNo": 1,
  "name": "Geneva to Lausanne",
  "startLocation": "Geneva Central",
  "finishLocation": "Lausanne",
  "totalDistance": 65.5,
  "flagOffTime": "08:00",
  "stages": [
    { "stageId": "S000", "stageNumber": 0, "type": "START", "name": "Start", "selfCheckInAllowed": true, "selfNotRidingAllowed": false },
    {
      "stageId": "S001",
      "stageNumber": 1,
      "type": "PIT_STOP",
      "name": "PS1",
      "estimatedOpenTime": 90,
      "pitStopDuration": 45,
      "selfCheckInAllowed": false,
      "pitStopStatus": "OPEN",
      "openedAt": "2026-02-11T09:25:00Z"
    },
    { "stageId": "S002", "stageNumber": 2, "type": "FINISH", "name": "Finish", "selfCheckInAllowed": true }
  ],
  "floats": [
    { "floatNo": 1, "floatToStage": 1 }
  ],
  "status": "STARTED",
  "openTime": "07:30",
  "closeTime": "13:30",
  "description": "Coastal stage with one pit stop",
  "selfCheckInAllowed": true,
  "selfQuitRidingAllowed": true,
  "selfService": {
    "quitRidingAllowed": true,
    "notRidingAllowed": false,
    "stages": [
      { "stageNumber": 0, "stageId": "S000", "stageType": "START", "checkInAllowed": true },
      { "stageNumber": 1, "stageId": "S001", "stageType": "PIT_STOP", "checkInAllowed": false },
      { "stageNumber": 2, "stageId": "S002", "stageType": "FINISH", "checkInAllowed": true }
    ]
  },
  "createdAt": "2026-01-20T12:00:00Z",
  "updatedAt": "2026-02-11T09:25:00Z",
  "openedAt": "2026-02-11T07:30:05Z",
  "startedAt": "2026-02-11T08:00:10Z"
}
```

##### Create Ride

```http
POST /v1/tours/TOT-2026/rides
```
```json
{
  "rideId": "RIDE001",
  "date": "2026-02-11",
  "rideNo": 1,
  "name": "Geneva to Lausanne",
  "startLocation": "Geneva Central",
  "finishLocation": "Lausanne",
  "totalDistance": 65.5,
  "openTime": "07:30",
  "flagOffTime": "08:00",
  "closeTime": "13:30",
  "selfCheckInAllowed": true,
  "selfQuitRidingAllowed": true,
  "floats": [
    {
      "floatNo": 1,
      "floatToStage": 1
    }
  ],
  "stages": [
    {
      "stageId": "S000",
      "stageNumber": 0,
      "type": "START",
      "name": "Start",
      "selfCheckInAllowed": true,
      "selfNotRidingAllowed": false
    },
    {
      "stageId": "S001",
      "stageNumber": 1,
      "type": "PIT_STOP",
      "name": "PS1",
      "estimatedOpenTime": 90,
      "pitStopDuration": 45,
      "selfCheckInAllowed": false
    },
    {
      "stageId": "S002",
      "stageNumber": 2,
      "type": "FINISH",
      "name": "Finish",
      "selfCheckInAllowed": true
    }
  ]
}
```

Response `201 Created` (new rides start as `PLANNED`):
```json
{
  "rideId": "RIDE001",
  "date": "2026-02-11",
  "rideNo": 1,
  "name": "Geneva to Lausanne",
  "startLocation": "Geneva Central",
  "finishLocation": "Lausanne",
  "totalDistance": 65.5,
  "flagOffTime": "08:00",
  "stages": [
    { "stageId": "S000", "stageNumber": 0, "type": "START", "name": "Start", "selfCheckInAllowed": true, "selfNotRidingAllowed": false },
    { "stageId": "S001", "stageNumber": 1, "type": "PIT_STOP", "name": "PS1", "estimatedOpenTime": 90, "pitStopDuration": 45, "selfCheckInAllowed": false },
    { "stageId": "S002", "stageNumber": 2, "type": "FINISH", "name": "Finish", "selfCheckInAllowed": true }
  ],
  "floats": [
    { "floatNo": 1, "floatToStage": 1 }
  ],
  "status": "PLANNED",
  "openTime": "07:30",
  "closeTime": "13:30",
  "selfCheckInAllowed": true,
  "selfQuitRidingAllowed": true,
  "createdAt": "2026-01-20T12:00:00Z",
  "updatedAt": "2026-01-20T12:00:00Z"
}
```

##### Update Ride

```http
PUT /v1/tours/TOT-2026/rides/RIDE001
```
```json
{
  "description": "Coastal stage with one pit stop",
  "selfCheckInAllowed": true,
  "selfQuitRidingAllowed": true,
  "stages": [
    { "stageId": "S000", "stageNumber": 0, "type": "START", "name": "Start", "selfCheckInAllowed": true, "selfNotRidingAllowed": false },
    { "stageId": "S001", "stageNumber": 1, "type": "PIT_STOP", "name": "PS1", "selfCheckInAllowed": false },
    { "stageId": "S002", "stageNumber": 2, "type": "FINISH", "name": "Finish", "selfCheckInAllowed": true }
  ]
}
```

Response `200 OK`: the full updated ride. This is the [Create Ride](#create-ride) response plus `"description": "Coastal stage with one pit stop"` and a new `updatedAt`. When `stages` are sent, live pit-stop fields (`pitStopStatus`, `openedAt`, `closedAt`) are kept.

To restore defaults, send `"selfCheckInAllowed": null` and/or `"selfQuitRidingAllowed": null` in a ride update. The cleared fields are omitted from the stored ride and response; calculated `selfService` values still reflect the inherited settings.

##### Open Pit Stop

Called by a `PS_1_USER` (or `SUPER_USER`/`ADMINISTRATOR`) while the ride is `STARTED`.

```http
POST /v1/tours/TOT-2026/rides/RIDE001/stages/1/pitstop/open
```

Response `200 OK`: the full ride object ([Get Ride](#get-ride)). This call changes:
```json
{
  "stages": [
    { "stageId": "S000", "stageNumber": 0, "type": "START", "name": "Start" },
    { "stageId": "S001", "stageNumber": 1, "type": "PIT_STOP", "name": "PS1", "estimatedOpenTime": 90, "pitStopDuration": 45, "pitStopStatus": "OPEN", "openedAt": "2026-02-11T09:25:00Z" },
    { "stageId": "S002", "stageNumber": 2, "type": "FINISH", "name": "Finish" }
  ],
  "updatedAt": "2026-02-11T09:25:00Z"
}
```

##### Close Pit Stop

```http
POST /v1/tours/TOT-2026/rides/RIDE001/stages/1/pitstop/close
```

Response `200 OK`: the full ride object. This call changes:
```json
{
  "stages": [
    { "stageId": "S000", "stageNumber": 0, "type": "START", "name": "Start" },
    { "stageId": "S001", "stageNumber": 1, "type": "PIT_STOP", "name": "PS1", "estimatedOpenTime": 90, "pitStopDuration": 45, "pitStopStatus": "CLOSED", "openedAt": "2026-02-11T09:25:00Z", "closedAt": "2026-02-11T11:40:00Z" },
    { "stageId": "S002", "stageNumber": 2, "type": "FINISH", "name": "Finish" }
  ],
  "updatedAt": "2026-02-11T11:40:00Z"
}
```

##### Open Today's Ride

```http
POST /v1/tours/TOT-2026/rides/open
```

Response `200 OK`: the full ride object for the current UTC date. This call changes:
```json
{
  "status": "OPEN",
  "openedAt": "2026-02-11T07:30:05Z",
  "updatedAt": "2026-02-11T07:30:05Z"
}
```

##### Start Today's Ride

```http
POST /v1/tours/TOT-2026/rides/start
```

Response `200 OK`: the full ride object for the current UTC date. This call changes:
```json
{
  "status": "STARTED",
  "startedAt": "2026-02-11T08:00:10Z",
  "updatedAt": "2026-02-11T08:00:10Z"
}
```

##### Close Ride

```http
POST /v1/tours/TOT-2026/rides/RIDE001/close
```

Response `200 OK`: the full ride object. This call changes:
```json
{
  "status": "CLOSED",
  "closedAt": "2026-02-11T14:05:00Z",
  "updatedAt": "2026-02-11T14:05:00Z"
}
```

#### Check-Ins Examples

##### Create Check-In

Float check-in for `R57`. Other check-in types use the same request: a normal check-in sets `isFloat=false` and drops `floatNo`; Not Riding and Quit Riding set their flag and may leave out `stageNumber`.

```http
POST /v1/tours/TOT-2026/checkins
```
```json
{
  "riderId": "R57",
  "rideId": "RIDE001",
  "stageNumber": 0,
  "method": "QR_SCAN",
  "isNotRiding": false,
  "isFloat": true,
  "floatNo": 1,
  "isQuitRiding": false,
  "timestamp": "2026-02-11T10:30:00Z",
  "notes": "Boarded float 1"
}
```

Response `201 Created`. The server generates `checkInId` as a UUID; `status` is derived from the flags (`CHECKED_IN`, `FLOAT`, `NOT_RIDING`, `QUIT_RIDING`):
```json
{
  "checkInId": "4c5d2b96-b8d6-4ce2-a316-c6238a20cdd4",
  "riderId": "R57",
  "rideId": "RIDE001",
  "timestamp": "2026-02-11T10:30:00Z",
  "checkedInBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "method": "QR_SCAN",
  "isNotRiding": false,
  "isFloat": true,
  "floatNo": 1,
  "isQuitRiding": false,
  "isManualEntry": false,
  "createdAt": "2026-02-11T10:30:02Z",
  "status": "FLOAT",
  "stageNumber": 0,
  "stageId": "S000",
  "notes": "Boarded float 1"
}
```

##### List Ride Check-Ins

```http
GET /v1/tours/TOT-2026/rides/RIDE001/checkins
```

Response `200 OK` (cancelled check-ins excluded):
```json
{
  "checkIns": [
    {
      "checkInId": "d468819d-192d-4bc1-9617-7964647ca1c4",
      "riderId": "R12",
      "rideId": "RIDE001",
      "timestamp": "2026-02-11T07:52:00Z",
      "checkedInBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
      "method": "QR_SCAN",
      "isNotRiding": false,
      "isFloat": false,
      "isQuitRiding": false,
      "isManualEntry": false,
      "createdAt": "2026-02-11T07:52:01Z",
      "status": "CHECKED_IN",
      "stageNumber": 0,
      "stageId": "S000"
    },
    {
      "checkInId": "8ea41af0-4a50-4388-95c5-090fd696f77c",
      "riderId": "R57",
      "rideId": "RIDE001",
      "timestamp": "2026-02-11T10:30:00Z",
      "checkedInBy": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f",
      "method": "SELF_SERVICE",
      "isNotRiding": false,
      "isFloat": false,
      "isQuitRiding": false,
      "isManualEntry": false,
      "createdAt": "2026-02-11T10:30:02Z",
      "status": "CHECKED_IN",
      "stageNumber": 0,
      "stageId": "S000",
      "notes": "At the start"
    }
  ],
  "count": 2,
  "rideId": "RIDE001",
  "tourId": "TOT-2026"
}
```

##### List Rider Check-Ins

```http
GET /v1/tours/TOT-2026/riders/R57/checkins
```

Response `200 OK` (all rides, cancelled excluded):
```json
{
  "tourId": "TOT-2026",
  "riderId": "R57",
  "checkIns": [
    {
      "checkInId": "8ea41af0-4a50-4388-95c5-090fd696f77c",
      "riderId": "R57",
      "rideId": "RIDE001",
      "timestamp": "2026-02-11T10:30:00Z",
      "checkedInBy": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f",
      "method": "SELF_SERVICE",
      "isNotRiding": false,
      "isFloat": false,
      "isQuitRiding": false,
      "isManualEntry": false,
      "createdAt": "2026-02-11T10:30:02Z",
      "status": "CHECKED_IN",
      "stageNumber": 0,
      "stageId": "S000",
      "notes": "At the start"
    }
  ],
  "count": 1
}
```

##### List Rider Check-Ins for Ride Number

```http
GET /v1/tours/TOT-2026/riders/R57/rides/1/checkins
```

Response `200 OK`: same as [List Rider Check-Ins](#list-rider-check-ins), limited to ride number `1`, with an extra `"rideNo": 1` field next to `riderId`.

##### Cancel Check-In

Cancels `R12`'s stage 1 check-in `701de291-6d5c-44ce-9a81-c5ab3b891c10`.

```http
POST /v1/tours/TOT-2026/rides/RIDE001/checkins/701de291-6d5c-44ce-9a81-c5ab3b891c10/cancel
```
```json
{
  "status": "CANCELLED",
  "prevStatus": "CHECKED_IN"
}
```

Response `200 OK`:
```json
{
  "rideId": "RIDE001",
  "checkInId": "701de291-6d5c-44ce-9a81-c5ab3b891c10",
  "riderId": "R12",
  "timestamp": "2026-02-11T09:48:00Z",
  "checkedInBy": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
  "method": "QR_SCAN",
  "isNotRiding": false,
  "isFloat": false,
  "isQuitRiding": false,
  "isManualEntry": false,
  "createdAt": "2026-02-11T09:48:01Z",
  "status": "CANCELLED",
  "stageNumber": 1,
  "stageId": "S001",
  "prevStatus": "CHECKED_IN",
  "cancelledBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "cancelledAt": "2026-02-11T09:55:00Z"
}
```

##### Rider Self Check-In

The Rider API derives `riderId` from the authenticated login. The request accepts exactly one of `stageNumber`, `isNotRiding: true`, or `isQuitRiding: true`; `riderId` and other fields are rejected.

```http
POST /v1/tours/TOT-2026/rides/RIDE001/self-checkins
```
```json
{
  "stageNumber": 0,
  "timestamp": "2026-02-11T07:52:00Z",
  "notes": "At the start"
}
```

Response `201 Created`, same record shape as [Create Check-In](#create-check-in):
```json
{
  "checkInId": "8ea41af0-4a50-4388-95c5-090fd696f77c",
  "riderId": "R57",
  "rideId": "RIDE001",
  "timestamp": "2026-02-11T07:52:00Z",
  "checkedInBy": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f",
  "method": "SELF_SERVICE",
  "isNotRiding": false,
  "isFloat": false,
  "isQuitRiding": false,
  "isManualEntry": false,
  "createdAt": "2026-02-11T07:52:01Z",
  "status": "CHECKED_IN",
  "stageNumber": 0,
  "stageId": "S000",
  "notes": "At the start"
}
```

##### Cancel Rider Self Check-In

```http
POST /v1/tours/TOT-2026/rides/RIDE001/self-checkins/8ea41af0-4a50-4388-95c5-090fd696f77c/cancel
```

Response `200 OK`. Quit Riding records are never cancellable through this Rider API endpoint:
```json
{
  "checkInId": "8ea41af0-4a50-4388-95c5-090fd696f77c",
  "riderId": "R57",
  "rideId": "RIDE001",
  "timestamp": "2026-02-11T07:52:00Z",
  "checkedInBy": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f",
  "method": "SELF_SERVICE",
  "status": "CANCELLED",
  "prevStatus": "CHECKED_IN",
  "cancelledBy": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f",
  "cancelledAt": "2026-02-11T07:55:00Z"
}
```

##### Get Ride Dashboard

```http
GET /v1/tours/TOT-2026/rides/RIDE001/dashboard
If-None-Match: "c0ffee0000000000000000000000beef"
```

Response `200 OK` (with `ETag` header). `ride` is the object from [Get Ride](#get-ride), and `checkIns` are the active check-ins from [List Ride Check-Ins](#list-ride-check-ins):
```json
{
  "ride": { ... },
  "riders": [
    {
      "riderId": "R12",
      "profileId": "8a1d4f2b-6c3e-4f5a-9b7c-0d1e2f3a4b5c",
      "status": "ACTIVE",
      "name": "Priya Raman",
      "email": "priya.raman@example.com",
      "phone": "+919840012345",
      "emergencyContact": { "name": "Karthik Raman", "phone": "+919840054321", "relation": "Brother" },
      "photoS3Key": null
    },
    {
      "riderId": "R57",
      "profileId": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f",
      "status": "ACTIVE",
      "name": "John Doe",
      "email": "john@example.com",
      "phone": "+1234567890",
      "emergencyContact": { "name": "Jane Doe", "phone": "+0987654321", "relation": "Spouse" },
      "photoS3Key": "profiles/3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f/0b7d4e2a-9c1f-4a8e-b6d3-5f2e1a7c9d40.jpg"
    }
  ],
  "checkIns": [ { ... }, { ... } ],
  "summary": {
    "totalRiders": 2,
    "checkedIn": 2,
    "notRiding": 0,
    "quitRiding": 0,
    "notCheckedIn": 0
  }
}
```

##### Get Ride Dashboard Progress

```http
GET /v1/tours/TOT-2026/rides/RIDE001/dashboard/progress
```

Response `200 OK` (with `ETag` header). `checkIns` has the same items as [List Ride Check-Ins](#list-ride-check-ins). `cancelled` holds cancelled check-ins as in [Cancel Check-In](#cancel-check-in). `dataVersion` is the latest timestamp across the ride, riders, and check-ins:
```json
{
  "rideId": "RIDE001",
  "checkIns": [ { ... }, { ... } ],
  "cancelled": [ { ... } ],
  "summary": {
    "totalRiders": 2,
    "checkedIn": 2,
    "notRiding": 0,
    "quitRiding": 0,
    "notCheckedIn": 0
  },
  "dataVersion": "2026-02-11T10:30:02Z"
}
```

##### Get Rider Ride Details

```http
GET /v1/tours/TOT-2026/rides/RIDE001/riders/R57/details
```

Response `200 OK` (with `ETag` header). `latestStatus` is one of `NOT_CHECKED_IN`, `CHECKED_IN`, `FLOAT`, `NOT_RIDING`, `QUIT_RIDING`:
```json
{
  "rider": {
    "riderId": "R57",
    "profileId": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f",
    "name": "John Doe",
    "phone": "+1234567890",
    "personalCode": "D157",
    "photoS3Key": "profiles/3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f/0b7d4e2a-9c1f-4a8e-b6d3-5f2e1a7c9d40.jpg"
  },
  "checkInTimeline": [
    {
      "checkInId": "56fb2721-7c83-4c9c-9c9a-f1c96f0b58bb",
      "stageNumber": 0,
      "stageId": "S000",
      "isNotRiding": false,
      "isFloat": true,
      "floatNo": 1,
      "isQuitRiding": false,
      "timestamp": "2026-02-11T10:30:00Z"
    }
  ],
  "latestStatus": "FLOAT"
}
```

#### Events Examples

##### List Events

```http
GET /v1/tours/TOT-2026/events
```

Response `200 OK` (sorted by `eventId`):
```json
{
  "items": [ { ... } ]
}
```
Each item is an event definition as shown in [Get Event](#get-event).

##### Get Event

```http
GET /v1/tours/TOT-2026/events/EVT-BAGLOAD
```

Response `200 OK`:
```json
{
  "eventId": "EVT-BAGLOAD",
  "eventName": "Baggage Loading",
  "eventType": "REPEATING",
  "location": "Hotel lobby",
  "sequenceEnforced": true,
  "defaultAllowedTypeCodes": ["3", "4", "5"],
  "registrationEnabled": true,
  "selfServiceAllowed": true,
  "activities": [
    {
      "activityId": "ACT-001",
      "name": "Collected from room",
      "sequenceNo": 1,
      "enabled": true,
      "mandatory": false,
      "allowedTypeCodes": [],
      "allowOptOut": true,
      "selfServiceAllowed": true,
      "prerequisiteActivityIds": [],
      "restrictToAssignedUsers": true,
      "variantOptions": [],
      "notes": "Riders may bring bags to the lobby"
    },
    {
      "activityId": "ACT-002",
      "name": "Tagged at lobby",
      "sequenceNo": 2,
      "enabled": true,
      "mandatory": false,
      "allowedTypeCodes": [],
      "allowOptOut": false,
      "prerequisiteActivityIds": [],
      "restrictToAssignedUsers": true,
      "variantOptions": [],
      "notes": ""
    },
    {
      "activityId": "ACT-003",
      "name": "Loaded to truck",
      "sequenceNo": 3,
      "enabled": true,
      "mandatory": true,
      "allowedTypeCodes": [],
      "allowOptOut": false,
      "prerequisiteActivityIds": [],
      "restrictToAssignedUsers": true,
      "variantOptions": [],
      "notes": ""
    }
  ],
  "createdAt": "2026-01-25T09:00:00Z",
  "updatedAt": "2026-01-28T11:00:00Z",
  "updatedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
}
```

##### Create Event

Omitted activity fields get defaults (`enabled=true`, `mandatory=false`, `allowOptOut=false`, `restrictToAssignedUsers=true`, empty lists, `notes=""`). An empty `allowedTypeCodes` means the activity uses `defaultAllowedTypeCodes`.

```http
POST /v1/tours/TOT-2026/events
```
```json
{
  "eventId": "EVT-BAGLOAD",
  "eventName": "Baggage Loading",
  "eventType": "REPEATING",
  "location": "Origin hotel",
  "sequenceEnforced": true,
  "defaultAllowedTypeCodes": ["3", "4", "5"],
  "registrationEnabled": true,
  "selfServiceAllowed": true,
  "activities": [
    { "activityId": "ACT-001", "name": "Collected from room", "sequenceNo": 1, "allowOptOut": true, "selfServiceAllowed": true, "notes": "Riders may bring bags to the lobby" },
    { "activityId": "ACT-002", "name": "Tagged at lobby", "sequenceNo": 2 },
    { "activityId": "ACT-003", "name": "Loaded to truck", "sequenceNo": 3, "mandatory": true }
  ]
}
```

Response `201 Created`: the stored event definition. It has the same shape as [Get Event](#get-event), with `"location": "Origin hotel"` and `createdAt` = `updatedAt` = `2026-01-25T09:00:00Z`.

##### Update Event

```http
PUT /v1/tours/TOT-2026/events/EVT-BAGLOAD
```
```json
{
  "location": "Hotel lobby"
}
```

Response `200 OK`: the full updated event, as shown in [Get Event](#get-event). Sending `activities` replaces the whole activity list and goes through the same validation as create.

##### List Occurrences

```http
GET /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences?date=2026-02-12&status=ACTIVE
```

Response `200 OK` (sorted by `dateSeq`):
```json
{
  "items": [ { ... } ]
}
```
Each item is an occurrence as shown in [Get Occurrence](#get-occurrence).

##### Get Occurrence

```http
GET /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-12%231
```

Response `200 OK`:
```json
{
  "eventId": "EVT-BAGLOAD",
  "dateSeq": "2026-02-12#1",
  "occurrenceId": "EVT-BAGLOAD#2026-02-12#1",
  "date": "2026-02-12",
  "seq": 1,
  "status": "ACTIVE",
  "activityOverrides": [
    {
      "activityId": "ACT-002",
      "allowedTypeCodes": ["3", "4", "5", "6"],
      "note": "Heavy bags allowed today",
      "updatedAt": "2026-02-12T05:20:00Z",
      "updatedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
    }
  ],
  "selfServiceAllowed": true,
  "linkedOccurrenceRef": "EVT-BAGUNLOAD#2026-02-12#1",
  "restrictToAssignedUsers": true,
  "startedAt": "2026-02-12T05:30:00Z",
  "createdAt": "2026-02-11T18:00:00Z",
  "updatedAt": "2026-02-12T05:30:00Z",
  "updatedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
}
```

##### Create Occurrence

```http
POST /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences
```
```json
{
  "date": "2026-02-12",
  "seq": 1,
  "selfServiceAllowed": true
}
```

Response `201 Created`. If omitted, `selfServiceAllowed` inherits from the event setting:
```json
{
  "eventId": "EVT-BAGLOAD",
  "dateSeq": "2026-02-12#1",
  "occurrenceId": "EVT-BAGLOAD#2026-02-12#1",
  "date": "2026-02-12",
  "seq": 1,
  "status": "PLANNED",
  "activityOverrides": [],
  "selfServiceAllowed": true,
  "restrictToAssignedUsers": true,
  "createdAt": "2026-02-11T18:00:00Z",
  "updatedAt": "2026-02-11T18:00:00Z",
  "updatedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
}
```

##### Update Occurrence

```http
PUT /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-12%231
```
```json
{
  "linkedOccurrenceRef": "EVT-BAGUNLOAD#2026-02-12#1"
}
```

Response `200 OK`: the [Create Occurrence](#create-occurrence) response plus `"linkedOccurrenceRef": "EVT-BAGUNLOAD#2026-02-12#1"`, with `updatedAt` set to `2026-02-11T18:05:00Z`.

Sending `"selfServiceAllowed": null` removes the occurrence override. The field is omitted from the stored occurrence and response; activity self-service permission then inherits from the activity or event definition.

##### Get Activity Overrides

```http
GET /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-12%231/activity-overrides
```

Response `200 OK`:
```json
{
  "items": [
    {
      "activityId": "ACT-002",
      "allowedTypeCodes": ["3", "4", "5", "6"],
      "note": "Heavy bags allowed today",
      "updatedAt": "2026-02-12T05:20:00Z",
      "updatedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
    }
  ]
}
```

##### Update Activity Override

Upserts the override for one activity. Setting `selfServiceAllowed` to `null` clears that level and resumes inheritance. If every override field is cleared, the override entry is removed.

```http
PUT /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-12%231/activity-overrides
```
```json
{
  "activityId": "ACT-002",
  "selfServiceAllowed": null,
  "allowedTypeCodes": ["3", "4", "5", "6"],
  "note": "Heavy bags allowed today"
}
```

Response `200 OK`: the full override list for the occurrence, the same as [Get Activity Overrides](#get-activity-overrides).

##### Start Occurrence

```http
POST /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-12%231/start
```

Response `200 OK`: the full occurrence, as shown in [Get Occurrence](#get-occurrence), with `"status": "ACTIVE"` and `startedAt` = `updatedAt` = `2026-02-12T05:30:00Z`.

##### Complete Occurrence

```http
POST /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-12%231/complete
```

Response `200 OK`: the full occurrence plus `outstandingMandatoryCount`. Outstanding items don't block completion:
```json
{
  "eventId": "EVT-BAGLOAD",
  "dateSeq": "2026-02-12#1",
  "occurrenceId": "EVT-BAGLOAD#2026-02-12#1",
  "date": "2026-02-12",
  "seq": 1,
  "status": "COMPLETED",
  "activityOverrides": [
    {
      "activityId": "ACT-002",
      "allowedTypeCodes": ["3", "4", "5", "6"],
      "note": "Heavy bags allowed today",
      "updatedAt": "2026-02-12T05:20:00Z",
      "updatedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
    }
  ],
  "selfServiceAllowed": true,
  "linkedOccurrenceRef": "EVT-BAGUNLOAD#2026-02-12#1",
  "restrictToAssignedUsers": true,
  "startedAt": "2026-02-12T05:30:00Z",
  "completedAt": "2026-02-12T09:45:00Z",
  "createdAt": "2026-02-11T18:00:00Z",
  "updatedAt": "2026-02-12T09:45:00Z",
  "updatedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "outstandingMandatoryCount": 1
}
```

##### Cancel Occurrence

```http
POST /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-13%231/cancel
```
```json
{
  "cancelReason": "Rest day, no baggage move"
}
```

Response `200 OK`:
```json
{
  "eventId": "EVT-BAGLOAD",
  "dateSeq": "2026-02-13#1",
  "occurrenceId": "EVT-BAGLOAD#2026-02-13#1",
  "date": "2026-02-13",
  "seq": 1,
  "status": "CANCELLED",
  "activityOverrides": [],
  "selfServiceAllowed": true,
  "restrictToAssignedUsers": true,
  "cancelledAt": "2026-02-12T20:00:00Z",
  "cancelledBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "cancelReason": "Rest day, no baggage move",
  "createdAt": "2026-02-11T18:10:00Z",
  "updatedAt": "2026-02-12T20:00:00Z",
  "updatedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
}
```

##### Create Activity Record

Scanned by hotel staff Ravi Shankar, who is assigned to `EVT-BAGLOAD` and `ACT-003` at `HTL-MDU-01`. Because this event enables registration, `R57` has already registered for the occurrence.

```http
POST /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-12%231/records
```
```json
{
  "activityId": "ACT-003",
  "riderId": "R57",
  "typeCode": "3",
  "method": "QR_SCAN",
  "timestamp": "2026-02-12T05:42:10Z"
}
```

Response `201 Created`. `outcome` defaults to `COMPLETED`. `bagLabel` is resolved from the `ID_CODE_TYPE` config, and `hotelId` comes from the scanner's tour-user record:
```json
{
  "occurrenceId": "EVT-BAGLOAD#2026-02-12#1",
  "recordId": "R57#ACT-003#2026-02-12T05:42:10Z",
  "eventId": "EVT-BAGLOAD",
  "activityId": "ACT-003",
  "activityName": "Loaded to truck",
  "riderId": "R57",
  "scannedBy": "5d2f8b3e-1c4a-4e6b-9f7d-2a3b4c5d6e7f",
  "timestamp": "2026-02-12T05:42:10Z",
  "method": "QR_SCAN",
  "outcome": "COMPLETED",
  "typeCode": "3",
  "bagLabel": "Baggage 1",
  "hotelId": "HTL-MDU-01",
  "syncedAt": "2026-02-12T05:42:15Z",
  "isFlagged": false,
  "createdAt": "2026-02-12T05:42:15Z"
}
```

An opt-out (only on activities with `allowOptOut=true`) sends `"outcome": "OPTED_OUT"` and can leave out `typeCode`, e.g. `R12` on `ACT-001`.

##### Rider Event Registration

The caller's rider identity comes from the Rider API login. Registration is open only while the event enables registration and the occurrence is `PLANNED`.

```http
POST /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-12%231/registration
```

Response `201 Created` (a repeated request returns `200 OK` with the same record):
```json
{
  "occurrenceId": "EVT-BAGLOAD#2026-02-12#1",
  "riderId": "R57",
  "eventId": "EVT-BAGLOAD",
  "registeredAt": "2026-02-11T18:30:00Z",
  "registeredBy": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f",
  "source": "RIDER"
}
```

##### Rider Event Unregistration

```http
DELETE /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-12%231/registration
```

Response `200 OK`:
```json
{
  "occurrenceId": "EVT-BAGLOAD#2026-02-12#1",
  "riderId": "R57",
  "registered": false
}
```

##### List Event Registrations

```http
GET /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-12%231/registrations
```

Response `200 OK`:
```json
{
  "occurrenceId": "EVT-BAGLOAD#2026-02-12#1",
  "registrationEnabled": true,
  "count": 1,
  "items": [
    {
      "riderId": "R57",
      "name": "John Doe",
      "registeredAt": "2026-02-11T18:30:00Z",
      "registeredBy": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f",
      "source": "RIDER"
    }
  ]
}
```

##### Staff Register Event Rider

```http
PUT /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-12%231/registrations/R57
```

Response `201 Created` (same record shape as [Rider Event Registration](#rider-event-registration), with `registeredBy` set to the staff `sub` and `source` set to `STAFF`).

##### Staff Unregister Event Rider

```http
DELETE /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-12%231/registrations/R57
```

Response `200 OK`: `{ "occurrenceId": "EVT-BAGLOAD#2026-02-12#1", "riderId": "R57", "registered": false }`.

##### Rider Self-Record

No QR code or `typeCode` is sent. For `COMPLETED` activities with variant choices, `variantSelected` is required. The caller identity supplies `riderId`.

```http
POST /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-12%231/self-records
```
```json
{
  "activityId": "ACT-001",
  "timestamp": "2026-02-12T05:40:00Z",
  "outcome": "COMPLETED"
}
```

Response `201 Created`:
```json
{
  "occurrenceId": "EVT-BAGLOAD#2026-02-12#1",
  "recordId": "R57#ACT-001#2026-02-12T05:40:00Z",
  "eventId": "EVT-BAGLOAD",
  "activityId": "ACT-001",
  "activityName": "Collected from room",
  "riderId": "R57",
  "scannedBy": "3f6c2a8e-5b1d-4c7a-9e2f-1a2b3c4d5e6f",
  "timestamp": "2026-02-12T05:40:00Z",
  "method": "SELF_SERVICE",
  "outcome": "COMPLETED",
  "syncedAt": "2026-02-12T05:40:00Z",
  "isFlagged": false,
  "createdAt": "2026-02-12T05:40:00Z"
}
```

##### Cancel Rider Self-Record

```http
POST /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-12%231/self-records/R57%23ACT-001%232026-02-12T05:40:00Z/cancel
```

Response `200 OK`: the full record with `cancelledAt`, `cancelledBy` set to the caller's profile ID, and optional `cancelReason`. Another rider's record returns `403 NOT_OWN_RECORD`.

##### Cancel Activity Record

```http
POST /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-12%231/records/R12%23ACT-002%232026-02-12T05:50:30Z/cancel
```
```json
{
  "cancelReason": "Scanned wrong rider"
}
```

Response `200 OK`. The record is kept and marked cancelled:
```json
{
  "occurrenceId": "EVT-BAGLOAD#2026-02-12#1",
  "recordId": "R12#ACT-002#2026-02-12T05:50:30Z",
  "eventId": "EVT-BAGLOAD",
  "activityId": "ACT-002",
  "activityName": "Tagged at lobby",
  "riderId": "R12",
  "scannedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "timestamp": "2026-02-12T05:50:30Z",
  "method": "QR_SCAN",
  "outcome": "COMPLETED",
  "typeCode": "4",
  "bagLabel": "Baggage 2",
  "syncedAt": "2026-02-12T05:50:31Z",
  "isFlagged": false,
  "createdAt": "2026-02-12T05:50:31Z",
  "cancelledAt": "2026-02-12T05:52:00Z",
  "cancelledBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "cancelReason": "Scanned wrong rider"
}
```

##### Single events

A `SINGLE` event has at most one occurrence that is not cancelled, and it has the event dates. A cancelled one can be replaced with the next `seq`. Its ID carries no date (`EVT-DAY#SINGLE#1`), so it stays the same when the dates move.

`PUT` event, when the event is `SINGLE` after the update:

- **New dates** move the planned or active occurrence's `startDate`, `date` and `endDate`, in one transaction with the event. Completed and cancelled occurrences are left as they are. Activity override `opensOn`/`closesOn` values that no longer fit are removed; windows on the event's activities must fit the new dates (`400 VALIDATION_ERROR`).
- **`409 START_DATE_LOCKED`:** the start date cannot change once any occurrence, cancelled ones included, has a registration (rider events with registration on) or an activity record that is not cancelled, [pending payments](#pending-payment-entries) included. The end date can still change.
- **`409 EVENT_TYPE_LOCKED`** (`REPEATING` to `SINGLE`): there is more than one non-cancelled occurrence; or the remaining one has a dated ID and is planned or active (cancel it first), or is completed with other dates.
- **`409 EVENT_UPDATE_CONFLICT`:** the occurrence changed during the update; reload and retry.

The `409` messages are written for the user.

##### Pending payment entries

Creating an activity payment order, online or offline, also writes an activity record with `outcome` `PAYMENT_PENDING` and the `paymentOrderId`. The successful payment turns the same record into `COMPLETED`. A failed or abandoned payment leaves it pending; a retry reuses it.

A pending entry does not count: it satisfies no prerequisite, is not a duplicate, is not in `records`, `cancelled`, `items` or any count, and cannot be cancelled. The event dashboard, dashboard progress and rider progress return them in `paymentPending` (record objects; on rider progress shaped like `items`), only to callers with `PAYMENT_VIEW`. Other callers get no `paymentPending` field. `outcome` `PAYMENT_PENDING` is never accepted from a client.

##### Get Event Dashboard

```http
GET /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-12%231/dashboard
If-None-Match: "c0ffee0000000000000000000000beef"
```

Response `200 OK` (with `ETag` header). `event` is the object from [Get Event](#get-event) and `occurrence` the object from [Get Occurrence](#get-occurrence). `riders` carries profile data as in [Get Ride Dashboard](#get-ride-dashboard). When the event has `registrationEnabled: true`, only riders registered for the occurrence are listed; otherwise all tour riders are listed. Per-rider activity `status` is `PENDING` (no active record) or the record `outcome` (`COMPLETED`, `OPTED_OUT`, `FLAGGED`). `records` holds the active activity records and `cancelled` the cancelled records, as in [Cancel Activity Record](#cancel-activity-record). `summary` counts are per record, except `outstandingMandatoryCount` and `pending`, which count rider × activity pairs without an active record; `summary.activities` covers the enabled activities of the occurrence:
```json
{
  "event": { ... },
  "occurrence": { ... },
  "riders": [
    {
      "riderId": "R12",
      "profileId": "8a1d4f2b-6c3e-4f5a-9b7c-0d1e2f3a4b5c",
      "status": "REGISTERED",
      "name": "Priya Raman",
      "email": "priya.raman@example.com",
      "phone": "+919840012345",
      "emergencyContact": { "name": "Karthik Raman", "phone": "+919840054321", "relation": "Brother" },
      "photoS3Key": null,
      "registered": true,
      "activities": [
        { "activityId": "ACT-001", "status": "OPTED_OUT" },
        { "activityId": "ACT-002", "status": "PENDING" },
        { "activityId": "ACT-003", "status": "PENDING" }
      ]
    }
  ],
  "records": [
              {
                "eventId": "EVT-DAY0",
                "typeCode": "1",
                "isFlagged": false,
                "occurrenceId": "EVT-DAY0#2026-10-12#1",
                "timestamp": "2026-10-12T06:02:12Z",
                "createdAt": "2026-10-12T06:02:12Z",
                "activityId": "ACT-001",
                "scannedBy": "simulation-script",
                "method": "QR_SCAN",
                "activityName": "ID Card collection",
                "riderId": "R10",
                "syncedAt": "2026-10-12T06:02:12Z",
                "outcome": "COMPLETED",
                "recordId": "R10#ACT-001#2026-10-12T06:02:12Z"
            },{ ... } ],
  "cancelled": [ { ... } ],
  "summary": {
    "totalRiders": 2,
    "registrationEnabled": true,
    "registeredCount": 2,
    "completedCount": 3,
    "outstandingMandatoryCount": 1,
    "optedOutCount": 1,
    "flaggedCount": 0,
    "activities": [
      { "activityId": "ACT-001", "completed": 1, "optedOut": 1, "flagged": 0, "pending": 0 },
      { "activityId": "ACT-002", "completed": 1, "optedOut": 0, "flagged": 0, "pending": 1 },
      { "activityId": "ACT-003", "completed": 1, "optedOut": 0, "flagged": 0, "pending": 1 }
    ]
  }
}
```

##### Get Event Dashboard Progress

```http
GET /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-12%231/dashboard/progress
```

Response `200 OK` (with `ETag` header). `records`, `cancelled` and `summary` are identical to [Get Event Dashboard](#get-event-dashboard). `dataVersion` is the latest timestamp across the event, occurrence, riders in scope, registrations and records:
```json
{
  "eventId": "EVT-BAGLOAD",
  "occurrenceId": "EVT-BAGLOAD#2026-02-12#1",
  "records": [ { ... } ],
  "cancelled": [ { ... } ],
  "summary": { "totalRiders": 2, "registrationEnabled": true, "registeredCount": 2, "completedCount": 3, "outstandingMandatoryCount": 1, "optedOutCount": 1, "flaggedCount": 0, "activities": [ ... ] },
  "dataVersion": "2026-02-12T06:00:00Z"
}
```

##### Get Event Reconciliation

```http
GET /v1/tours/TOT-2026/events/EVT-BAGLOAD/occurrences/EVT-BAGLOAD%232026-02-12%231/reconciliation
```

Response `200 OK`. Counts are distinct `(riderId, typeCode)` bags scanned at the **last enabled activity** (highest `sequenceNo`, after occurrence overrides) of this occurrence and of its `linkedOccurrenceRef`. Cancelled records, `OPTED_OUT` records, and records without a `typeCode` are ignored. Here only `R57`'s bag reached "Loaded to truck" (`ACT-003`) and it was unloaded, so nothing is missing (`R12` opted out of `ACT-001` and never reached `ACT-003`). Returns `400 NO_LINKED_OCCURRENCE` when there is no link:
```json
{
  "loadedCount": 1,
  "unloadedCount": 1,
  "missingRiderIds": []
}
```

##### Get Event Bootstrap

```http
GET /v1/tours/TOT-2026/events/bootstrap
```

Response `200 OK` (with `ETag` header), fetched on `2026-02-12`. Rider responses include `registered` per occurrence and calculated `selfServiceAllowed` per activity; event definitions include `registrationEnabled`. Management responses omit rider-specific registration flags. `hotelStaysToday` holds today's allocations, as in [List Hotel Stays by Date](#list-hotel-stays-by-date):
```json
{
  "events": [
    { "eventId": "EVT-BAGLOAD", "registrationEnabled": true, "selfServiceAllowed": true, "activities": [ { "activityId": "ACT-001", "selfServiceAllowed": true } ] }
  ],
  "activeOccurrences": [
    { "occurrenceId": "EVT-BAGLOAD#2026-02-12#1", "registered": true, "activitySelfService": [ { "activityId": "ACT-001", "selfServiceAllowed": true } ] }
  ],
  "riderBaggageStatus": [
    { "riderId": "R12", "baggageStatus": "ACTIVE", "baggageReleasedAt": null },
    { "riderId": "R57", "baggageStatus": "ACTIVE", "baggageReleasedAt": null }
  ],
  "hotelStaysToday": [ { ... }, { ... } ]
}
```

##### Get Rider Event Progress

```http
GET /v1/tours/TOT-2026/riders/R57/events/progress?eventId=EVT-BAGLOAD
```

Response `200 OK` (cancelled records excluded; `status` is the record `outcome`; the Rider API response is limited to the caller's rider ID):
```json
{
  "items": [
    { "eventId": "EVT-BAGLOAD", "occurrenceId": "EVT-BAGLOAD#2026-02-12#1", "activityId": "ACT-001", "status": "COMPLETED", "method": "SELF_SERVICE" },
    { "eventId": "EVT-BAGLOAD", "occurrenceId": "EVT-BAGLOAD#2026-02-12#1", "activityId": "ACT-002", "status": "COMPLETED", "method": "QR_SCAN" },
    { "eventId": "EVT-BAGLOAD", "occurrenceId": "EVT-BAGLOAD#2026-02-12#1", "activityId": "ACT-003", "status": "COMPLETED", "method": "QR_SCAN" }
  ],
  "registrations": [ { "eventId": "EVT-BAGLOAD", "occurrenceId": "EVT-BAGLOAD#2026-02-12#1", "registrationEnabled": true, "registered": true } ]
}
```

#### Tour Registration Examples

##### List Tours Open for Registration

```http
GET /v1/tours/registration-open
```

Response `200 OK`:
```json
{
  "tours": [
    { "tourId": "TOT-2027", "name": "Tour of Tamil Nadu 2027", "startDate": "2027-02-10", "endDate": "2027-02-17", "status": "OPEN", "registrationEventId": "EVT-REGISTRATION", "paymentsEnabled": false }
  ],
  "count": 1
}
```

##### Rider Pre-registration

```http
POST /v1/tours/TOT-2027/events/EVT-REGISTRATION/occurrences/EVT-REGISTRATION#2026-12-01#1/self-records
```
```json
{ "activityId": "ACT-001" }
```

Response `201 Created` (abridged):
```json
{
  "recordId": "…",
  "activityId": "ACT-001",
  "riderId": "P12",
  "participantId": "P12",
  "participantType": "APPLICANT",
  "method": "SELF_SERVICE",
  "statusAfter": "PRE_REGISTERED",
  "participant": { "preRegistrationId": "P12", "profileId": "3f6c2a8e-…", "status": "PRE_REGISTERED", "statusLabel": "Pre-registered", "appliedAt": "2026-12-03T09:15:00Z" }
}
```

##### Staff Decision

```http
POST /v1/tours/TOT-2027/events/EVT-REGISTRATION/occurrences/EVT-REGISTRATION#2026-12-01#1/records
```
```json
{ "activityId": "ACT-002", "participantId": "P12", "method": "MANUAL", "timestamp": "2026-12-05T10:00:00Z", "decision": "CONFIRM", "note": "Experienced rider" }
```

Response `201 Created` with `statusBefore: "PRE_REGISTERED"`, `statusAfter: "CONFIRMED"` and the updated `participant`.

##### Rider ID Allocation

```json
{ "activityId": "ACT-006", "participantId": "P12", "method": "MANUAL", "timestamp": "2027-01-20T10:00:00Z" }
```

Response `201 Created` with `allocatedRiderId: "R41"`, `statusAfter: "REGISTERED"`. Send `manualRiderId` to choose the ID.

##### Roommate Selection

```json
{ "activityId": "ACT-005", "inputs": { "roommate": "P27" } }
```

`P27` must be another applicant whose status is in the field's `refAllowedStatuses`, otherwise `422 PARTICIPANT_REF_NOT_ELIGIBLE`.

##### List Tour Applicants

```http
GET /v1/tours/TOT-2027/applicants?status=TOUR_FEE_PAID&limit=50
```

Response `200 OK` (abridged):
```json
{
  "tourId": "TOT-2027",
  "items": [
    {
      "preRegistrationId": "P12", "profileId": "3f6c2a8e-…", "status": "TOUR_FEE_PAID", "statusLabel": "Tour fee paid",
      "name": "Rider Name", "email": "rider@example.com", "personalCode": null, "missingPersonalCode": true,
      "activityInputs": { "ACT-005": { "inputs": { "roommate": "P27" }, "recordId": "…", "recordedAt": "2027-01-05T08:00:00Z" } },
      "participantRefs": [ { "eventId": "EVT-REGISTRATION", "activityId": "ACT-005", "fieldKey": "roommate", "value": "P27", "mutual": true } ]
    }
  ],
  "count": 1,
  "total": 1,
  "statusCounts": { "PRE_REGISTERED": 4, "CONFIRMED": 9, "TOUR_FEE_PAID": 1 },
  "nextToken": null
}
```

##### Get Tour Applicant

```http
GET /v1/tours/TOT-2027/applicants/P12
```

Returns one applicant in the list item shape plus `statusHistory`.

##### Get My Application

```http
GET /v1/tours/TOT-2027/applicants/me
```

Returns the caller's applicant row (Rider API) or `404 APPLICATION_NOT_FOUND`.

##### Search Rider Profiles

```http
GET /v1/admin/riders/profiles?missingPersonalCode=true&tourId=TOT-2027
```

Response `200 OK`:
```json
{ "items": [ { "profileId": "3f6c2a8e-…", "name": "Rider Name", "email": "rider@example.com", "personalCode": null, "updatedAt": "2026-11-02T08:00:00Z", "missingPersonalCode": true } ], "count": 1, "nextToken": null }
```

##### Update Personal Code

```http
PUT /v1/admin/riders/profile/3f6c2a8e-…/personal-code
```
```json
{ "personalCode": "ab12" }
```

Response `200 OK` with the profile summary (`personalCode: "AB12"`).

#### Hotels Examples

##### List Hotels

```http
GET /v1/tours/TOT-2026/hotels
```

Response `200 OK`:
```json
{
  "items": [
    {
      "hotelId": "HTL-MDU-01",
      "name": "Madurai Residency",
      "city": "Madurai",
      "address": "15 West Marret Street, Madurai 625001",
      "contact": "+91 452 234 5678",
      "notes": "Baggage room near service entrance",
      "createdAt": "2026-01-28T10:00:00Z",
      "updatedAt": "2026-02-05T09:00:00Z"
    }
  ]
}
```

##### Create Hotel

```http
POST /v1/tours/TOT-2026/hotels
```
```json
{
  "hotelId": "HTL-MDU-01",
  "name": "Madurai Residency",
  "city": "Madurai",
  "address": "15 West Marret Street, Madurai 625001",
  "contact": "+91 452 234 5678",
  "notes": "Baggage room on ground floor"
}
```

Response `201 Created`:
```json
{
  "hotelId": "HTL-MDU-01",
  "name": "Madurai Residency",
  "city": "Madurai",
  "address": "15 West Marret Street, Madurai 625001",
  "contact": "+91 452 234 5678",
  "notes": "Baggage room on ground floor",
  "createdAt": "2026-01-28T10:00:00Z",
  "updatedAt": "2026-01-28T10:00:00Z"
}
```

##### Update Hotel

```http
PUT /v1/tours/TOT-2026/hotels/HTL-MDU-01
```
```json
{
  "notes": "Baggage room near service entrance"
}
```

Response `200 OK`: the full updated hotel, the same as the item in [List Hotels](#list-hotels).

##### List Hotel Stays by Date

```http
GET /v1/tours/TOT-2026/hotelstays?date=2026-02-12
```

Response `200 OK`:
```json
{
  "items": [
    {
      "stayDate": "2026-02-12",
      "riderId": "R12",
      "hotelId": "HTL-MDU-01",
      "roomNo": "204",
      "roomCapacity": 2,
      "sharingWith": ["R57"],
      "source": "MANUAL",
      "checkInDate": "2026-02-11",
      "checkOutDate": "2026-02-13",
      "createdAt": "2026-02-01T10:05:00Z",
      "updatedAt": "2026-02-01T10:05:00Z",
      "updatedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
    },
    {
      "stayDate": "2026-02-12",
      "riderId": "R57",
      "hotelId": "HTL-MDU-01",
      "roomNo": "204",
      "roomCapacity": 2,
      "sharingWith": ["R12"],
      "source": "MANUAL",
      "checkInDate": "2026-02-11",
      "checkOutDate": "2026-02-13",
      "createdAt": "2026-02-01T10:00:00Z",
      "updatedAt": "2026-02-01T10:00:00Z",
      "updatedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
    }
  ]
}
```

##### List Hotel Stays for Rider

```http
GET /v1/tours/TOT-2026/riders/R57/hotelstays
```

Response `200 OK`: `{"items": [...]}` with every night allocated to `R57`. Items have the same shape as in [List Hotel Stays by Date](#list-hotel-stays-by-date).

##### List Hotel Stays for Hotel

```http
GET /v1/tours/TOT-2026/hotels/HTL-MDU-01/hotelstays?date=2026-02-12
```

Response `200 OK`: `{"items": [...]}` for the hotel, sorted by `roomNo` then `riderId` (here, the same two items as [List Hotel Stays by Date](#list-hotel-stays-by-date)). Leave out `date` to get every night.

##### Upsert Hotel Stay

The paired rider's record must reciprocate `sharingWith` (same hotel, room, and capacity). Otherwise the call fails with `409 NON_RECIPROCAL_SHARING`.

```http
PUT /v1/tours/TOT-2026/hotelstays/2026-02-12/R57
```
```json
{
  "hotelId": "HTL-MDU-01",
  "roomNo": "204",
  "roomCapacity": 2,
  "sharingWith": ["R12"],
  "checkInDate": "2026-02-11",
  "checkOutDate": "2026-02-13"
}
```

Response `200 OK`: the stored allocation, the same as the `R57` item in [List Hotel Stays by Date](#list-hotel-stays-by-date). `source` is always `MANUAL`, and `createdAt` is kept on re-upsert.

##### Presign Hotel Allocation Upload

```http
POST /v1/tours/TOT-2026/hotelstays/uploads/presign
```

Response `200 OK`. Upload the CSV with `PUT` and `Content-Type: text/csv`. Uploading starts processing automatically. Each attempt needs a new presign; if the same URL is used again, the second upload is ignored:
```json
{
  "uploadId": "UPL-418273645501",
  "uploadUrl": "https://<artifacts-bucket>.s3.amazonaws.com/tours/TOT-2026/uploads/hotel-allocation/UPL-418273645501.csv?X-Amz-Algorithm=AWS4-HMAC-SHA256&...",
  "s3Key": "tours/TOT-2026/uploads/hotel-allocation/UPL-418273645501.csv",
  "expiresIn": 900
}
```

CSV format. Directive lines go before the header row. Use either `stayDates` or `startDate` with `nights`. `hotelId` is an optional default hotel. `sharingWith` separates rider IDs with `;`. `roomCapacity` is `2` (default) or `3`:
```csv
# stayDates=2026-02-11,2026-02-12
# hotelId=HTL-MDU-01
riderId,hotelId,roomNo,roomCapacity,sharingWith
R1,HTL-MDU-01,204,2,R2
R2,,204,2,R1
R57,HTL-MDU-02,311,2,
```

Each row is expanded into one `RoomAllocation` per stay date. Riders already allocated on those dates but not in the file are kept. For riders in the file, their existing allocation for each date is replaced.

##### Get Hotel Allocation Upload Status

```http
GET /v1/tours/TOT-2026/hotelstays/uploads/UPL-418273645501
```

Response `200 OK`. Poll every few seconds until `status` is `REJECTED` or `APPLIED`. The status moves `PENDING` → `VALIDATING` → `REJECTED` | `APPLIED`. Per D21 the whole file is applied or nothing is: `APPLIED` means every row was written, and `REJECTED` means no allocation was changed:
```json
{
  "uploadId": "UPL-418273645501",
  "status": "REJECTED",
  "rowCount": 3,
  "errorCount": 1,
  "errors": [
    { "row": 5, "code": "UNKNOWN_HOTEL_ID", "message": "Hotel HTL-MDU-09 does not exist in this tour." }
  ],
  "appliedCount": 0,
  "processedAt": "2026-02-10T08:15:02Z"
}
```

`row` is the line number in the source file. `row: 0` means the error is about the whole file. `errorCount` is the total number of errors, but `errors` returns at most `maxStoredErrors` of them. Error codes:

| Scope | Codes |
|-------|-------|
| File | `FILE_TOO_LARGE`, `INVALID_ENCODING`, `INVALID_HEADER`, `EMPTY_FILE`, `TOO_MANY_ROWS`, `MISSING_STAY_DATES`, `INVALID_STAY_DATES`, `TOO_MANY_STAY_DATES` |
| Row | `MALFORMED_ROW`, `MISSING_RIDER_ID`, `INVALID_RIDER_ID`, `UNKNOWN_RIDER_ID`, `RIDER_NOT_ELIGIBLE` (`WITHDRAWN`/`EXITED`), `MISSING_HOTEL_ID`, `INVALID_HOTEL_ID`, `UNKNOWN_HOTEL_ID`, `MISSING_ROOM_NO`, `INVALID_ROOM_NO`, `INVALID_ROOM_CAPACITY`, `INVALID_SHARING_WITH` |
| Cross-row / existing data | `DUPLICATE_RIDER_FOR_DATE`, `NON_RECIPROCAL_SHARING`, `ROOM_CLASH`, `ROOM_CAPACITY_EXCEEDED` |
| Processing | `CONCURRENT_MODIFICATION`, `PROCESSING_TIMEOUT`, `PROCESSING_ERROR` |

Limits (`maxFileSizeBytes`, `maxDataRows`, `maxStayDates`, `maxStoredErrors`) are set in AppConfig under `HOTEL_UPLOAD` / `PROCESSING`.

#### Users Examples

##### Get Current User

```http
GET /v1/users/me
```

Response `200 OK`. Values are taken from the JWT claims, and `emailVerified` is normalized to a boolean:
```json
{
  "userId": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "email": "admin@example.com",
  "username": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "emailVerified": true,
  "groups": ["ADMINISTRATOR"]
}
```

##### List Cognito Users

```http
GET /v1/users/cognito
```

Response `200 OK`:
```json
{
  "users": [
    { "sub": "7c9e6679-7425-40de-944b-e07fc1f90ae7", "name": "Asha Kumar" },
    { "sub": "5d2f8b3e-1c4a-4e6b-9f7d-2a3b4c5d6e7f", "name": "Ravi Shankar" },
    { "sub": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d", "name": "Meena Iyer" }
  ],
  "count": 3
}
```

##### List Tour Users

```http
GET /v1/tours/TOT-2026/users?role=HOTEL_STAFF
```

Response `200 OK`:
```json
{
  "users": [
    {
      "userId": "5d2f8b3e-1c4a-4e6b-9f7d-2a3b4c5d6e7f",
      "username": "5d2f8b3e-1c4a-4e6b-9f7d-2a3b4c5d6e7f",
      "email": "ravi.hotel@example.com",
      "name": "Ravi Shankar",
      "role": "HOTEL_STAFF",
      "status": "ACTIVE",
      "hotelId": "HTL-MDU-01",
      "eventAssignments": [
        { "eventId": "EVT-BAGLOAD", "dates": "ALL" }
      ],
      "assignedActivityIds": ["ACT-003"],
      "createdAt": "2026-02-01T09:00:00Z",
      "createdBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
      "updatedAt": "2026-02-02T09:00:00Z",
      "updatedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
    }
  ],
  "count": 1,
  "tourId": "TOT-2026"
}
```

##### Get Current Tour User

Called by Ravi Shankar:

```http
GET /v1/tours/TOT-2026/users/me
```

Response `200 OK`: the caller's `User-TOT-2026` record, the same as the item in [List Tour Users](#list-tour-users). Returns `404 USER_NOT_FOUND` when the caller has no record in the tour.

##### Create Tour User

```http
POST /v1/tours/TOT-2026/users
```
```json
{
  "userId": "5d2f8b3e-1c4a-4e6b-9f7d-2a3b4c5d6e7f",
  "role": "HOTEL_STAFF",
  "hotelId": "HTL-MDU-01",
  "eventAssignments": [
    { "eventId": "EVT-BAGLOAD", "dates": ["2026-02-12", "2026-02-13"] }
  ],
  "assignedActivityIds": ["ACT-003"]
}
```

Response `201 Created`. `username`, `email`, and `name` are copied from Cognito. Optional fields that weren't supplied are stored as `null`:
```json
{
  "userId": "5d2f8b3e-1c4a-4e6b-9f7d-2a3b4c5d6e7f",
  "username": "5d2f8b3e-1c4a-4e6b-9f7d-2a3b4c5d6e7f",
  "email": "ravi.hotel@example.com",
  "name": "Ravi Shankar",
  "role": "HOTEL_STAFF",
  "status": "ACTIVE",
  "assignedStage": null,
  "hotelId": "HTL-MDU-01",
  "eventAssignments": [
    { "eventId": "EVT-BAGLOAD", "dates": ["2026-02-12", "2026-02-13"] }
  ],
  "assignedActivityIds": ["ACT-003"],
  "createdAt": "2026-02-01T09:00:00Z",
  "createdBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "updatedAt": "2026-02-01T09:00:00Z",
  "updatedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
}
```

##### Update Tour User

Only the supplied fields change. Sending a field as `null` removes it.

```http
PUT /v1/tours/TOT-2026/users/5d2f8b3e-1c4a-4e6b-9f7d-2a3b4c5d6e7f
```
```json
{
  "assignedStage": null,
  "eventAssignments": [
    { "eventId": "EVT-BAGLOAD", "dates": "ALL" }
  ]
}
```

Response `200 OK`: the full updated record, the same as the item in [List Tour Users](#list-tour-users).

#### Admin User Management Examples

##### List Role Groups

```http
GET /v1/admin/usermgmt/roles
```

Response `200 OK`:
```json
{
  "groups": ["ADMINISTRATOR", "GUEST", "HOTEL_STAFF", "PS_1_USER", "PS_2_USER", "SUPER_USER"]
}
```

##### List Managed Users

```http
GET /v1/admin/usermgmt/users?enabled=true&limit=2
```

Response `200 OK`. Pass `nextToken` back to get the next page (`null` on the last page):
```json
{
  "users": [
    {
      "cognitoUserId": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
      "username": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
      "email": "admin@example.com",
      "phoneNumber": "+919800000001",
      "name": "Asha Kumar",
      "enabled": true,
      "status": "CONFIRMED",
      "roles": ["ADMINISTRATOR"]
    },
    {
      "cognitoUserId": "5d2f8b3e-1c4a-4e6b-9f7d-2a3b4c5d6e7f",
      "username": "5d2f8b3e-1c4a-4e6b-9f7d-2a3b4c5d6e7f",
      "email": "ravi.hotel@example.com",
      "phoneNumber": null,
      "name": "Ravi Shankar",
      "enabled": true,
      "status": "CONFIRMED",
      "roles": ["HOTEL_STAFF"]
    }
  ],
  "nextToken": "CAISqAIIARKBAggDEvwB..."
}
```

##### Create Managed User

```http
POST /v1/admin/usermgmt/users
```
```json
{
  "email": "meena.ps1@example.com",
  "phoneNumber": "+919876543210",
  "name": "Meena Iyer",
  "roles": ["PS_1_USER"]
}
```

Response `201 Created`:
```json
{
  "cognitoUserId": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
  "username": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d"
}
```

##### Enable Managed User

```http
POST /v1/admin/usermgmt/users/9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d/enable
```

Response `200 OK`:
```json
{
  "cognitoUserId": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
  "enabled": true
}
```

##### Disable Managed User

```http
POST /v1/admin/usermgmt/users/9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d/disable
```

Response `200 OK`:
```json
{
  "cognitoUserId": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
  "enabled": false
}
```

##### Delete Managed User

```http
DELETE /v1/admin/usermgmt/users/9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d
```

Response `200 OK`:
```json
{
  "cognitoUserId": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
  "deleted": true
}
```

##### Update Managed User

`roles` replaces the full role set. An empty `phoneNumber` or `name` clears that attribute.

```http
PUT /v1/admin/usermgmt/users/9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d
```
```json
{
  "name": "Meena Iyer",
  "roles": ["PS_1_USER", "PS_2_USER"]
}
```

Response `200 OK`:
```json
{
  "cognitoUserId": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d"
}
```

#### Notifications Examples

##### Register Device

```http
POST /v1/notifications/devices
Content-Type: application/json

{
  "token": "ExponentPushToken[xxxxxxxxxxxxxxxxxxxxxx]",
  "platform": "android"
}
```

Response `201 Created`:
```json
{
  "registered": true
}
```

##### Delete Device

```http
DELETE /v1/notifications/devices/ExponentPushToken%5Bxxxxxxxxxxxxxxxxxxxxxx%5D
```

Response `204 No Content`.

##### List Notifications

```http
GET /v1/notifications?since=2026-02-11T00:00:00Z&limit=20
```

Response `200 OK`:
```json
{
  "items": [
    {
      "notificationId": "b3e1c2d4-5f6a-4b7c-8d9e-0f1a2b3c4d5e",
      "ruleId": "RIDE_STARTED",
      "title": "Ride has started",
      "body": "Please proceed to stage 1",
      "priority": "URGENT",
      "target": {"screen": "RideStatus", "paramKeys": ["tourId", "rideId"], "params": {"tourId": "TOT-2026", "rideId": "RIDE001"}},
      "tourId": "TOT-2026",
      "createdAt": "2026-02-11T05:10:00Z",
      "isRead": false
    }
  ],
  "unreadCount": 3
}
```

##### Get Unread Count

```http
GET /v1/notifications/unread-count
```

Response `200 OK`:
```json
{
  "unreadCount": 3
}
```

##### Mark Notifications Read

```http
PUT /v1/notifications/read
Content-Type: application/json

{
  "readAt": "2026-02-11T06:00:00Z"
}
```

Response `200 OK`:
```json
{
  "readAt": "2026-02-11T06:00:00Z"
}
```

##### Create Notification (Manual announce)

```http
POST /v1/notifications
Content-Type: application/json

{
  "ruleId": "ANNOUNCEMENT",
  "tourId": "TOT-2026",
  "context": {
    "title": "Dinner update",
    "message": "Dinner timing changed to 8:00 PM"
  },
  "audiences": ["TOUR#TOT-2026#ALL"]
}
```

Response `200 OK`:
```json
{
  "notificationId": "4a89d8f1-42d8-4db1-b5e1-e1c28630a011"
}
```

##### Send Check-in Reminder

```http
POST /v1/notifications/reminders
Content-Type: application/json

{
  "reminderType": "RIDE_CHECKIN_NOT_STARTED",
  "tourId": "TOT-2026",
  "rideId": "RIDE-001"
}
```

Response `200 OK`:
```json
{
  "notificationId": "4a89d8f1-42d8-4db1-b5e1-e1c28630a011",
  "targetCount": 12,
  "riderIds": ["R2", "R4"]
}
```

##### List Notification Rules

```http
GET /v1/admin/notification-rules
```

##### Get Notification Rule

```http
GET /v1/admin/notification-rules/ANNOUNCEMENT
```

##### Create Notification Rule

```http
POST /v1/admin/notification-rules
Content-Type: application/json

{
  "ruleId": "PIT_STOP_OPENED",
  "enabled": true,
  "category": "SYSTEM",
  "audiences": ["TOUR#{tourId}#ALL"],
  "titleTemplate": "Pit stop {stageLabel} is open",
  "messageTemplate": "Proceed to {location}",
  "push": true,
  "priority": "NORMAL",
  "androidChannel": "general",
  "target": {"screen": "RideStatus", "paramKeys": ["tourId", "rideId", "stageNumber"]},
  "ttlHours": 48,
  "allowOverride": false
}
```

##### Update Notification Rule

```http
PUT /v1/admin/notification-rules/PIT_STOP_OPENED
Content-Type: application/json

{
  "enabled": true,
  "category": "SYSTEM",
  "audiences": ["TOUR#{tourId}#ALL"],
  "titleTemplate": "Pit stop {stageLabel} is now open",
  "messageTemplate": "Proceed to {location}",
  "push": true,
  "priority": "NORMAL",
  "androidChannel": "general",
  "target": {"screen": "RideStatus", "paramKeys": ["tourId", "rideId", "stageNumber"]},
  "ttlHours": 48,
  "allowOverride": false
}
```

##### Delete Notification Rule

```http
DELETE /v1/admin/notification-rules/PIT_STOP_OPENED
```

#### Payments Examples

Paths are relative to the [payments base URLs](#base-urls). `{ ... }` stands for an object shown under [Shared shapes](#shared-shapes).

##### Get Payment Config

```http
GET /v1/payments/config
```

Response `200 OK`:
```json
{ "enabled": true, "mode": "MOCK", "merchantDisplayName": "Cycling Tour (Mock)" }
```

##### Create Activity Payment Order

```http
POST /v1/tours/TOT-2027/payments/orders
Idempotency-Key: 6b1f0c2e-8a4d-4f7b-9c3a-2d5e7f901a23
```
```json
{ "eventId": "EVT-REGISTRATION", "occurrenceId": "EVT-REGISTRATION#2026-12-01#1", "activityId": "ACT-003" }
```

Response `201 Created` (`200 OK` when a pending attempt already exists):
```json
{ "order": { "orderId": "ord_01JF3K8QZ4", "status": "IN_PROGRESS", "...": "..." },
  "session": { "attemptId": "att_01JF3K8R7M", "provider": "mock", "mode": "MOCK", "expiresAt": "2026-12-05T10:15:41Z", "payload": { ... } } }
```

##### Create Payment Attempt

```http
POST /v1/tours/TOT-2027/payments/orders/ord_01JF3K8QZ4/attempts
Idempotency-Key: 0d9a7e31-5c2b-4a68-b1f4-83e6c0a2d9b5
```

Response `201 Created`: `{ "order": { ... }, "session": { ... } }`.

##### Get Payment Order

```http
GET /v1/tours/TOT-2027/payments/orders/ord_01JF3K8QZ4
```

Response `200 OK` (rider): `{ "order": { ... } }`. On the management API the order also has:
```json
{
  "order": {
    "orderId": "ord_01JF3K8QZ4", "participantName": "John Doe", "attempts": [ { ... } ], "reversals": [],
    "refunds": [ { "refundId": "rfd_01JF5B2C9D", "amountPaise": 500000, "status": "SUCCESS", "mode": "GATEWAY",
                   "reason": "Room downgrade", "requestedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7" } ],
    "timeline": [ { "at": "2026-12-05T10:02:11Z", "type": "ATTEMPT_SUCCEEDED", "actor": "GATEWAY",
                    "from": "IN_PROGRESS", "to": "PAID", "details": { "attemptId": "att_01JF3K8R7M" } } ]
  }
}
```

##### List My Tour Payments

```http
GET /v1/tours/TOT-2027/payments/me
```

Response `200 OK`: `{ "orders": [ { ... } ] }`.

##### List My Payments

```http
GET /v1/payments/me?limit=20
```

Response `200 OK`:
```json
{ "orders": [ { "orderId": "ord_01JF3K8QZ4", "tourName": "Tour of Tamil Nadu 2027", "...": "..." } ], "nextToken": null }
```

##### Simulate Mock Payment

```http
POST /v1/payments/mock/simulate
```
```json
{ "tourId": "TOT-2027", "orderId": "ord_01JF3K8QZ4", "attemptId": "att_01JF3K8R7M", "outcome": "SUCCESS" }
```

Response `202 Accepted`: `{ "attemptId": "att_01JF3K8R7M", "outcome": "SUCCESS" }`.

##### Get Payment Settings

```http
GET /v1/payments/settings
```

Response `200 OK`:
```json
{
  "enabled": true, "mode": "MOCK", "allowedModes": ["MOCK", "SANDBOX"],
  "maxAmountPaise": 50000000, "sessionTtlMinutes": 15, "pollIntervalMinutes": 5,
  "pollBackoffMinutes": [1, 2, 5, 10, 30, 60, 120, 240, 480, 720], "pollLimitHours": 48,
  "settlementFetchHourIst": 10, "settlementMissingAfterDays": 3,
  "riderRateLimit": { "count": 10, "windowMinutes": 5 },
  "mock": { "feeBps": 200, "taxBps": 1800, "refundDelaySeconds": 60 },
  "updatedAt": "2026-12-01T06:00:00Z", "updatedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
}
```

##### Update Payment Settings

```http
PUT /v1/payments/settings
```
```json
{ "enabled": true, "mode": "SANDBOX" }
```

Response `200 OK`: the settings, as in [Get Payment Settings](#get-payment-settings).

##### Get Payment Merchant

```http
GET /v1/payments/merchant
```

Response `200 OK`:
```json
{
  "merchantId": "MRC-001", "displayName": "Cycling Tour", "payeeVpa": "cyclingtour@okaxis",
  "settlementAccountMasked": "XXXXXX4321", "provider": "example", "contactName": "Asha Kumar",
  "contactEmail": "payments@example.com", "contactPhone": "+919800000000",
  "updatedAt": "2026-12-01T06:05:00Z", "updatedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "credentials": { "provider": "example", "mode": "SANDBOX", "configured": false, "missing": ["api-key-secret"] }
}
```

##### Update Payment Merchant

```http
PUT /v1/payments/merchant
```
```json
{ "displayName": "Cycling Tour", "payeeVpa": "cyclingtour@okaxis" }
```

Response `200 OK`: the merchant, as in [Get Payment Merchant](#get-payment-merchant).

##### Set Tour Payments Enabled

```http
PUT /v1/tours/TOT-2027/payments/enabled
```
```json
{ "enabled": true }
```

Response `200 OK`: `{ "tourId": "TOT-2027", "paymentsEnabled": true }`.

##### Get Payment Summary

```http
GET /v1/tours/TOT-2027/payments/summary
```

Response `200 OK`:
```json
{
  "tourId": "TOT-2027",
  "totals": { "collectedPaise": 5150000, "pendingPaise": 2500000, "failedPaise": 150000, "refundedPaise": 500000, "netPaise": 4650000 },
  "byActivity": [ { "eventId": "EVT-REGISTRATION", "activityId": "ACT-003", "title": "Tour fee",
                    "collectedPaise": 5000000, "pendingPaise": 2500000, "failedPaise": 0, "refundedPaise": 500000, "netPaise": 4500000 } ],
  "byRequest": [ { "title": "Jersey", "collectedPaise": 150000, "pendingPaise": 0, "failedPaise": 150000, "refundedPaise": 0, "netPaise": 150000 } ],
  "openExceptions": 1
}
```

##### List Payment Orders

```http
GET /v1/tours/TOT-2027/payments/orders?status=PAID&purpose=ACTIVITY&limit=20
```

Response `200 OK`:
```json
{ "orders": [ { "orderId": "ord_01JF3K8QZ4", "participantName": "John Doe", "...": "..." } ], "nextToken": null }
```

##### Export Payment Orders

```http
GET /v1/tours/TOT-2027/payments/export?status=PAID
```

Response `200 OK` (`Content-Type: text/csv`):
```csv
orderId,purpose,participantType,participantId,participantName,title,amount,status,paid,refunded,paidAt,channel,utr
ord_01JF3K8QZ4,ACTIVITY,APPLICANT,P12,John Doe,Tour fee,25000.00,PARTLY_REFUNDED,25000.00,5000.00,2026-12-05T10:02:11Z,UPI_INTENT,412345678901
```

CSV amounts are in rupees with two decimals.

##### Record Offline Payment

```http
POST /v1/tours/TOT-2027/payments/offline-payments
Idempotency-Key: 4f2a9c7d-1e6b-4b90-a3d8-5c0f7e2b6a14
```
```json
{
  "eventId": "EVT-REGISTRATION", "occurrenceId": "EVT-REGISTRATION#2026-12-01#1", "activityId": "ACT-003",
  "participantType": "APPLICANT", "participantId": "P14",
  "method": "CASH", "reference": "RCPT-0042", "paidOn": "2026-12-05"
}
```

Response `201 Created`: `{ "order": { ... } }` with `status` `PAID` and an `OFFLINE` `latestAttempt`.

##### Create Payment Requests

```http
POST /v1/tours/TOT-2027/payments/requests
Idempotency-Key: b8c4e2a1-7d93-4c56-8f0e-1a9b3d5c7e42
```
```json
{
  "participants": [ { "participantType": "TOUR_RIDER", "participantId": "R57" } ],
  "title": "Jersey", "amountPaise": 150000, "expiresAt": "2026-12-20T18:29:59Z", "notes": "Size as registered"
}
```

Response `201 Created`: `{ "orders": [ { ... } ] }`, each with `purpose` `REQUEST` and `status` `OPEN`.

##### Cancel Payment Request

```http
POST /v1/tours/TOT-2027/payments/requests/ord_01JF4M2N8P/cancel
```
```json
{ "reason": "Raised by mistake" }
```

Response `200 OK`: `{ "order": { ... } }` with `status` `CANCELLED`.

##### Send Payment Reminder

```http
POST /v1/tours/TOT-2027/payments/reminders
```
```json
{ "eventId": "EVT-REGISTRATION", "activityId": "ACT-003" }
```

Response `200 OK`: `{ "recipients": 12, "truncated": false }`.

##### Create Refund

```http
POST /v1/tours/TOT-2027/payments/orders/ord_01JF3K8QZ4/refunds
Idempotency-Key: 2c7e5a90-3b1f-4d84-9a6c-e0f2b4d86c17
```
```json
{ "amountPaise": 500000, "reason": "Room downgrade", "mode": "GATEWAY" }
```

Response `201 Created`:
```json
{ "refund": { "refundId": "rfd_01JF5B2C9D", "attemptId": "att_01JF3K8R7M", "amountPaise": 500000, "status": "PENDING",
              "mode": "GATEWAY", "reason": "Room downgrade", "reference": null,
              "requestedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7", "createdAt": "2026-12-06T07:59:00Z" },
  "order": { ... } }
```

##### Retry Refund

```http
POST /v1/tours/TOT-2027/payments/orders/ord_01JF3K8QZ4/refunds/rfd_01JF5B2C9D/retry
```

Response `200 OK`: `{ "refund": { ... } }` with `status` `PENDING`.

##### List Payment Exceptions

```http
GET /v1/payments/exceptions?tourId=TOT-2027&status=OPEN
```

Response `200 OK`:
```json
{
  "exceptions": [
    { "exceptionId": "exc_01JF6C3D0E", "type": "DUPLICATE_PAYMENT", "status": "OPEN", "tourId": "TOT-2027",
      "orderId": "ord_01JF3K8QZ4", "details": { "attemptId": "att_01JF6C3CZZ" },
      "createdAt": "2026-12-07T09:00:00Z", "note": null, "resolvedAt": null, "resolvedBy": null }
  ],
  "nextToken": null
}
```

`details` holds the IDs the case refers to (`attemptId`, `refundId`, `reversalId`, `settlementId`, `providerRef`) and, where useful, a normalised code. An `UNKNOWN_ATTEMPT` with a `refundId` is a gateway refund the provider never finished; it stays `PENDING`.

##### Resolve Payment Exception

```http
POST /v1/payments/exceptions/exc_01JF6C3D0E/resolve
```
```json
{ "note": "Duplicate refunded through the gateway" }
```

Response `200 OK`: `{ "exception": { "exceptionId": "exc_01JF6C3D0E", "status": "RESOLVED", "note": "...", "resolvedAt": "2026-12-07T10:00:00Z", "resolvedBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7" } }`.

##### List Settlements

```http
GET /v1/payments/settlements?from=2026-12-01&to=2026-12-07
```

Response `200 OK`:
```json
{
  "settlements": [
    { "settlementId": "stl_01JF7D4E1F", "provider": "mock", "providerRef": "mock_stl_20261205", "utr": "512345678901",
      "date": "2026-12-06", "grossPaise": 2500000, "feesPaise": 50000, "taxPaise": 9000, "netPaise": 2441000,
      "bankMatchStatus": "UNMATCHED" }
  ],
  "nextToken": null
}
```

##### Get Settlement

```http
GET /v1/payments/settlements/stl_01JF7D4E1F
```

Response `200 OK`: `{ "settlement": { ... } }`, the list entry plus:
```json
{ "lines": [ { "type": "PAYMENT", "providerRef": "mock_txn_01JF3K8R7M", "tourId": "TOT-2027", "orderId": "ord_01JF3K8QZ4",
               "attemptId": "att_01JF3K8R7M", "grossPaise": 2500000, "feePaise": 50000, "taxPaise": 9000,
               "netPaise": 2441000, "result": "SETTLED" } ] }
```

##### List Bank Formats

```http
GET /v1/payments/bank-formats
```

Response `200 OK`:
```json
{
  "formats": [
    { "formatId": "DEFAULT",
      "headers": { "date": "date", "type": "transaction type", "description": "description", "debit": "debit amount", "credit": "credit amount" },
      "headerRowIndex": 0, "delimiter": ",", "dateFormats": ["DD/MM/YYYY", "YYYY-MM-DD"], "decimalSeparator": ".",
      "referencePatterns": { "utr": "\\b\\d{12}\\b", "settlementId": { "mock": "mock_stl_\\d{8}" } },
      "maxFileBytes": 5242880, "edited": false }
  ]
}
```

##### Update Bank Format

```http
PUT /v1/payments/bank-formats/AXIS
```

Body: the format fields shown in [List Bank Formats](#list-bank-formats), without `formatId` and `edited`. Response `200 OK`: `{ "format": { ... } }`.

##### Create Bank Upload

```http
POST /v1/payments/bank-uploads
```
```json
{ "formatId": "DEFAULT", "fileName": "december.csv", "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08" }
```

Response `200 OK`:
```json
{ "uploadId": "upl_01JF8E5F2G", "uploadUrl": "https://<payments-bucket>.s3.amazonaws.com/bank-uploads/upl_01JF8E5F2G.csv?X-Amz-...", "expiresAt": "2026-12-07T09:15:00Z" }
```

##### List Bank Uploads

```http
GET /v1/payments/bank-uploads
```

Response `200 OK`: `{ "uploads": [ { ... } ], "nextToken": null }`, each as in [Get Bank Upload](#get-bank-upload) without `rowErrors`.

##### Get Bank Upload

```http
GET /v1/payments/bank-uploads/upl_01JF8E5F2G
```

Response `200 OK`:
```json
{
  "uploadId": "upl_01JF8E5F2G", "formatId": "DEFAULT", "fileName": "december.csv", "status": "COMPLETED",
  "counts": { "rows": 8, "matched": 4, "suggested": 1, "unmatched": 3, "skipped": 0 },
  "errorCount": 0, "rowErrors": [], "createdAt": "2026-12-07T09:00:00Z",
  "createdBy": "7c9e6679-7425-40de-944b-e07fc1f90ae7", "processedAt": "2026-12-07T09:00:20Z"
}
```

`rowErrors[].code`: `FILE_TOO_LARGE`, `INVALID_ENCODING`, `INVALID_HEADER`, `EMPTY_FILE`, `MALFORMED_ROW`, `INVALID_DATE`, `INVALID_AMOUNT`, `PROCESSING_TIMEOUT`, `PROCESSING_ERROR`.

##### List Bank Lines

```http
GET /v1/payments/bank-lines?uploadId=upl_01JF8E5F2G&status=SUGGESTED
```

Response `200 OK`:
```json
{
  "lines": [
    { "lineId": "upl_01JF8E5F2G-0003", "uploadId": "upl_01JF8E5F2G", "row": 3, "date": "2026-12-06", "type": "NEFT",
      "description": "NEFT from J DOE", "debitPaise": 0, "creditPaise": 2500000, "extractedRef": null,
      "matchStatus": "SUGGESTED", "matchedTo": [], "history": [],
      "suggestions": [ { "type": "OFFLINE_ATTEMPT", "tourId": "TOT-2027", "orderId": "ord_01JF9F6G3H", "id": "att_01JF9F6G4J" } ] }
  ],
  "nextToken": null
}
```

##### Match Bank Line

```http
POST /v1/payments/bank-lines/upl_01JF8E5F2G-0003/match
```
```json
{ "targets": [ { "type": "OFFLINE_ATTEMPT", "tourId": "TOT-2027", "orderId": "ord_01JF9F6G3H", "id": "att_01JF9F6G4J" } ] }
```

Response `200 OK`: `{ "line": { ... } }` with `matchStatus` `MANUAL`.

##### Unmatch Bank Line

```http
POST /v1/payments/bank-lines/upl_01JF8E5F2G-0003/unmatch
```

Response `200 OK`: `{ "line": { ... } }` with `matchStatus` `UNMATCHED`.

##### Ignore Bank Line

```http
POST /v1/payments/bank-lines/upl_01JF8E5F2G-0005/ignore
```
```json
{ "reason": "Unrelated vendor payment" }
```

Response `200 OK`: `{ "line": { ... } }` with `matchStatus` `IGNORED`.

##### Get Reconciliation Report

```http
GET /v1/payments/reconciliation/report?from=2026-12-01&to=2026-12-07
```

Response `200 OK`:
```json
{
  "from": "2026-12-01", "to": "2026-12-07",
  "credits": { "matched": { "count": 4, "amountPaise": 7441000 }, "unmatched": { "count": 2, "amountPaise": 300000 }, "ignored": { "count": 0, "amountPaise": 0 } },
  "debits": { "matched": { "count": 1, "amountPaise": 500000 }, "unmatched": { "count": 0, "amountPaise": 0 }, "ignored": { "count": 1, "amountPaise": 90000 } },
  "shortPaise": 0, "excessPaise": 0
}
```

##### Payment Gateway Callback

```http
POST /v1/payments/callbacks/mock
X-Mock-Timestamp: 1796464931
X-Mock-Signature: <hex HMAC-SHA256>
```

The body is defined by the provider; clients of this API never build it. Response `200 OK` with `data` `{}`.

## Error codes

Request and response examples for event and hotel endpoints are in [Events Examples](#events-examples) and [Hotels Examples](#hotels-examples).

### Self-service, ownership, and registration codes

| Code | HTTP | When returned |
|---|---:|---|
| `VALIDATION_ERROR` | 400 | A request body, field value, timestamp, boolean, or mutually exclusive choice is invalid; a client supplies `riderId`; or `selfNotRidingAllowed` is sent on a non-START stage |
| `INVALID_STAGE_LAYOUT` | 400 | Ride stages do not contain exactly one START first and one FINISH last, or another stage type is in an invalid position |
| `TOUR_NOT_ACTIVE` | 409 | Rider self check-in is requested when the tour is missing or not ACTIVE |
| `RIDER_NOT_IN_TOUR` | 403 | Rider API self-service identity cannot be linked to an active TourRider row |
| `RIDE_NOT_FOUND` | 404 | The requested ride does not exist |
| `RIDE_NOT_TODAY` | 409 | The requested ride date is not today's UTC date |
| `RIDE_NOT_ACTIVE` | 409 | Ride status is not OPEN or STARTED |
| `STAGE_NOT_FOUND` | 404 | Requested stage number is absent from the ride |
| `PIT_STOP_NOT_OPEN` | 409 | The requested PIT_STOP stage is not OPEN |
| `SELF_CHECKIN_NOT_ALLOWED` | 403 | The calculated stage, Not Riding, Quit Riding, or event activity self-service permission is false |
| `NOT_RIDING_NOT_AVAILABLE` | 409 | Not Riding is enabled but the ride is not OPEN |
| `QUIT_RIDING_NOT_AVAILABLE` | 409 | Quit Riding is enabled but the ride is not STARTED, or the rider already checked in at FINISH |
| `RIDER_ALREADY_QUIT` | 409 | The rider has a non-cancelled Quit Riding record for this ride; further rider self check-ins are blocked |
| `QUIT_RIDING_CANCEL_NOT_ALLOWED` | 403 | Rider attempts to cancel a Quit Riding record; only Management may cancel it |
| `NOT_OWN_CHECKIN` | 403 | Rider attempts to cancel another rider's check-in |
| `NOT_OWN_DATA` | 403 | Rider requests another rider's check-in list or event progress |
| `NOT_OWN_RECORD` | 403 | Rider attempts to cancel another rider's event activity record |
| `REGISTRATION_NOT_ENABLED` | 409 | Registration is requested for an event whose `registrationEnabled` is false |
| `REGISTRATION_CLOSED` | 409 | Registration or unregistration is requested after the occurrence leaves PLANNED |
| `REGISTRATION_NOT_FOUND` | 404 | An unregistration is requested for a rider without a registration row |
| `RIDER_NOT_REGISTERED_FOR_EVENT` | 403 | Activity recording is attempted while event registration is enabled and the rider has no occurrence registration |
| `OCCURRENCE_NOT_ACTIVE` | 409 | An event record or self-record cancellation is attempted when occurrence status is not ACTIVE |
| `SELF_SERVICE_NOT_ALLOWED` | 403 | Rider self-recording or cancellation is attempted while the calculated activity permission is false |

Ride self-service also uses existing errors including `RIDE_CLOSED`, `DUPLICATE_CHECKIN`, `DUPLICATE_NOT_RIDING`, `RIDER_NOT_RIDING`, and `RIDER_QUIT_RIDING`. Event self-records reuse existing record errors including `EVENT_NOT_FOUND`, `OCCURRENCE_NOT_FOUND`, `ACTIVITY_NOT_FOUND`, `DUPLICATE_ACTIVITY_RECORD`, `PREREQUISITE_NOT_MET`, `RECORD_NOT_FOUND`, and `RECORD_ALREADY_CANCELLED`.

### Tour registration codes

| Code | HTTP | When returned |
|---|---:|---|
| `TOUR_NOT_IN_REGISTRATION` | 409 | An `APPLICANT` activity is recorded on a tour that is not provisioned or not `OPEN` |
| `ALREADY_APPLIED` | 409 | The profile already applied for the tour or is already a tour rider |
| `PROFILE_NOT_FOUND` | 404 | The profile for pre-registration or personal-code update does not exist |
| `APPLICATION_NOT_FOUND` / `PARTICIPANT_NOT_FOUND` | 404 | The rider has not applied / staff named an unknown pre-registration ID |
| `APPLICANT_NOT_FOUND` | 404 | `GET /v1/tours/{tourId}/applicants/{preRegistrationId}` found no applicant |
| `PARTICIPANT_STATUS_NOT_ELIGIBLE` | 403 | The applicant's status is not in the activity's `eligibleStatuses` |
| `STAFF_ONLY_ACTIVITY` | 403 | A rider tries to record a `SET_STATUS` or `ALLOCATE_RIDER_ID` activity |
| `INVALID_STATUS_TRANSITION` | 409 | The decision's target status is not allowed from the current status |
| `APPLICANT_STATUS_CHANGED` | 409 | The applicant changed while the record was being written; retry |
| `INVALID_INPUT` | 422 | `inputs` do not match the activity `inputFields` |
| `PARTICIPANT_REF_NOT_ELIGIBLE` | 422 | A `PARTICIPANT_REF` input names the caller, an unknown applicant, or one with a status outside `refAllowedStatuses` |
| `EFFECT_RECORD_NOT_CANCELLABLE` | 409 | Cancelling a record that changed a participant |
| `RIDER_ID_TAKEN` / `INVALID_ID_FORMAT` | 409 / 400 | A manual Rider ID is in use / does not match the tour's ID format |
| `ID_SEQUENCE_EXHAUSTED` / `ID_SEQUENCE_CONFLICT` | 409 | No ID left below `maxValue` / no free ID found after repeated attempts |
| `ID_SEQUENCE_LOCKED` | 409 | An `ID_SEQUENCE` override is written for a tour that has already issued an ID |
| `PERSONAL_CODE_ALREADY_EXISTS` / `PROFILE_CHANGED` | 409 | The personal code is used by another profile / the profile's code changed since it was read |
| `OCCURRENCE_OUTSIDE_WINDOW` | 409 | An occurrence is started outside `startDate..endDate` |
| `ACTIVITY_WINDOW_CLOSED` | 409 | A record falls outside the activity window (`details.opensOn`, `details.closesOn`) |
| `OCCURRENCES_OUTSIDE_RANGE` | 409 | New dates of a `REPEATING` event would exclude an open occurrence (`details.occurrenceIds`) |
| `SINGLE_OCCURRENCE_EXISTS` | 409 | An occurrence is created for a `SINGLE` event that has a non-cancelled one |
| `START_DATE_LOCKED` | 409 | The start date of a `SINGLE` event changes after registrations, activity or payments |
| `EVENT_TYPE_LOCKED` | 409 | A `REPEATING` event cannot become `SINGLE` with its occurrences |
| `EVENT_UPDATE_CONFLICT` | 409 | The occurrence changed while the event was being updated |
| `SCOPE_LOCKED` | 409 | `participantScope` is changed on an event that has occurrences |
| `NOT_APPLICABLE` | 400 | Reconciliation is requested for an `APPLICANT` event |

### Tour archive codes

| Code | HTTP | When returned |
|---|---:|---|
| `ARCHIVE_EXPORT_FAILED` | 500 | The S3 export of a tour table failed during [Archive Tour](#archive-tour); `details.failedTable` names the table |
| `PAYMENTS_NOT_SETTLED` | 409 | A payment order is in progress or a refund is not final; `details` has `ordersInProgress` and `refundsPending` |

### Event and hotel errors

#### New error codes

In addition to the standard `400`/`401`/`403`/`404`/`409`/`500` statuses above, event and hotel endpoints introduce the codes below. The handler implementations and this API reference define the current behavior.

| Code | HTTP | Meaning |
|---|---|---|
| `EVENT_NOT_FOUND` / `EVENT_ALREADY_EXISTS` | 404 / 409 | Event definition lookup/create conflict |
| `OCCURRENCE_NOT_FOUND` / `OCCURRENCE_ALREADY_EXISTS` / `OCCURRENCE_CLOSED` | 404 / 409 / 409 | Occurrence lookup/create/edit conflicts |
| `INVALID_OCCURRENCE_TRANSITION` | 409 | Start/complete/cancel called from an invalid status |
| `NO_LINKED_OCCURRENCE` | 400 | Reconciliation requested with no `linkedOccurrenceRef` |
| `ACTIVITY_NOT_FOUND` | 404 | `activityId` not present/disabled on the event or occurrence |
| `SCAN_TYPE_NOT_ALLOWED` | 400 | Scanned `typeCode` not in the activity's effective `allowedTypeCodes` |
| `DUPLICATE_ACTIVITY_RECORD` | 409 | Rider already has a non-cancelled record for this activity+occurrence |
| `PREREQUISITE_NOT_MET` | 409 | Sequence/prerequisite activity not yet completed |
| `OCCURRENCE_NOT_ACTIVE` | 409 | Scan against an occurrence whose status is not `ACTIVE` |
| `BAGGAGE_NOT_IN_TOUR` | 409 | Rider's `baggageStatus=WITH_RIDER`, scan rejected |
| `RIDER_NOT_ASSIGNED` / `HOTEL_MISMATCH` | 403 / 403 | Second-layer authorisation failures (`eventAssignments`, hotel match) |
| `HOTEL_NOT_FOUND` / `HOTEL_ALREADY_EXISTS` | 404 / 409 | Hotel lookup/create conflict |
| `ROOM_CLASH` / `NON_RECIPROCAL_SHARING` / `ROOM_CAPACITY_EXCEEDED` | 409 | Room allocation validation failures |
| `UPLOAD_NOT_FOUND` | 404 | `uploadId` unknown |
| `BAGGAGE_DISPOSITION_REQUIRED` / `BAGGAGE_NOT_RETAINED` | 400 / 409 | Rider exit/baggage release validation |
| `RECORD_NOT_FOUND` / `RECORD_ALREADY_CANCELLED` | 404 / 409 | Activity record cancel conflicts |
| `USER_NOT_FOUND` / `USER_ALREADY_EXISTS` / `INVALID_EVENT_ASSIGNMENT` | 404 / 409 / 400 | Tour user assignment validation |

### Payment codes

Also used: `VALIDATION_ERROR` (400), `FORBIDDEN` (403), `TOUR_NOT_FOUND`, `PARTICIPANT_NOT_FOUND` (404) and the event record errors returned by the eligibility checks.

| Code | HTTP | When returned |
|---|---:|---|
| `IDEMPOTENCY_KEY_REQUIRED` | 400 | The `Idempotency-Key` header is missing or not a UUID |
| `PAYMENT_SIGNATURE_INVALID` | 401 | A callback signature or timestamp check failed |
| `PAYMENT_ORDER_NOT_FOUND` / `PAYMENT_REFUND_NOT_FOUND` / `PAYMENT_EXCEPTION_NOT_FOUND` | 404 | Unknown order (or another rider's), refund or exception |
| `SETTLEMENT_NOT_FOUND` / `BANK_FORMAT_NOT_FOUND` / `BANK_UPLOAD_NOT_FOUND` / `BANK_LINE_NOT_FOUND` | 404 | Unknown reconciliation record |
| `PAYMENT_PROVIDER_UNKNOWN` | 404 | A callback names an unknown provider |
| `PAYMENTS_DISABLED` | 409 | Payments are off for the platform or tour (new online payments and new requests only) |
| `PAYMENT_NOT_REQUIRED` | 409 | The activity has no payment |
| `ALREADY_PAID` | 409 | Already paid for this activity and occurrence, or the order is already paid |
| `ORDER_NOT_PAYABLE` | 409 | The order is expired, cancelled or reversed |
| `PAYMENT_IN_PROGRESS` | 409 | An offline payment is recorded while an online attempt is pending |
| `PAYMENT_STATE_CHANGED` | 409 | The record is no longer in the expected state, or a payment went through and is still being confirmed; reload |
| `REQUEST_NOT_CANCELLABLE` | 409 | The request is not `OPEN` |
| `TOUR_NOT_OPEN_FOR_REQUESTS` | 409 | The tour is not `OPEN`, `ACTIVE` or `COMPLETED` |
| `TOUR_NOT_PROVISIONED` | 409 | Payments are enabled, or an offline payment is recorded, for a tour without tables |
| `BANK_FILE_DUPLICATE` | 409 | The same file was already processed (`details.uploadId`) |
| `BANK_LINE_ALREADY_MATCHED` | 409 | The line already has a match |
| `PAYMENT_REQUIRED` | 409 | Rider self-completes a payment activity (event API) |
| `USE_OFFLINE_PAYMENT` | 409 | Staff record or scan on a payment activity (event API) |
| `PAYMENT_RECORD_NOT_CANCELLABLE` | 409 | A record created by a payment is cancelled (event API) |
| `PAYMENT_LOCKED` | 409 | A locked payment activity is changed or removed, or a payment started while the definition was saved (event definition API) |
| `PAYMENTS_NOT_SETTLED` | 409 | A tour with unfinished payments is archived (`details` has the counts) |
| `PAYLOAD_TOO_LARGE` | 413 | Callback body over 64 KB |
| `PAYMENT_NOT_ALLOWED_FOR_EFFECT` / `PAYMENT_REQUIRES_SELF_SERVICE` / `PAYMENT_NOT_OVERRIDABLE` | 422 | Event definition and override validation |
| `REFUND_EXCEEDS_PAID` / `REFUND_MODE_NOT_ALLOWED` | 422 | Refund validation |
| `MODE_NOT_ALLOWED` | 422 | The mode is not in `allowedModes` |
| `IDEMPOTENCY_KEY_REUSED` | 422 | The same key was sent with a different body |
| `PAYMENT_RATE_LIMITED` | 429 | Too many order or attempt creations by one rider |
| `PAYMENT_GATEWAY_ERROR` | 502 | The provider call failed |
| `PAYMENT_PROVIDER_NOT_CONFIGURED` | 503 | No adapter or credentials for the mode |

## HTTP Status Codes

| Code | Usage |
|------|-------|
| 200 | Success (GET, PUT) |
| 201 | Created (POST) |
| 204 | No Content (DELETE) |
| 400 | Bad Request (validation errors) |
| 401 | Unauthorized (missing/invalid token) |
| 403 | Forbidden (insufficient permissions) |
| 404 | Not Found |
| 409 | Conflict (duplicate check-in) |
| 500 | Internal Server Error |

## Authorization

Endpoint-specific authorization requirements appear in the contract tables below. Exact permission names and the current Cognito group mapping are maintained in [RBAC](rbac.md) and `src/layers/common/rbac.py`. Some operations, including pit-stop actions and event scans, also enforce stage or tour-assignment constraints in the handler.

### Management web browser CORS

When the `ManagementWebAllowedOrigins` stack parameter is set (comma-separated origins), the management HTTP API allows only those exact origins, the headers `Authorization`, `Content-Type`, and `If-None-Match`, and exposes `ETag`. Conditional event reads use `If-None-Match` and return `304` when unchanged. When the parameter is empty, the existing wildcard policy applies. Origin-less native app calls and the rider HTTP API are unaffected.

## Request Validation

All requests are validated at three levels: API Gateway auth, Lambda RBAC, and handler-level schema/business validation.

### Common Validation Rules

1. **Authentication**
   - All API routes are JWT-authorized via Cognito User Pool authorizers, except the payment [gateway callback](#payments), which is verified by the provider's signature.

2. **Authorization (RBAC permissions in Lambda)**
   - `TOUR_MANAGE`: create/archive tours
  - `RIDE_MANAGE`: create/update/open/start/close rides
  - `PIT_STOP_MANAGE`: open/close pit-stop stages
   - `RIDER_EXIT`: mark rider as `EXITED`, release retained baggage, and cancel rider exit
  - `CHECKIN`: create check-ins, with additional stage-aware enforcement for `PS_<n>_USER` roles on regular pit-stop check-ins
  - `EVENT_MANAGE`: create/update event definitions
  - `EVENT_OCCURRENCE_MANAGE`: create/update/start/complete/cancel event occurrences
  - `EVENT_SCAN`: create/cancel event activity records
  - `HOTEL_ALLOC_MANAGE`: manage hotels and room allocations
  - `USER_MANAGE`: create/update tour-scoped user assignments
  - `NOTIFICATION_MANAGE`: create announcements and manage notification rules

### Pit Stop Role Rules

1. `PS_1_USER` can create a regular check-in only for stage `1` when stage type is `PIT_STOP`.
2. `PS_2_USER`, `PS_3_USER`, and higher follow the same pattern using their numeric suffix.
3. Stage `0` is always `START`, the last stage is always `FINISH`, and pit stop roles cannot create regular check-ins for either of those stage types.
4. A user may hold multiple `PS_<n>_USER` groups and may create regular check-ins for any matching assigned pit-stop stage.
5. Any `PS_<n>_USER` role may create a `Quit Riding` check-in.
6. `PS_<n>_USER` may open or close only pit stop stage `n`; `SUPER_USER` and `ADMINISTRATOR` may manage any pit stop stage.
7. Pit stop open/close is valid only for `PIT_STOP` stages while the ride status is `STARTED`.

3. **Identifier and format validators**
   - Rider ID: `R1` to `R999` (`^R([1-9]\d{0,2})$`)
   - Tour ID: 3-50 chars, starts with letter/number, allowed chars `[a-zA-Z0-9_.-]`
   - Ride ID: `RIDE###` (for example `RIDE001`)
  - Stage ID: `S###` (for example `S000`)
   - Date: `YYYY-MM-DD`
   - Datetime: ISO 8601 UTC with `Z` suffix only
   - Time: `HH:MM` 24-hour format

4. **General body requirements**
   - `validate_required_fields` rejects missing fields and fields explicitly set to `null`.
   - Invalid JSON request body returns `400`.

### Implemented Check-In Business Validation

1. Stage number must be within ride stage range (0 to total stages - 1).
2. Rider must be registered in the tour.
3. Duplicate normal check-in at same stage is rejected (`DUPLICATE_CHECKIN`).
4. Duplicate Not Riding is rejected (`DUPLICATE_NOT_RIDING`).
5. Rider marked Not Riding cannot create normal check-in (`RIDER_NOT_RIDING`).
6. Rider with previous Quit Riding cannot check in again (`RIDER_QUIT_RIDING`), except a request timestamp that predates the quit timestamp.
7. Ride in CLOSED status rejects check-ins (`RIDE_CLOSED`), except a request timestamp that predates `closedAt`.
8. `stageNumber` is mandatory only for normal check-ins; Not Riding and Quit Riding entries can be created without stage attributes.

### Additional Endpoint-Specific Validation Highlights

1. Create Tour enforces `endDate >= startDate` and unique `tourId`.
2. Create Ride enforces positive `totalDistance`, positive integer `rideNo`, and sequential `stages` with `START` first and `FINISH` last.
3. List filters validate enum values (`status`, `role`, `notification type`).
4. Dashboard, dashboard-progress, rider-details, and config endpoints support ETag and conditional `304 Not Modified`.

## Rate Limiting

Not critical for initial implementation given low volume, but consider:
- Per-user limits: 100 requests/minute
- API-wide limits: 1000 requests/minute
- Burst capacity: 200 requests

## API Development Phases

### Phase 1: Core Operations (MVP)
- ✅ Get today's ride
- ✅ Get tour riders
- ✅ Create check-in
- ✅ Get dashboard data
- ✅ Get rider by Rider ID

### Phase 2: Management
- Create/update rides
- Close ride
- User management

### Phase 3: Historical & Analytics
- Historical ride queries
- Check-in analytics
- Export to Excel


## Rider profile configuration and write contracts

### `GET /v1/config` (shared config reader)
This endpoint returns enabled AppConfig entries and the current schema hash used by profile writes.

```json
{
  "success": true,
  "data": {
    "definitionsVersion": "8d2a2a9f2c2e4b2f...",
    "items": [
      {
        "configType": "RIDER_PROFILE_ATTRIBUTE",
        "configId": "photo",
        "enabled": true,
        "config": {
          "type": "IMAGE",
          "storage": { "scope": "CORE", "path": "photoS3Key" }
        }
      }
    ]
  }
}
```

Clients **must use** `data.definitionsVersion` from the server response and **must not compute** their own value.

### Admin profile-config APIs (TourDataApi, `ADMINISTRATOR`)

Both routes require the `ADMINISTRATOR` group. `configType` is case-insensitive and must be `RIDER_PROFILE_ATTRIBUTE`, `RIDER_PROFILE_SECTION`, `LOV`, or `ID_SEQUENCE`.

`ID_SEQUENCE` entries set the pre-registration and Rider ID formats. `configId` is `DEFAULT` (both `PRE_REGISTRATION` and `RIDER` required) or `TOUR#<tourId>` (either kind). Each kind is `{prefix, startAt, maxValue, padLength}`: `prefix` 1-4 letters `A-Z`, `startAt` ≥ 1, `maxValue` ≥ `startAt` and ≤ 999999, `padLength` 0-6; the resolved prefixes of a tour must differ. Writing the override of a tour that has already issued an ID returns `409 ID_SEQUENCE_LOCKED`. Example `config`: `{"PRE_REGISTRATION": {"prefix": "P", "startAt": 1, "maxValue": 999, "padLength": 0}, "RIDER": {"prefix": "R", "startAt": 1, "maxValue": 999, "padLength": 0}}`.

#### `GET /v1/admin/config/{configType}`

Returns the entries for that type, sorted by `configId`, with `items`, `count`, and normalized `configType`.

```json
{
  "success": true,
  "data": {
    "items": [
      {
        "configType": "RIDER_PROFILE_ATTRIBUTE",
        "configId": "name",
        "enabled": true,
        "version": 3,
        "updatedAt": "2026-09-28T10:00:00Z",
        "config": {
          "label": "Name",
          "sectionId": "personal",
          "type": "TEXT",
          "storage": { "scope": "CORE", "path": "name" },
          "required": true
        }
      }
    ]
  }
}
```

#### `PUT /v1/admin/config/{configType}/{configId}`

The JSON object requires `version`; `enabled` (default `true`), `description` (default empty), and `config` are optional. New entries start at version 1. Updates must submit the currently stored version; stale versions return `409 CONFIG_VERSION_CONFLICT`. Entry validation depends on the configuration type.

```json
{
  "version": 3,
  "enabled": true,
  "config": {
    "label": "Photo",
    "sectionId": "personal",
    "type": "IMAGE",
    "storage": { "scope": "CORE", "path": "photoS3Key" },
    "required": false,
    "system": true,
    "handler": "PROFILE_PHOTO"
  }
}
```

### Rider profile write APIs

#### `POST /v1/riders/profile`
```json
{
  "name": "Rider Name",
  "phone": "+919999999999",
  "photoS3Key": "riders/P123/photo/profile.jpg",
  "address": {
    "line1": "Street 1",
    "city": "Chennai",
    "country": "India",
    "state": "Tamil Nadu",
    "postalCode": "600001"
  },
  "attributes": {
    "dietaryPreference": "VEG"
  },
  "definitionsVersion": "8d2a2a9f2c2e4b2f..."
}
```

#### `PUT /v1/riders/profile/{profileId}`
```json
{
  "name": "Updated Name",
  "photoS3Key": "profiles/P123/legacy-photo.jpg",
  "attributes": {
    "bloodGroup": null
  },
  "definitionsVersion": "8d2a2a9f2c2e4b2f..."
}
```

Notes:
- Top-level keys resolve by CORE storage path first (for example `photoS3Key`), then by attribute key.
- `attributes.<key>` resolves by attribute key.
- Optional attributes accept `null` to clear the stored value.
- Required attributes are validated on the final merged profile.

### Attribute upload/download APIs

Both routes require an existing profile and an enabled profile attribute configured as `FILE` or `IMAGE` with `storage.scope=ATTRIBUTES`. The upload request body requires `contentType` and integer `sizeBytes`; configured `allowedMimeTypes` and `maxFileSizeBytes` are enforced. The upload handler enforces profile ownership for RiderApi calls; TourDataApi calls require authentication but have no additional role check in this handler.

The upload URL is valid for 300 seconds and requires the uploaded object to use the requested `Content-Type`:

```json
{
  "success": true,
  "data": {
    "uploadUrl": "https://...",
    "s3Key": "riders/P123/attributes/insuranceCard/7db8....pdf",
    "expiresIn": 300,
    "profileId": "P123",
    "attributeKey": "insuranceCard"
  }
}
```

The download route takes no query parameters or request body. RiderApi requests are restricted to the profile owner (or an administrator); TourDataApi requests are subject to management visibility checks: sensitive attributes require `ADMINISTRATOR` or `SUPER_USER`, and attributes not visible to all management users are restricted to those elevated roles. Its presigned URL also expires after 300 seconds:

```json
{
  "success": true,
  "data": {
    "downloadUrl": "https://...",
    "s3Key": "riders/P123/attributes/insuranceCard/7db8....pdf",
    "expiresIn": 300,
    "profileId": "P123",
    "attributeKey": "insuranceCard"
  }
}
```

### Rider profile related error codes
- `UNKNOWN_OR_DISABLED_ATTRIBUTE`
- `ADMIN_ONLY_ATTRIBUTE`
- `PROFILE_DEFINITIONS_CHANGED`
- `CONFIG_VERSION_CONFLICT`
- `SYSTEM_ATTRIBUTE_PROTECTED`
- `IMMUTABLE_FIELD`
- `PROFILE_ACCESS_DENIED`

Attribute file routes are exposed on both APIs:
- RiderApi: profile-owner access, with administrator override
- TourDataApi: upload requires authentication; download is subject to role/visibility filtering
