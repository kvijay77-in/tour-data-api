"""Tour registration workflow: APPLICANT-scope events, applicant effects and APIs."""

import json
import os
import sys

import boto3
import pytest
from moto import mock_aws

sys.path.insert(0, 'src/layers/common')
sys.path.insert(0, 'src/functions/events')
sys.path.insert(0, 'src/functions/applicants')
sys.path.insert(0, 'src/functions/tours')

TOUR = 'TOT-2027'
EVENT = 'EVT-JOIN'
TODAY = '2026-03-10'
OCCURRENCE = f'{EVENT}#2026-03-01#1'
OCC_PATH = {'tourId': TOUR, 'eventId': EVENT, 'occurrenceId': OCCURRENCE}

ACTIVITIES = [
    {'activityId': 'ACT-001', 'name': 'Pre-register', 'sequenceNo': 0,
     'effect': 'CREATE_PARTICIPANT', 'selfServiceAllowed': True},
    {'activityId': 'ACT-002', 'name': 'Confirm participation', 'sequenceNo': 1,
     'effect': 'SET_STATUS', 'selfServiceAllowed': True,
     'eligibleStatuses': ['PRE_REGISTERED', 'WAIT_LISTED', 'NOT_ACCEPTED'],
     'decisionOptions': [
         {'value': 'ACCEPT', 'label': 'Accept', 'targetStatus': 'CONFIRMED'},
         {'value': 'WAITLIST', 'label': 'Wait-list', 'targetStatus': 'WAIT_LISTED'},
         {'value': 'REJECT', 'label': 'Not accepted', 'targetStatus': 'NOT_ACCEPTED'},
     ]},
    {'activityId': 'ACT-003', 'name': 'Tour fee', 'sequenceNo': 2, 'effect': 'SET_STATUS',
     'eligibleStatuses': ['CONFIRMED'],
     'decisionOptions': [{'value': 'PAID', 'label': 'Paid', 'targetStatus': 'TOUR_FEE_PAID'}]},
    {'activityId': 'ACT-004', 'name': 'Add-ons', 'sequenceNo': 3, 'effect': 'CAPTURE_INPUT',
     'selfServiceAllowed': True, 'eligibleStatuses': ['TOUR_FEE_PAID'],
     'inputFields': [{'key': 'addons', 'label': 'Add-ons', 'type': 'MULTI_SELECT',
                      'options': [{'value': 'SINGLE_OCCUPANCY', 'label': 'Single room'},
                                  {'value': 'LATE_CHECKOUT', 'label': 'Late checkout'}]}]},
    {'activityId': 'ACT-005', 'name': 'Roommate', 'sequenceNo': 4, 'effect': 'CAPTURE_INPUT',
     'selfServiceAllowed': True, 'eligibleStatuses': ['TOUR_FEE_PAID'],
     'inputFields': [{'key': 'roommate', 'label': 'Roommate', 'type': 'PARTICIPANT_REF',
                      'required': True,
                      'refAllowedStatuses': ['TOUR_FEE_PAID', 'REGISTERED']}]},
    {'activityId': 'ACT-006', 'name': 'Withdraw', 'sequenceNo': 5,
     'effect': 'WITHDRAW_PARTICIPANT', 'selfServiceAllowed': True},
    {'activityId': 'ACT-007', 'name': 'Allocate Rider ID', 'sequenceNo': 6,
     'effect': 'ALLOCATE_RIDER_ID', 'eligibleStatuses': ['TOUR_FEE_PAID']},
]


def _event(groups, path, method='GET', body=None, query=None, sub='admin-1'):
    return {
        'version': '2.0',
        'rawPath': 'ignored',
        'requestContext': {
            'http': {'method': method},
            'authorizer': {'jwt': {'claims': {'sub': sub, 'cognito:groups': ','.join(groups)}}},
        },
        'pathParameters': path,
        'queryStringParameters': query,
        'headers': {},
        'body': json.dumps(body) if body is not None else None,
    }


def _data(response):
    return json.loads(response['body']).get('data')


def _error(response):
    return json.loads(response['body'])['error']['code']


def _create_shared_tables(dynamodb):
    dynamodb.create_table(
        TableName='test-tour-master',
        KeySchema=[{'AttributeName': 'tourId', 'KeyType': 'HASH'}],
        AttributeDefinitions=[
            {'AttributeName': 'tourId', 'AttributeType': 'S'},
            {'AttributeName': 'status', 'AttributeType': 'S'},
        ],
        GlobalSecondaryIndexes=[{
            'IndexName': 'StatusIndex',
            'KeySchema': [{'AttributeName': 'status', 'KeyType': 'HASH'}],
            'Projection': {'ProjectionType': 'ALL'},
        }],
        BillingMode='PAY_PER_REQUEST',
    )
    dynamodb.create_table(
        TableName='test-app-config',
        KeySchema=[{'AttributeName': 'configType', 'KeyType': 'HASH'},
                   {'AttributeName': 'configId', 'KeyType': 'RANGE'}],
        AttributeDefinitions=[{'AttributeName': 'configType', 'AttributeType': 'S'},
                              {'AttributeName': 'configId', 'AttributeType': 'S'}],
        BillingMode='PAY_PER_REQUEST',
    )
    dynamodb.create_table(
        TableName='test-rider-profile',
        KeySchema=[{'AttributeName': 'profileId', 'KeyType': 'HASH'}],
        AttributeDefinitions=[{'AttributeName': 'profileId', 'AttributeType': 'S'}],
        BillingMode='PAY_PER_REQUEST',
    )
    dynamodb.create_table(
        TableName='test-rider-tours',
        KeySchema=[{'AttributeName': 'profileId', 'KeyType': 'HASH'},
                   {'AttributeName': 'tourId', 'KeyType': 'RANGE'}],
        AttributeDefinitions=[{'AttributeName': 'profileId', 'AttributeType': 'S'},
                              {'AttributeName': 'tourId', 'AttributeType': 'S'}],
        BillingMode='PAY_PER_REQUEST',
    )
    dynamodb.create_table(
        TableName='test-rider-cognito-user',
        KeySchema=[{'AttributeName': 'cognitoUserName', 'KeyType': 'HASH'}],
        AttributeDefinitions=[{'AttributeName': 'cognitoUserName', 'AttributeType': 'S'}],
        BillingMode='PAY_PER_REQUEST',
    )


@pytest.fixture
def registration(monkeypatch):
    env = {
        'AWS_ACCESS_KEY_ID': 'testing', 'AWS_SECRET_ACCESS_KEY': 'testing',
        'AWS_DEFAULT_REGION': 'us-east-1', 'STACK_NAME': 'test-stack',
        'TOUR_MASTER_TABLE': 'test-tour-master', 'APP_CONFIG_TABLE': 'test-app-config',
        'RIDER_PROFILE_TABLE': 'test-rider-profile', 'RIDER_TOURS_TABLE': 'test-rider-tours',
        'RIDER_COGNITO_USER_TABLE': 'test-rider-cognito-user',
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    for key in ('NOTIFICATION_RULE_TABLE', 'RIDER_USER_POOL_ID', 'RIDER_API_ID'):
        monkeypatch.delenv(key, raising=False)

    with mock_aws():
        dynamodb = boto3.resource('dynamodb', region_name='us-east-1')
        client = boto3.client('dynamodb', region_name='us-east-1')
        _create_shared_tables(dynamodb)

        import dynamodb_utils
        import event_engine
        import applicant_events
        import tour_provisioning
        monkeypatch.setattr(dynamodb_utils, 'TABLES', {})
        monkeypatch.setattr(dynamodb_utils, 'dynamodb', dynamodb)
        for table_type in ('Event', 'EventOccurrence', 'EventActivityLogs',
                           'EventRegistration', 'TourRider', 'TourApplicant'):
            tour_provisioning.create_tour_table(client, table_type, TOUR)

        dynamodb.Table('test-tour-master').put_item(Item={
            'tourId': TOUR, 'name': 'Tour of Test', 'status': 'PLANNING',
            'startDate': '2027-01-10', 'endDate': '2027-01-20',
            'provisionedAt': '2026-01-01T00:00:00Z',
        })
        profiles = dynamodb.Table('test-rider-profile')
        for profile_id, name, code in (('PA', 'Asha', 'A001'), ('PB', 'Bala', None),
                                       ('PC', 'Chen', None), ('PD', 'Devi', None)):
            item = {'profileId': profile_id, 'name': name, 'email': f'{name.lower()}@x.test'}
            if code:
                item['personalCode'] = code
            profiles.put_item(Item=item)
        links = dynamodb.Table('test-rider-cognito-user')
        for sub, profile_id in (('sub-a', 'PA'), ('sub-b', 'PB'), ('sub-c', 'PC'), ('sub-d', 'PD')):
            links.put_item(Item={'cognitoUserName': sub, 'profileId': profile_id})

        monkeypatch.setattr(event_engine, 'utc_today_iso', lambda: TODAY)
        sent = []
        monkeypatch.setattr(
            applicant_events, 'notify',
            lambda rule_id, **kwargs: sent.append({'ruleId': rule_id, **kwargs}),
        )
        yield {'dynamodb': dynamodb, 'notifications': sent}


def _setup_event(activities=None, start=True):
    from create_event import lambda_handler as create_event
    from create_occurrence import lambda_handler as create_occurrence
    from start_occurrence import lambda_handler as start_occurrence

    response = create_event(_event(['ADMINISTRATOR'], {'tourId': TOUR}, 'POST', {
        'eventId': EVENT, 'eventName': 'Join the tour', 'eventType': 'SINGLE',
        'location': 'Online', 'participantScope': 'APPLICANT',
        'startDate': '2026-03-01', 'endDate': '2026-04-30',
        'selfServiceAllowed': True, 'sequenceEnforced': False,
        'defaultAllowedTypeCodes': [], 'activities': activities or ACTIVITIES,
    }), None)
    assert response['statusCode'] == 201, response['body']
    response = create_occurrence(_event(['ADMINISTRATOR'], {'tourId': TOUR, 'eventId': EVENT}, 'POST', {
        'startDate': '2026-03-01', 'endDate': '2026-03-31', 'seq': 1,
    }), None)
    assert response['statusCode'] == 201, response['body']
    if start:
        response = start_occurrence(_event(['ADMINISTRATOR'], OCC_PATH, 'POST', {}), None)
        assert response['statusCode'] == 200, response['body']


def _self(sub, activity_id, **extra):
    from create_self_record import lambda_handler
    body = {'activityId': activity_id, 'timestamp': f'{TODAY}T09:00:00Z', **extra}
    return lambda_handler(_event(['RIDER'], OCC_PATH, 'POST', body, sub=sub), None)


_STAFF_SECOND = [0]


def _staff(activity_id, participant_id=None, groups=('ADMINISTRATOR',), **extra):
    from create_activity_record import lambda_handler
    _STAFF_SECOND[0] += 1
    body = {'activityId': activity_id, 'method': 'MANUAL',
            'timestamp': f'{TODAY}T10:00:{_STAFF_SECOND[0] % 60:02d}Z', **extra}
    if participant_id:
        body['participantId'] = participant_id
    return lambda_handler(_event(list(groups), OCC_PATH, 'POST', body), None)


def _applicant(dynamodb, pre_registration_id):
    return dynamodb.Table(f'test-stack-TourApplicant-{TOUR}').get_item(
        Key={'preRegistrationId': pre_registration_id}).get('Item')


def _to_fee_paid(sub):
    pid = _data(_self(sub, 'ACT-001'))['participantId']
    assert _staff('ACT-002', pid, decision='ACCEPT')['statusCode'] == 201
    assert _staff('ACT-003', pid, decision='PAID')['statusCode'] == 201
    return pid


# ---------------------------------------------------------------------------
# Definition rules
# ---------------------------------------------------------------------------


def test_applicant_effects_rejected_on_tour_rider_events(registration):
    from create_event import lambda_handler as create_event
    response = create_event(_event(['ADMINISTRATOR'], {'tourId': TOUR}, 'POST', {
        'eventId': 'EVT-BAD', 'eventName': 'Bad', 'eventType': 'SINGLE', 'location': 'X',
        'startDate': '2026-03-01', 'endDate': '2026-03-31', 'sequenceEnforced': False,
        'defaultAllowedTypeCodes': [],
        'activities': [{'activityId': 'ACT-001', 'name': 'A', 'sequenceNo': 0,
                        'effect': 'SET_STATUS',
                        'decisionOptions': [{'value': 'OK', 'label': 'Ok',
                                             'targetStatus': 'CONFIRMED'}]}],
    }), None)
    assert response['statusCode'] == 400


def test_create_participant_must_be_first_activity(registration):
    activities = [dict(ACTIVITIES[1]), dict(ACTIVITIES[0], sequenceNo=5)]
    from create_event import lambda_handler as create_event
    response = create_event(_event(['ADMINISTRATOR'], {'tourId': TOUR}, 'POST', {
        'eventId': EVENT, 'eventName': 'Join', 'eventType': 'SINGLE', 'location': 'X',
        'participantScope': 'APPLICANT', 'startDate': '2026-03-01', 'endDate': '2026-04-30',
        'sequenceEnforced': False, 'defaultAllowedTypeCodes': [], 'activities': activities,
    }), None)
    assert response['statusCode'] == 400


def test_event_requires_dates(registration):
    from create_event import lambda_handler as create_event
    response = create_event(_event(['ADMINISTRATOR'], {'tourId': TOUR}, 'POST', {
        'eventId': EVENT, 'eventName': 'Join', 'eventType': 'SINGLE', 'location': 'X',
        'sequenceEnforced': False, 'defaultAllowedTypeCodes': [],
        'activities': [{'activityId': 'ACT-001', 'name': 'A', 'sequenceNo': 0}],
    }), None)
    assert response['statusCode'] == 400


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------


def test_full_lifecycle_links_applicant_rider_tours_and_tour_rider(registration):
    _setup_event()
    dynamodb = registration['dynamodb']
    tour = dynamodb.Table('test-tour-master').get_item(Key={'tourId': TOUR})['Item']
    assert tour['registrationOpen'] is True and tour['registrationEventId'] == EVENT

    created = _self('sub-a', 'ACT-001')
    assert created['statusCode'] == 201, created['body']
    record = _data(created)
    assert record['participantId'] == 'P1'
    assert record['participantType'] == 'APPLICANT'
    assert record['statusAfter'] == 'PRE_REGISTERED'
    assert record['participant']['status'] == 'PRE_REGISTERED'

    assert _staff('ACT-002', 'P1', decision='ACCEPT')['statusCode'] == 201
    assert _staff('ACT-003', 'P1', decision='PAID')['statusCode'] == 201
    allocated = _staff('ACT-007', 'P1')
    assert allocated['statusCode'] == 201, allocated['body']
    assert _data(allocated)['allocatedRiderId'] == 'R1'

    applicant = _applicant(dynamodb, 'P1')
    assert applicant['status'] == 'REGISTERED'
    assert applicant['riderId'] == 'R1'
    assert [entry['status'] for entry in applicant['statusHistory']] == [
        'PRE_REGISTERED', 'CONFIRMED', 'TOUR_FEE_PAID', 'REGISTERED']
    rider = dynamodb.Table(f'test-stack-TourRider-{TOUR}').get_item(Key={'riderId': 'R1'})['Item']
    assert rider['profileId'] == 'PA'
    assert rider['preRegistrationId'] == 'P1'
    assert rider['status'] == 'REGISTERED'
    assert rider['qrCodeData'] == 'A001'
    rider_tours = dynamodb.Table('test-rider-tours').get_item(
        Key={'profileId': 'PA', 'tourId': TOUR})['Item']
    assert rider_tours['status'] == 'REGISTERED'
    assert rider_tours['preRegistrationId'] == 'P1'
    assert rider_tours['riderId'] == 'R1'
    assert rider_tours['registeredOn']

    rules = [item['ruleId'] for item in registration['notifications']]
    assert rules == ['APPLICANT_PRE_REGISTERED', 'APPLICANT_REVIEW_PENDING',
                     'REGISTRATION_STATUS_CHANGED', 'REGISTRATION_STATUS_CHANGED',
                     'RIDER_ID_ALLOCATED']


def test_already_applied_and_profile_checks(registration):
    _setup_event()
    assert _self('sub-a', 'ACT-001')['statusCode'] == 201
    duplicate = _self('sub-a', 'ACT-001')
    assert duplicate['statusCode'] == 409 and _error(duplicate) == 'ALREADY_APPLIED'

    staff_create = _staff('ACT-001', profileId='PB')
    assert staff_create['statusCode'] == 201
    assert _data(staff_create)['participantId'] == 'P2'
    missing = _staff('ACT-001', profileId='NOPE')
    assert missing['statusCode'] == 404 and _error(missing) == 'PROFILE_NOT_FOUND'


def test_decision_can_be_recorded_again_and_transitions_are_enforced(registration):
    _setup_event()
    _self('sub-a', 'ACT-001')
    assert _staff('ACT-002', 'P1', decision='REJECT')['statusCode'] == 201
    reconfirmed = _staff('ACT-002', 'P1', decision='ACCEPT')
    assert reconfirmed['statusCode'] == 201
    assert _data(reconfirmed)['statusBefore'] == 'NOT_ACCEPTED'
    assert _data(reconfirmed)['statusAfter'] == 'CONFIRMED'

    # CONFIRMED is not eligible for ACT-002 any more.
    again = _staff('ACT-002', 'P1', decision='WAITLIST')
    assert again['statusCode'] == 403 and _error(again) == 'PARTICIPANT_STATUS_NOT_ELIGIBLE'
    bad_decision = _staff('ACT-003', 'P1', decision='UNKNOWN')
    assert bad_decision['statusCode'] == 400


def test_invalid_transition_rejected(registration):
    activities = [dict(a) for a in ACTIVITIES]
    activities[2] = dict(activities[2], eligibleStatuses=['PRE_REGISTERED', 'CONFIRMED'])
    _setup_event(activities)
    _self('sub-a', 'ACT-001')
    response = _staff('ACT-003', 'P1', decision='PAID')
    assert response['statusCode'] == 409 and _error(response) == 'INVALID_STATUS_TRANSITION'


def test_staff_only_effects_never_self_service(registration):
    _setup_event()
    _self('sub-a', 'ACT-001')
    response = _self('sub-a', 'ACT-002', outcome='COMPLETED')
    assert response['statusCode'] == 403 and _error(response) == 'STAFF_ONLY_ACTIVITY'


def test_event_scan_alone_cannot_record_applicant_activities(registration):
    _setup_event()
    _self('sub-a', 'ACT-001')
    response = _staff('ACT-002', 'P1', groups=('HOTEL_STAFF',), decision='ACCEPT')
    assert response['statusCode'] == 403
    allowed = _staff('ACT-002', 'P1', groups=('SUPER_USER',), decision='ACCEPT')
    assert allowed['statusCode'] == 201


def test_staff_records_must_be_manual_without_type_code(registration):
    _setup_event()
    _self('sub-a', 'ACT-001')
    response = _staff('ACT-002', 'P1', decision='ACCEPT', typeCode='1')
    assert response['statusCode'] == 400


def test_roommate_reference_rules_and_mutual_match(registration):
    _setup_event()
    a_id = _to_fee_paid('sub-a')
    self_ref = _self('sub-a', 'ACT-005', inputs={'roommate': a_id})
    assert self_ref['statusCode'] == 422 and _error(self_ref) == 'PARTICIPANT_REF_NOT_ELIGIBLE'

    b_id = _data(_self('sub-b', 'ACT-001'))['participantId']
    not_paid = _self('sub-a', 'ACT-005', inputs={'roommate': b_id})
    assert not_paid['statusCode'] == 422

    _staff('ACT-002', b_id, decision='ACCEPT')
    _staff('ACT-003', b_id, decision='PAID')
    assert _self('sub-a', 'ACT-005', inputs={'roommate': b_id.lower()})['statusCode'] == 201
    assert _self('sub-b', 'ACT-005', inputs={'roommate': a_id})['statusCode'] == 201
    # Re-recording an input activity replaces the snapshot.
    assert _self('sub-a', 'ACT-005', inputs={'roommate': b_id}, timestamp=f'{TODAY}T11:00:00Z')['statusCode'] == 201

    from list_applicants import lambda_handler as list_applicants
    data = _data(list_applicants(_event(['ADMINISTRATOR'], {'tourId': TOUR}), None))
    by_id = {item['preRegistrationId']: item for item in data['items']}
    assert by_id[a_id]['participantRefs'][0]['value'] == b_id
    assert by_id[a_id]['participantRefs'][0]['mutual'] is True


def test_disabled_input_options_are_rejected(registration):
    from update_activity_overrides import lambda_handler as update_overrides
    _setup_event()
    response = update_overrides(_event(['ADMINISTRATOR'], OCC_PATH, 'PUT', {
        'activityId': 'ACT-004', 'disabledInputOptions': {'addons': ['SINGLE_OCCUPANCY']},
    }), None)
    assert response['statusCode'] == 200, response['body']
    _to_fee_paid('sub-a')
    rejected = _self('sub-a', 'ACT-004', inputs={'addons': ['SINGLE_OCCUPANCY']})
    assert rejected['statusCode'] == 422 and _error(rejected) == 'INVALID_INPUT'
    accepted = _self('sub-a', 'ACT-004', inputs={'addons': ['LATE_CHECKOUT']})
    assert accepted['statusCode'] == 201


def test_withdraw_and_effect_records_cannot_be_cancelled(registration):
    from cancel_activity_record import lambda_handler as cancel_record
    _setup_event()
    _self('sub-a', 'ACT-001')
    decision = _data(_staff('ACT-002', 'P1', decision='ACCEPT'))
    response = cancel_record(_event(['ADMINISTRATOR'], {**OCC_PATH, 'recordId': decision['recordId']},
                                    'POST', {}), None)
    assert response['statusCode'] == 409 and _error(response) == 'EFFECT_RECORD_NOT_CANCELLABLE'

    withdrawn = _self('sub-a', 'ACT-006')
    assert withdrawn['statusCode'] == 201
    assert _applicant(registration['dynamodb'], 'P1')['status'] == 'WITHDRAWN'
    after = _self('sub-a', 'ACT-006', timestamp=f'{TODAY}T12:00:00Z')
    assert after['statusCode'] == 403


def test_manual_rider_id_and_conflicts(registration):
    _setup_event()
    a_id = _to_fee_paid('sub-a')
    b_id = _to_fee_paid('sub-b')
    bad = _staff('ACT-007', a_id, manualRiderId='X12')
    assert bad['statusCode'] == 400 and _error(bad) == 'INVALID_ID_FORMAT'
    manual = _staff('ACT-007', a_id, manualRiderId='R5')
    assert manual['statusCode'] == 201 and _data(manual)['allocatedRiderId'] == 'R5'
    taken = _staff('ACT-007', b_id, manualRiderId='R5')
    assert taken['statusCode'] == 409 and _error(taken) == 'RIDER_ID_TAKEN'
    automatic = _staff('ACT-007', b_id)
    assert _data(automatic)['allocatedRiderId'] == 'R1'


def test_tour_must_be_planning(registration):
    _setup_event()
    registration['dynamodb'].Table('test-tour-master').update_item(
        Key={'tourId': TOUR}, UpdateExpression='SET #s = :s',
        ExpressionAttributeNames={'#s': 'status'}, ExpressionAttributeValues={':s': 'ACTIVE'})
    response = _self('sub-a', 'ACT-001')
    assert response['statusCode'] == 409 and _error(response) == 'TOUR_NOT_IN_REGISTRATION'


def test_activity_window_closed(registration):
    activities = [dict(a) for a in ACTIVITIES]
    activities[0] = dict(activities[0], opensOn='2026-03-20', closesOn='2026-03-25')
    _setup_event(activities)
    response = _self('sub-a', 'ACT-001')
    assert response['statusCode'] == 409 and _error(response) == 'ACTIVITY_WINDOW_CLOSED'


def test_occurrence_start_outside_window(registration):
    import event_engine
    _setup_event(start=False)
    event_engine.utc_today_iso = lambda: '2026-05-01'
    from start_occurrence import lambda_handler as start_occurrence
    response = start_occurrence(_event(['ADMINISTRATOR'], OCC_PATH, 'POST', {}), None)
    assert response['statusCode'] == 409 and _error(response) == 'OCCURRENCE_OUTSIDE_WINDOW'


def test_complete_clears_registration_open(registration):
    from complete_occurrence import lambda_handler as complete_occurrence
    _setup_event()
    response = complete_occurrence(_event(['ADMINISTRATOR'], OCC_PATH, 'POST', {'force': True}), None)
    assert response['statusCode'] == 200, response['body']
    tour = registration['dynamodb'].Table('test-tour-master').get_item(Key={'tourId': TOUR})['Item']
    assert tour['registrationOpen'] is False
    assert 'registrationEventId' not in tour


# ---------------------------------------------------------------------------
# Bootstrap, dashboard and reads
# ---------------------------------------------------------------------------


def test_bootstrap_for_rider_without_tour_rider_shows_applicant_events(registration):
    from get_bootstrap import lambda_handler as bootstrap
    _setup_event()
    response = bootstrap(_event(['RIDER'], {'tourId': TOUR}, sub='sub-a'), None)
    assert response['statusCode'] == 200, response['body']
    occurrence = _data(response)['activeOccurrences'][0]
    assert occurrence['participant'] is None
    states = {item['activityId']: item for item in occurrence['activitySelfService']}
    assert states['ACT-001']['eligible'] is True
    assert states['ACT-001']['windowOpen'] is True
    assert states['ACT-002']['selfServiceAllowed'] is False

    _self('sub-a', 'ACT-001')
    occurrence = _data(bootstrap(_event(['RIDER'], {'tourId': TOUR}, sub='sub-a'), None))['activeOccurrences'][0]
    assert occurrence['participant']['preRegistrationId'] == 'P1'
    states = {item['activityId']: item for item in occurrence['activitySelfService']}
    assert states['ACT-001']['eligible'] is False
    assert states['ACT-004']['enabledInputOptions'] == {'addons': ['SINGLE_OCCUPANCY', 'LATE_CHECKOUT']}


def test_dashboard_counts_applicants_by_status(registration):
    from get_event_dashboard import lambda_handler as dashboard
    _setup_event()
    _self('sub-a', 'ACT-001')
    _self('sub-b', 'ACT-001')
    _staff('ACT-002', 'P1', decision='ACCEPT')
    response = dashboard(_event(['ADMINISTRATOR'], OCC_PATH), None)
    assert response['statusCode'] == 200, response['body']
    summary = _data(response)['summary']
    assert summary['participantScope'] == 'APPLICANT'
    assert summary['statusCounts'] == {'CONFIRMED': 1, 'PRE_REGISTERED': 1}
    act3 = next(item for item in summary['activities'] if item['activityId'] == 'ACT-003')
    assert act3['pending'] == 1


def test_reconciliation_not_applicable(registration):
    from get_reconciliation import lambda_handler as reconciliation
    _setup_event()
    response = reconciliation(_event(['ADMINISTRATOR'], OCC_PATH), None)
    assert response['statusCode'] == 400 and _error(response) == 'NOT_APPLICABLE'


def test_applicant_list_get_and_me(registration):
    from list_applicants import lambda_handler as list_applicants
    from get_applicant import lambda_handler as get_applicant
    from get_my_application import lambda_handler as my_application
    _setup_event()
    for sub in ('sub-a', 'sub-b', 'sub-c'):
        _self(sub, 'ACT-001')
    _staff('ACT-002', 'P2', decision='WAITLIST')

    page = _data(list_applicants(_event(['ADMINISTRATOR'], {'tourId': TOUR}, query={'limit': '2'}), None))
    assert [item['preRegistrationId'] for item in page['items']] == ['P1', 'P2']
    assert page['statusCounts'] == {'PRE_REGISTERED': 2, 'WAIT_LISTED': 1}
    assert page['items'][0]['missingPersonalCode'] is False
    assert page['items'][1]['missingPersonalCode'] is True
    rest = _data(list_applicants(_event(['ADMINISTRATOR'], {'tourId': TOUR},
                                        query={'limit': '2', 'nextToken': page['nextToken']}), None))
    assert [item['preRegistrationId'] for item in rest['items']] == ['P3']
    assert rest['nextToken'] is None

    filtered = _data(list_applicants(_event(['ADMINISTRATOR'], {'tourId': TOUR},
                                            query={'status': 'WAIT_LISTED'}), None))
    assert [item['preRegistrationId'] for item in filtered['items']] == ['P2']
    searched = _data(list_applicants(_event(['ADMINISTRATOR'], {'tourId': TOUR},
                                            query={'search': 'chen'}), None))
    assert [item['preRegistrationId'] for item in searched['items']] == ['P3']

    denied = list_applicants(_event(['HOTEL_STAFF'], {'tourId': TOUR}), None)
    assert denied['statusCode'] == 403

    one = _data(get_applicant(_event(['SUPER_USER'], {'tourId': TOUR, 'preRegistrationId': 'P2'}), None))
    assert one['status'] == 'WAIT_LISTED' and len(one['statusHistory']) == 2
    missing = get_applicant(_event(['SUPER_USER'], {'tourId': TOUR, 'preRegistrationId': 'P99'}), None)
    assert missing['statusCode'] == 404

    mine = _data(my_application(_event(['RIDER'], {'tourId': TOUR}, sub='sub-b'), None))
    assert mine['preRegistrationId'] == 'P2'
    assert all('by' not in entry for entry in mine['statusHistory'])
    none = my_application(_event(['RIDER'], {'tourId': TOUR}, sub='sub-d'), None)
    assert none['statusCode'] == 404 and _error(none) == 'APPLICATION_NOT_FOUND'


def test_registration_open_list(registration):
    from list_registration_open import lambda_handler as registration_open
    data = _data(registration_open(_event(['RIDER'], {}), None))
    assert data['tours'] == []
    _setup_event()
    data = _data(registration_open(_event(['RIDER'], {}), None))
    assert [tour['tourId'] for tour in data['tours']] == [TOUR]
    assert data['tours'][0]['registrationEventId'] == EVENT
