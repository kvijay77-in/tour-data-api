"""SINGLE events: one occurrence on the event dates, and what locks the start date."""

# pylint: disable=redefined-outer-name,unused-import,unused-argument
import json

import pytest

from tests.test_event_engine_payments import (
    ADMIN,
    TOUR,
    _create,
    _data,
    _error,
    _event,
    _table,
    _update,
    engine,
)

EVENT = 'EVT-DAY'
OCCURRENCE = f'{EVENT}#SINGLE#1'
DESK = [{'activityId': 'ACT-001', 'name': 'Desk', 'sequenceNo': 0}]


def _new_event(**extra):
    response = _create(DESK, EVENT, eventType='SINGLE', **extra)
    assert response['statusCode'] == 201, response['body']


def _path(occurrence_id=None):
    path = {'tourId': TOUR, 'eventId': EVENT}
    if occurrence_id:
        path['occurrenceId'] = occurrence_id
    return path


def _occurrence(seq=1, start='2026-03-01', end='2026-04-30'):
    from create_occurrence import lambda_handler
    body = {'startDate': start, 'endDate': end, 'seq': seq}
    return lambda_handler(_event(ADMIN, _path(), 'POST', body), None)


def _cancel(occurrence_id=OCCURRENCE):
    from cancel_occurrence import lambda_handler
    return lambda_handler(_event(ADMIN, _path(occurrence_id), 'POST', {}), None)


def _stored(engine, date_seq='SINGLE#1'):
    return _table(engine, 'EventOccurrence').get_item(
        Key={'eventId': EVENT, 'dateSeq': date_seq})['Item']


def _log(engine, record_id='R1#ACT-001#x', **extra):
    _table(engine, 'EventActivityLogs').put_item(Item={
        'occurrenceId': OCCURRENCE, 'recordId': record_id, 'eventId': EVENT,
        'activityId': 'ACT-001', 'riderId': 'R1', **extra})


def test_one_occurrence_with_a_dateless_id(engine):
    _new_event()
    assert _error(_occurrence(end='2026-04-01')) == (400, 'VALIDATION_ERROR')

    assert _data(_occurrence())['occurrenceId'] == OCCURRENCE

    for response in (_occurrence(), _occurrence(seq=2), _occurrence(end='2026-04-01')):
        assert _error(response) == (409, 'SINGLE_OCCURRENCE_EXISTS')
    assert _cancel()['statusCode'] == 200
    assert _data(_occurrence(seq=2))['occurrenceId'] == f'{EVENT}#SINGLE#2'


def test_new_dates_move_the_occurrence_and_drop_overrides_that_no_longer_fit(engine):
    _new_event()
    _occurrence()
    _table(engine, 'EventOccurrence').update_item(
        Key={'eventId': EVENT, 'dateSeq': 'SINGLE#1'},
        UpdateExpression='SET activityOverrides = :overrides',
        ExpressionAttributeValues={':overrides': [
            {'activityId': 'ACT-001', 'opensOn': '2026-03-02', 'closesOn': '2026-03-30'}]})

    response = _update({'startDate': '2026-03-05', 'endDate': '2026-05-05'}, EVENT)

    assert response['statusCode'] == 200, response['body']
    moved = _stored(engine)
    assert (moved['occurrenceId'], moved['startDate'], moved['date'], moved['endDate']) == (
        OCCURRENCE, '2026-03-05', '2026-03-05', '2026-05-05')
    assert moved['activityOverrides'] == [{'activityId': 'ACT-001', 'closesOn': '2026-03-30'}]


@pytest.mark.parametrize('entry', [{}, {'outcome': 'PAYMENT_PENDING'}])
def test_an_activity_entry_locks_the_start_date_only(engine, entry):
    _new_event()
    _occurrence()
    _log(engine, **entry)

    assert _error(_update({'startDate': '2026-03-05'}, EVENT)) == (409, 'START_DATE_LOCKED')
    assert _stored(engine)['startDate'] == '2026-03-01'

    response = _update({'endDate': '2026-05-05'}, EVENT)
    assert response['statusCode'] == 200, response['body']
    assert _stored(engine)['endDate'] == '2026-05-05'


def test_a_cancelled_entry_does_not_lock_the_start_date(engine):
    _new_event()
    _occurrence()
    _log(engine, cancelledAt='2026-03-02T00:00:00Z')

    assert _update({'startDate': '2026-03-05'}, EVENT)['statusCode'] == 200


def test_a_registration_on_a_cancelled_occurrence_locks_the_start_date(engine):
    _new_event(registrationEnabled=True)
    _occurrence()
    _table(engine, 'EventRegistration').put_item(
        Item={'occurrenceId': OCCURRENCE, 'riderId': 'R1'})
    _cancel()

    assert _error(_update({'startDate': '2026-03-05'}, EVENT)) == (409, 'START_DATE_LOCKED')


def test_update_occurrence_cannot_leave_the_event_dates(engine):
    from update_occurrence import lambda_handler
    _new_event()
    _occurrence()

    response = lambda_handler(
        _event(ADMIN, _path(OCCURRENCE), 'PUT', {'endDate': '2026-04-01'}), None)

    assert _error(response) == (400, 'VALIDATION_ERROR')


def test_repeating_to_single(engine):
    response = _create(DESK, EVENT, eventType='REPEATING')
    assert response['statusCode'] == 201, response['body']
    for seq in (1, 2):
        assert _occurrence(seq=seq, end='2026-03-01')['statusCode'] == 201
    to_single = {'eventType': 'SINGLE'}

    assert _error(_update(to_single, EVENT)) == (409, 'EVENT_TYPE_LOCKED')
    _cancel(f'{EVENT}#2026-03-01#2')
    # One dated occurrence is left: its ID would go stale when the dates move.
    assert _error(_update(to_single, EVENT)) == (409, 'EVENT_TYPE_LOCKED')
    _cancel(f'{EVENT}#2026-03-01#1')
    assert _update(to_single, EVENT)['statusCode'] == 200


def test_pending_payments_are_listed_for_payment_viewers_only(engine):
    from get_event_dashboard import lambda_handler
    _new_event()
    _occurrence()
    _log(engine, outcome='PAYMENT_PENDING', paymentOrderId='ord_1')
    path = _path(OCCURRENCE)

    seen = _data(lambda_handler(_event(ADMIN, path), None))
    hidden = json.loads(lambda_handler(_event(['PS_1_USER'], path), None)['body'])['data']

    assert [item['paymentOrderId'] for item in seen['paymentPending']] == ['ord_1']
    assert 'paymentPending' not in hidden
    for data in (seen, hidden):
        assert data['records'] == [] and data['cancelled'] == []
        assert data['summary']['completedCount'] == 0
