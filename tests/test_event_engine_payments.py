"""Payment activities in the Event Engine (common layer, payment data only)."""

import json
import sys

import boto3
import pytest
from moto import mock_aws

sys.path.insert(0, 'src/layers/common')
sys.path.insert(0, 'src/functions/events')

TOUR = 'TOT-2027'
TODAY = '2026-03-10'
STAMP = f'{TODAY}T09:00:00Z'
JOIN = 'EVT-JOIN'
GALA = 'EVT-GALA'
ADMIN = ['ADMINISTRATOR']
TOUR_TABLES = ('Event', 'EventOccurrence', 'EventActivityLogs', 'EventRegistration',
               'TourRider', 'TourApplicant', 'RoomAllocation')


def _payment(amount=2500000, description='Tour fee', **extra):
    return {'enabled': True, 'amountPaise': amount, 'description': description, **extra}


JOIN_ACTIVITIES = [
    {'activityId': 'ACT-001', 'name': 'Pre-register', 'sequenceNo': 0,
     'effect': 'CREATE_PARTICIPANT', 'selfServiceAllowed': True},
    {'activityId': 'ACT-002', 'name': 'Confirm', 'sequenceNo': 1, 'effect': 'SET_STATUS',
     'eligibleStatuses': ['PRE_REGISTERED'],
     'decisionOptions': [{'value': 'ACCEPT', 'label': 'Accept', 'targetStatus': 'CONFIRMED'}]},
    {'activityId': 'ACT-003', 'name': 'Tour fee', 'sequenceNo': 2,
     'eligibleStatuses': ['CONFIRMED'],
     'payment': _payment(onSuccessStatus='TOUR_FEE_PAID')},
    {'activityId': 'ACT-004', 'name': 'Single room', 'sequenceNo': 3, 'allowOptOut': True,
     'eligibleStatuses': ['TOUR_FEE_PAID'], 'effect': 'CAPTURE_INPUT',
     'inputFields': [{'key': 'notes', 'label': 'Notes', 'type': 'TEXT'}],
     'payment': _payment(500000, 'Single room')},
    {'activityId': 'ACT-005', 'name': 'Briefing', 'sequenceNo': 4, 'selfServiceAllowed': True},
]
GALA_ACTIVITIES = [
    {'activityId': 'ACT-001', 'name': 'Gala dinner', 'sequenceNo': 0, 'allowOptOut': True,
     'payment': _payment(150000, 'Gala dinner')},
]


def _event(groups, path, method='GET', body=None, sub='admin-1'):
    return {
        'version': '2.0',
        'requestContext': {
            'http': {'method': method},
            'authorizer': {'jwt': {'claims': {'sub': sub, 'cognito:groups': ','.join(groups)}}},
        },
        'pathParameters': path,
        'queryStringParameters': None,
        'headers': {},
        'body': json.dumps(body) if body is not None else None,
    }


def _data(response):
    return json.loads(response['body']).get('data')


def _error(response):
    return response['statusCode'], json.loads(response['body'])['error']['code']


def _occurrence_path(event_id):
    return {'tourId': TOUR, 'eventId': event_id,
            'occurrenceId': f'{event_id}#2026-03-01#1'}


def _simple_table(dynamodb, name, hash_key, range_key=None):
    keys = [(hash_key, 'HASH')] + ([(range_key, 'RANGE')] if range_key else [])
    dynamodb.create_table(
        TableName=name,
        KeySchema=[{'AttributeName': key, 'KeyType': kind} for key, kind in keys],
        AttributeDefinitions=[{'AttributeName': key, 'AttributeType': 'S'} for key, _ in keys],
        BillingMode='PAY_PER_REQUEST',
    )


@pytest.fixture
def engine(monkeypatch):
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
        _simple_table(dynamodb, 'test-tour-master', 'tourId')
        _simple_table(dynamodb, 'test-app-config', 'configType', 'configId')
        _simple_table(dynamodb, 'test-rider-profile', 'profileId')
        _simple_table(dynamodb, 'test-rider-tours', 'profileId', 'tourId')
        _simple_table(dynamodb, 'test-rider-cognito-user', 'cognitoUserName')

        import applicant_events
        import dynamodb_utils
        import event_engine
        import tour_provisioning
        monkeypatch.setattr(dynamodb_utils, 'TABLES', {})
        monkeypatch.setattr(dynamodb_utils, 'dynamodb', dynamodb)
        for table_type in TOUR_TABLES:
            tour_provisioning.create_tour_table(client, table_type, TOUR)

        dynamodb.Table('test-tour-master').put_item(Item={
            'tourId': TOUR, 'name': 'Tour of Test', 'status': 'OPEN',
            'provisionedAt': '2026-01-01T00:00:00Z',
        })
        for profile_id, sub in (('PA', 'sub-a'), ('PB', 'sub-b')):
            dynamodb.Table('test-rider-profile').put_item(
                Item={'profileId': profile_id, 'name': profile_id})
            dynamodb.Table('test-rider-cognito-user').put_item(
                Item={'cognitoUserName': sub, 'profileId': profile_id})
        dynamodb.Table(f'test-stack-TourRider-{TOUR}').put_item(
            Item={'riderId': 'R1', 'profileId': 'PB', 'status': 'REGISTERED'})

        monkeypatch.setattr(event_engine, 'utc_today_iso', lambda: TODAY)
        sent = []
        for module in (event_engine, applicant_events):
            monkeypatch.setattr(
                module, 'notify',
                lambda rule_id=None, **kwargs: sent.append(rule_id))
        yield {'dynamodb': dynamodb, 'notifications': sent}


def _create(activities, event_id=JOIN, **extra):
    from create_event import lambda_handler
    body = {
        'eventId': event_id, 'eventName': 'Event', 'eventType': 'REPEATING', 'location': 'X',
        'startDate': '2026-03-01', 'endDate': '2026-04-30', 'sequenceEnforced': False,
        'defaultAllowedTypeCodes': [], 'activities': activities,
        'selfServiceAllowed': True, **extra,
    }
    return lambda_handler(_event(ADMIN, {'tourId': TOUR}, 'POST', body), None)


def _update(body, event_id=JOIN):
    from update_event import lambda_handler
    path = {'tourId': TOUR, 'eventId': event_id}
    return lambda_handler(_event(ADMIN, path, 'PUT', body), None)


def _start(event_id):
    from create_occurrence import lambda_handler as create_occurrence
    from start_occurrence import lambda_handler as start_occurrence
    path = {'tourId': TOUR, 'eventId': event_id}
    body = {'startDate': '2026-03-01', 'endDate': '2026-03-31', 'seq': 1}
    response = create_occurrence(_event(ADMIN, path, 'POST', body), None)
    assert response['statusCode'] == 201, response['body']
    response = start_occurrence(_event(ADMIN, _occurrence_path(event_id), 'POST', {}), None)
    assert response['statusCode'] == 200, response['body']


def _setup_join(activities=None):
    response = _create(activities or JOIN_ACTIVITIES, participantScope='APPLICANT')
    assert response['statusCode'] == 201, response['body']
    _start(JOIN)


def _setup_gala(**extra):
    response = _create(GALA_ACTIVITIES, GALA, **extra)
    assert response['statusCode'] == 201, response['body']
    _start(GALA)


def _self(event_id, sub, activity_id, **extra):
    from create_self_record import lambda_handler
    body = {'activityId': activity_id, 'timestamp': STAMP, **extra}
    return lambda_handler(
        _event(['RIDER'], _occurrence_path(event_id), 'POST', body, sub=sub), None)


def _staff(event_id, activity_id, **body):
    from create_activity_record import lambda_handler
    body = {'activityId': activity_id, 'method': 'MANUAL', 'timestamp': STAMP, **body}
    return lambda_handler(
        _event(ADMIN, _occurrence_path(event_id), 'POST', body), None)


def _confirmed_applicant():
    """Pre-register profile PA and confirm them; returns the pre-registration ID."""
    participant_id = _data(_self(JOIN, 'sub-a', 'ACT-001'))['participantId']
    response = _staff(JOIN, 'ACT-002', participantId=participant_id, decision='ACCEPT')
    assert response['statusCode'] == 201, response['body']
    return participant_id


def _table(engine, table_type):
    return engine['dynamodb'].Table(f'test-stack-{table_type}-{TOUR}')


def _records(engine):
    return _table(engine, 'EventActivityLogs').scan()['Items']


def _definition(engine, event_id=JOIN):
    return _table(engine, 'Event').get_item(Key={'eventId': event_id})['Item']


def _lock(engine, activity_ids, event_id=JOIN):
    _table(engine, 'Event').update_item(
        Key={'eventId': event_id},
        UpdateExpression='SET paymentLockedActivityIds = :ids',
        ExpressionAttributeValues={':ids': activity_ids},
    )


def _order(participant_id, event_id=JOIN, activity_id='ACT-003'):
    return {'orderId': 'ord_1', 'participantId': participant_id, 'eventId': event_id,
            'occurrenceId': _occurrence_path(event_id)['occurrenceId'],
            'activityId': activity_id}


def _complete(participant_id, method='PAYMENT', late=False, **order):
    import dynamodb_utils
    import event_engine
    context, error = event_engine.load_payment_record_context(
        TOUR, _order(participant_id, **order))
    assert error is None
    completion = event_engine.build_payment_completion_items(
        TOUR, context, _order(participant_id, **order), method, 'GATEWAY', late)
    if completion.items:
        dynamodb_utils.transact_write(completion.items)
        completion.after_commit()
    return completion


# ---------------------------------------------------------------------------
# Definition rules
# ---------------------------------------------------------------------------


def _fee(**changes):
    return {'activityId': 'ACT-001', 'name': 'Fee', 'sequenceNo': 0,
            'eligibleStatuses': ['CONFIRMED'], 'payment': _payment(), **changes}


@pytest.mark.parametrize('payment', [
    _payment(99), _payment(100.5), _payment('100'), _payment(True), _payment(50000001),
    _payment(description=''), _payment(description='x' * 201),
    _payment(currency='USD'), {'amountPaise': 100, 'description': 'Fee'},
    {'enabled': True, 'description': 'Fee'}, {'enabled': True, 'amountPaise': 100},
    _payment(onSuccessStatus='REGISTERED'), _payment(onSuccessStatus='WITHDRAWN'),
    _payment(onSuccessStatus='CONFIRMED'), 'paid',
])
def test_invalid_payment_block(engine, payment):
    response = _create([_fee(payment=payment)], participantScope='APPLICANT')
    assert _error(response) == (400, 'VALIDATION_ERROR')


def test_on_success_status_needs_eligible_statuses_and_applicant_scope(engine):
    activity = _fee(payment=_payment(onSuccessStatus='TOUR_FEE_PAID'))
    activity.pop('eligibleStatuses')
    response = _create([activity], participantScope='APPLICANT')
    assert _error(response) == (400, 'VALIDATION_ERROR')
    assert _error(_create([activity], GALA)) == (400, 'VALIDATION_ERROR')


@pytest.mark.parametrize('changes', [
    {'effect': 'WITHDRAW_PARTICIPANT'},
    {'effect': 'ALLOCATE_RIDER_ID'},
    {'variantOptions': ['S', 'M']},
    {'effect': 'CAPTURE_INPUT',
     'inputFields': [{'key': 'size', 'label': 'Size', 'type': 'TEXT', 'required': True}]},
    {'effect': 'CAPTURE_INPUT',
     'inputFields': [{'key': 'size', 'label': 'Size', 'type': 'SELECT',
                      'options': [{'value': 'S', 'label': 'S', 'price': 100}]}]},
])
def test_payment_not_allowed_on_activity(engine, changes):
    response = _create([_fee(**changes)], participantScope='APPLICANT')
    assert _error(response) == (422, 'PAYMENT_NOT_ALLOWED_FOR_EFFECT')


def test_payment_implies_self_service(engine):
    response = _create([_fee(selfServiceAllowed=False)], participantScope='APPLICANT')
    assert _error(response) == (422, 'PAYMENT_REQUIRES_SELF_SERVICE')

    response = _create([_fee()], participantScope='APPLICANT')
    assert response['statusCode'] == 201, response['body']
    assert _data(response)['activities'][0]['selfServiceAllowed'] is True


def test_event_level_self_service_false_pauses_payment(engine):
    # The event flag defaults to false and, like any explicit false, pauses payment.
    _setup_gala(selfServiceAllowed=False)
    response = _check('ACT-001', GALA, 'PB', 'R1')[1]
    assert _error(response) == (403, 'SELF_SERVICE_NOT_ALLOWED')


def test_disabled_payment_does_not_restrict_the_activity(engine):
    activity = _fee(payment={'enabled': False}, variantOptions=['S'],
                    selfServiceAllowed=False)
    response = _create([activity], participantScope='APPLICANT')
    assert response['statusCode'] == 201, response['body']
    assert _data(response)['activities'][0]['selfServiceAllowed'] is False


def test_configured_maximum_applies_to_new_and_changed_amounts(engine):
    assert _create(GALA_ACTIVITIES, GALA)['statusCode'] == 201
    engine['dynamodb'].Table('test-app-config').put_item(Item={
        'configType': 'PAYMENT', 'configId': 'SETTINGS',
        'config': {'maxAmountPaise': 1000},
    })
    over = [dict(GALA_ACTIVITIES[0], payment=_payment(2000))]
    assert _error(_update({'activities': over}, GALA)) == (400, 'VALIDATION_ERROR')
    # The stored amount is already above the new maximum; renaming still works.
    renamed = [dict(GALA_ACTIVITIES[0], name='Dinner')]
    assert _update({'activities': renamed}, GALA)['statusCode'] == 200


def test_default_maximum_matches_the_seeded_setting():
    import event_payments
    from foundation.defaults import SETTINGS_DEFAULTS

    assert event_payments.DEFAULT_MAX_AMOUNT_PAISE == SETTINGS_DEFAULTS['maxAmountPaise']


# ---------------------------------------------------------------------------
# Lock and overrides
# ---------------------------------------------------------------------------


def test_locked_activity_keeps_its_payment(engine):
    assert _create(JOIN_ACTIVITIES, participantScope='APPLICANT')['statusCode'] == 201
    _lock(engine, ['ACT-003'])

    changed = [dict(item) for item in JOIN_ACTIVITIES]
    changed[2]['payment'] = _payment(100, onSuccessStatus='TOUR_FEE_PAID')
    assert _error(_update({'activities': changed})) == (409, 'PAYMENT_LOCKED')

    without = [item for item in JOIN_ACTIVITIES if item['activityId'] != 'ACT-003']
    response = _update({'activities': without})
    assert _error(response) == (409, 'PAYMENT_LOCKED')
    assert json.loads(response['body'])['error']['details']['activityIds'] == ['ACT-003']

    # Other activities, including their payments, and other fields stay editable.
    changed = [dict(item) for item in JOIN_ACTIVITIES]
    changed[3]['payment'] = _payment(600000, 'Single room')
    response = _update({'activities': changed, 'eventName': 'New name'})
    assert response['statusCode'] == 200, response['body']
    assert _definition(engine)['paymentLockedActivityIds'] == ['ACT-003']


def test_update_does_not_overwrite_a_concurrent_lock(engine, monkeypatch):
    import event_engine

    assert _create(GALA_ACTIVITIES, GALA)['statusCode'] == 201
    monkeypatch.setattr(event_engine, '_validate_notify_rule_ids',
                        lambda activities: _lock(engine, ['ACT-001'], GALA))
    changed = [dict(GALA_ACTIVITIES[0], payment=_payment(100))]

    assert _error(_update({'activities': changed}, GALA)) == (409, 'PAYMENT_LOCKED')
    stored = _definition(engine, GALA)
    assert stored['paymentLockedActivityIds'] == ['ACT-001']
    assert stored['activities'][0]['payment']['amountPaise'] == 150000


@pytest.mark.parametrize('field', ['payment', 'amountPaise', 'onSuccessStatus'])
def test_override_cannot_change_payment(engine, field):
    from update_activity_overrides import lambda_handler
    _setup_gala()
    response = lambda_handler(_event(ADMIN, _occurrence_path(GALA), 'PUT',
                                     {'activityId': 'ACT-001', field: 100}), None)
    assert _error(response) == (422, 'PAYMENT_NOT_OVERRIDABLE')


def test_override_false_pauses_a_payment_activity(engine):
    from update_activity_overrides import lambda_handler
    import event_engine
    _setup_gala()
    body = {'activityId': 'ACT-001', 'selfServiceAllowed': False}
    lambda_handler(_event(ADMIN, _occurrence_path(GALA), 'PUT', body), None)

    assert _error(_self(GALA, 'sub-b', 'ACT-001')) == (403, 'SELF_SERVICE_NOT_ALLOWED')
    _, error = event_engine.check_self_record_eligibility(
        TOUR, GALA, _occurrence_path(GALA)['occurrenceId'], 'ACT-001',
        {'profileId': 'PB', 'riderId': 'R1'})
    assert _error(error) == (403, 'SELF_SERVICE_NOT_ALLOWED')


# ---------------------------------------------------------------------------
# Record and cancel rules
# ---------------------------------------------------------------------------


def test_tour_rider_cannot_complete_without_paying(engine):
    _setup_gala()
    assert _error(_self(GALA, 'sub-b', 'ACT-001')) == (409, 'PAYMENT_REQUIRED')
    # Staff are blocked too, also outside the activity window.
    for stamp in (STAMP, '2026-05-01T09:00:00Z'):
        response = _staff(GALA, 'ACT-001', riderId='R1', typeCode='1', timestamp=stamp)
        assert _error(response) == (409, 'USE_OFFLINE_PAYMENT')
    assert not _records(engine)

    response = _self(GALA, 'sub-b', 'ACT-001', outcome='OPTED_OUT')
    assert response['statusCode'] == 201, response['body']


def test_applicant_cannot_complete_without_paying(engine):
    _setup_join()
    participant_id = _confirmed_applicant()
    assert _error(_self(JOIN, 'sub-a', 'ACT-003')) == (409, 'PAYMENT_REQUIRED')
    response = _staff(JOIN, 'ACT-003', participantId=participant_id)
    assert _error(response) == (409, 'USE_OFFLINE_PAYMENT')


def test_payment_records_cannot_be_cancelled(engine):
    from cancel_activity_record import lambda_handler as staff_cancel
    from cancel_self_record import lambda_handler as rider_cancel
    _setup_gala()
    record = _complete('R1', event_id=GALA, activity_id='ACT-001').record
    path = {**_occurrence_path(GALA), 'recordId': record['recordId']}

    response = staff_cancel(_event(ADMIN, path, 'POST', {}), None)
    assert _error(response) == (409, 'PAYMENT_RECORD_NOT_CANCELLABLE')
    response = rider_cancel(_event(['RIDER'], path, 'POST', {}, sub='sub-b'), None)
    assert _error(response) == (409, 'PAYMENT_RECORD_NOT_CANCELLABLE')


def test_bootstrap_adds_the_payment_of_payment_activities(engine):
    from get_bootstrap import lambda_handler
    _setup_join()
    response = lambda_handler(_event(ADMIN, {'tourId': TOUR}), None)
    states = {
        item['activityId']: item
        for item in _data(response)['activeOccurrences'][0]['activitySelfService']
    }
    assert states['ACT-003']['payment'] == {'amountPaise': 2500000, 'description': 'Tour fee'}
    assert 'payment' not in states['ACT-005']


# ---------------------------------------------------------------------------
# Eligibility dry run
# ---------------------------------------------------------------------------


def _check(activity_id, event_id=JOIN, profile_id='PA', rider_id=None):
    import event_engine
    return event_engine.check_self_record_eligibility(
        TOUR, event_id, _occurrence_path(event_id)['occurrenceId'], activity_id,
        {'profileId': profile_id, 'riderId': rider_id})


def test_eligibility_check_writes_nothing(engine):
    _setup_join()
    participant_id = _confirmed_applicant()
    before = {name: _table(engine, name).scan()['Items'] for name in TOUR_TABLES}

    context, error = _check('ACT-003')

    assert error is None
    assert (context.participant_id, context.participant_type) == (participant_id, 'APPLICANT')
    assert {name: _table(engine, name).scan()['Items'] for name in TOUR_TABLES} == before


def test_eligibility_errors_match_the_self_record_errors(engine):
    _setup_join()
    assert _error(_check('ACT-003')[1]) == (404, 'APPLICATION_NOT_FOUND')
    participant_id = _confirmed_applicant()
    assert _error(_check('ACT-004')[1]) == (403, 'PARTICIPANT_STATUS_NOT_ELIGIBLE')
    assert _error(_check('ACT-099')[1]) == (404, 'ACTIVITY_NOT_FOUND')

    _complete(participant_id)
    assert _error(_check('ACT-003')[1]) == (403, 'PARTICIPANT_STATUS_NOT_ELIGIBLE')
    assert _check('ACT-004')[1] is None


@pytest.mark.parametrize('outcome', ['OPTED_OUT', 'PAID'])
def test_payment_activity_is_payable_once(engine, outcome):
    """CAPTURE_INPUT is normally repeatable; with payment it is not."""
    _setup_join()
    participant_id = _confirmed_applicant()
    _complete(participant_id)
    if outcome == 'PAID':
        _complete(participant_id, activity_id='ACT-004')
    else:
        assert _self(JOIN, 'sub-a', 'ACT-004', outcome=outcome)['statusCode'] == 201

    assert _error(_check('ACT-004')[1]) == (409, 'DUPLICATE_ACTIVITY_RECORD')


def test_tour_rider_eligibility(engine):
    _setup_gala()
    context, error = _check('ACT-001', GALA, 'PB', 'R1')
    assert error is None
    assert context.participant_id == 'R1'
    assert _error(_check('ACT-001', GALA, 'PB')[1]) == (403, 'RIDER_NOT_IN_TOUR')

    _table(engine, 'TourRider').put_item(
        Item={'riderId': 'R1', 'profileId': 'PB', 'status': 'EXITED'})
    assert _error(_check('ACT-001', GALA, 'PB', 'R1')[1]) == (403, 'RIDER_NOT_IN_TOUR')


def test_eligibility_needs_event_registration(engine):
    _setup_gala(registrationEnabled=True)
    response = _check('ACT-001', GALA, 'PB', 'R1')[1]
    assert _error(response) == (403, 'RIDER_NOT_REGISTERED_FOR_EVENT')


def test_eligibility_checks_the_window(engine, monkeypatch):
    import event_engine
    _setup_gala()
    monkeypatch.setattr(event_engine, 'utc_today_iso', lambda: '2026-05-01')
    assert _error(_check('ACT-001', GALA, 'PB', 'R1')[1]) == (409, 'ACTIVITY_WINDOW_CLOSED')


# ---------------------------------------------------------------------------
# Completion items
# ---------------------------------------------------------------------------


def _applicant_item(engine, participant_id):
    return _table(engine, 'TourApplicant').get_item(
        Key={'preRegistrationId': participant_id})['Item']


def test_applicant_completion_records_and_moves_the_status(engine):
    _setup_join()
    participant_id = _confirmed_applicant()
    engine['notifications'].clear()

    completion = _complete(participant_id)

    assert not completion.status_not_applied
    assert len(completion.items) == 3
    record = completion.record
    assert (record['method'], record['paymentOrderId'], record['riderId']) == (
        'PAYMENT', 'ord_1', participant_id)
    assert (record['statusBefore'], record['statusAfter']) == ('CONFIRMED', 'TOUR_FEE_PAID')
    assert 'lateCompletion' not in record
    assert _applicant_item(engine, participant_id)['status'] == 'TOUR_FEE_PAID'
    mirror = engine['dynamodb'].Table('test-rider-tours').get_item(
        Key={'profileId': 'PA', 'tourId': TOUR})['Item']
    assert mirror['status'] == 'TOUR_FEE_PAID'
    assert engine['notifications'] == ['REGISTRATION_STATUS_CHANGED']


def test_completion_keeps_the_status_when_the_transition_is_not_allowed(engine):
    _setup_join()
    participant_id = _confirmed_applicant()
    _table(engine, 'TourApplicant').update_item(
        Key={'preRegistrationId': participant_id},
        UpdateExpression='SET #status = :status',
        ExpressionAttributeNames={'#status': 'status'},
        ExpressionAttributeValues={':status': 'WITHDRAWN'},
    )
    engine['notifications'].clear()

    completion = _complete(participant_id, late=True)

    assert completion.status_not_applied
    assert len(completion.items) == 1
    assert completion.record['lateCompletion'] is True
    assert 'statusAfter' not in completion.record
    assert _applicant_item(engine, participant_id)['status'] == 'WITHDRAWN'
    assert not engine['notifications']


def test_completion_does_not_write_a_second_record(engine):
    _setup_gala()
    first = _complete('R1', event_id=GALA, activity_id='ACT-001')
    second = _complete('R1', event_id=GALA, activity_id='ACT-001')

    assert second.items == []
    assert second.existing_record['recordId'] == first.record['recordId']
    assert len(_records(engine)) == 1


def test_offline_completion_of_a_tour_rider_and_progress(engine):
    from get_rider_progress import lambda_handler
    _setup_gala(notificationConfig={'completionNotifyEnabled': True,
                                    'completionRuleId': 'EVENT_COMPLETED_BY_RIDER'})
    engine['notifications'].clear()

    completion = _complete('R1', method='MANUAL', late=True,
                           event_id=GALA, activity_id='ACT-001')

    assert completion.record['method'] == 'MANUAL'
    assert completion.record['participantType'] == 'TOUR_RIDER'
    assert engine['notifications'] == ['EVENT_COMPLETED_BY_RIDER']
    response = lambda_handler(_event(ADMIN, {'tourId': TOUR, 'riderId': 'R1'}), None)
    item = _data(response)['items'][0]
    assert (item['paymentOrderId'], item['lateCompletion']) == ('ord_1', True)


def test_completion_rejects_other_methods(engine):
    import event_engine
    _setup_gala()
    context, _ = event_engine.load_payment_record_context(
        TOUR, _order('R1', GALA, 'ACT-001'))
    with pytest.raises(ValueError):
        event_engine.build_payment_completion_items(
            TOUR, context, _order('R1', GALA, 'ACT-001'), 'SELF_SERVICE', 'x', False)
