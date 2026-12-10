"""Configurable pre-registration and Rider ID sequences (AppConfig ID_SEQUENCE)."""

import json
import os
import sys

import boto3
import pytest
from moto import mock_aws

sys.path.insert(0, 'src/layers/common')
sys.path.insert(0, 'src/functions/config')

TOUR = 'TOT-2027'


@pytest.fixture
def sequences(monkeypatch):
    for key, value in {
        'AWS_ACCESS_KEY_ID': 'testing', 'AWS_SECRET_ACCESS_KEY': 'testing',
        'AWS_DEFAULT_REGION': 'us-east-1', 'STACK_NAME': 'test-stack',
        'TOUR_MASTER_TABLE': 'test-tour-master', 'APP_CONFIG_TABLE': 'test-app-config',
    }.items():
        monkeypatch.setenv(key, value)
    with mock_aws():
        dynamodb = boto3.resource('dynamodb', region_name='us-east-1')
        dynamodb.create_table(
            TableName='test-tour-master',
            KeySchema=[{'AttributeName': 'tourId', 'KeyType': 'HASH'}],
            AttributeDefinitions=[{'AttributeName': 'tourId', 'AttributeType': 'S'}],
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
            TableName=f'test-stack-TourRider-{TOUR}',
            KeySchema=[{'AttributeName': 'riderId', 'KeyType': 'HASH'}],
            AttributeDefinitions=[{'AttributeName': 'riderId', 'AttributeType': 'S'}],
            BillingMode='PAY_PER_REQUEST',
        )
        dynamodb.Table('test-tour-master').put_item(Item={'tourId': TOUR, 'status': 'PLANNING'})

        import dynamodb_utils
        monkeypatch.setattr(dynamodb_utils, 'TABLES', {})
        monkeypatch.setattr(dynamodb_utils, 'dynamodb', dynamodb)
        yield dynamodb


def _put_config(dynamodb, config_id, config):
    dynamodb.Table('test-app-config').put_item(Item={
        'configType': 'ID_SEQUENCE', 'configId': config_id, 'enabled': True,
        'version': 1, 'config': config,
    })


def _admin_put(config_id, config, version=0):
    from put_admin_config import lambda_handler
    event = {
        'requestContext': {'http': {'method': 'PUT'}, 'authorizer': {'jwt': {'claims': {
            'sub': 'admin', 'cognito:groups': 'ADMINISTRATOR'}}}},
        'pathParameters': {'configType': 'ID_SEQUENCE', 'configId': config_id},
        'rawPath': f'/v1/admin/config/ID_SEQUENCE/{config_id}',
        'body': json.dumps({'version': version, 'enabled': True, 'config': config}),
    }
    return lambda_handler(event, None)


def test_built_in_default_when_nothing_is_configured(sequences):
    import id_sequence
    assert id_sequence.next_id(TOUR, 'PRE_REGISTRATION') == 'P1'
    assert id_sequence.next_id(TOUR, 'PRE_REGISTRATION') == 'P2'
    assert id_sequence.next_id(TOUR, 'RIDER') == 'R1'


def test_tour_override_with_padding_is_locked_on_first_issue(sequences):
    import id_sequence
    _put_config(sequences, 'DEFAULT', {
        'PRE_REGISTRATION': {'prefix': 'P', 'startAt': 1, 'maxValue': 999, 'padLength': 0},
        'RIDER': {'prefix': 'R', 'startAt': 1, 'maxValue': 999, 'padLength': 0},
    })
    _put_config(sequences, f'TOUR#{TOUR}', {
        'RIDER': {'prefix': 'TT', 'startAt': 100, 'maxValue': 999, 'padLength': 4},
    })
    assert id_sequence.next_id(TOUR, 'RIDER') == 'TT0100'
    assert id_sequence.next_id(TOUR, 'PRE_REGISTRATION') == 'P1'

    # Later DEFAULT changes no longer affect the locked tour.
    _put_config(sequences, 'DEFAULT', {
        'PRE_REGISTRATION': {'prefix': 'Q', 'startAt': 1, 'maxValue': 999, 'padLength': 0},
        'RIDER': {'prefix': 'R', 'startAt': 1, 'maxValue': 999, 'padLength': 0},
    })
    assert id_sequence.next_id(TOUR, 'PRE_REGISTRATION') == 'P2'
    tour = sequences.Table('test-tour-master').get_item(Key={'tourId': TOUR})['Item']
    assert id_sequence.tour_sequence_summary(tour)['idSequenceLocked'] is True


def test_exhausted_sequence_rolls_back(sequences):
    import id_sequence
    _put_config(sequences, f'TOUR#{TOUR}', {
        'PRE_REGISTRATION': {'prefix': 'P', 'startAt': 1, 'maxValue': 2, 'padLength': 0},
    })
    assert id_sequence.next_id(TOUR, 'PRE_REGISTRATION') == 'P1'
    assert id_sequence.next_id(TOUR, 'PRE_REGISTRATION') == 'P2'
    with pytest.raises(id_sequence.IdSequenceError) as exc:
        id_sequence.next_id(TOUR, 'PRE_REGISTRATION')
    assert exc.value.code == 'ID_SEQUENCE_EXHAUSTED'
    tour = sequences.Table('test-tour-master').get_item(Key={'tourId': TOUR})['Item']
    assert int(tour['preRegistrationSeq']) == 2


def test_rider_sequence_starts_after_existing_riders_and_skips_taken(sequences):
    import id_sequence
    riders = sequences.Table(f'test-stack-TourRider-{TOUR}')
    riders.put_item(Item={'riderId': 'R7', 'profileId': 'X'})
    riders.put_item(Item={'riderId': 'R9', 'profileId': 'Y'})

    def taken(candidate):
        return 'Item' in riders.get_item(Key={'riderId': candidate})

    assert id_sequence.next_free_id(TOUR, 'RIDER', taken) == 'R10'
    riders.put_item(Item={'riderId': 'R11', 'profileId': 'Z'})
    assert id_sequence.next_free_id(TOUR, 'RIDER', taken) == 'R12'


def test_manual_id_must_match_format(sequences):
    import id_sequence
    kind = {'prefix': 'R', 'startAt': 1, 'maxValue': 999, 'padLength': 3}
    assert id_sequence.validate_manual_id(kind, 'R007') == 7
    for value in ('R7', 'R1000', 'P007', 'R000', None):
        with pytest.raises(id_sequence.IdSequenceError):
            id_sequence.validate_manual_id(kind, value)


def test_admin_config_validation_and_lock(sequences):
    import id_sequence
    same_prefix = _admin_put('DEFAULT', {
        'PRE_REGISTRATION': {'prefix': 'R', 'startAt': 1, 'maxValue': 999, 'padLength': 0},
        'RIDER': {'prefix': 'R', 'startAt': 1, 'maxValue': 999, 'padLength': 0},
    })
    assert same_prefix['statusCode'] == 400
    missing_kind = _admin_put('DEFAULT', {
        'RIDER': {'prefix': 'R', 'startAt': 1, 'maxValue': 999, 'padLength': 0},
    })
    assert missing_kind['statusCode'] == 400
    bad_prefix = _admin_put(f'TOUR#{TOUR}', {
        'RIDER': {'prefix': 'r1', 'startAt': 1, 'maxValue': 999, 'padLength': 0},
    })
    assert bad_prefix['statusCode'] == 400
    unknown_tour = _admin_put('TOUR#NOPE', {
        'RIDER': {'prefix': 'T', 'startAt': 1, 'maxValue': 999, 'padLength': 0},
    })
    assert unknown_tour['statusCode'] == 404

    created = _admin_put(f'TOUR#{TOUR}', {
        'RIDER': {'prefix': 'T', 'startAt': 1, 'maxValue': 99, 'padLength': 2},
    })
    assert created['statusCode'] in (200, 201), created['body']

    id_sequence.next_id(TOUR, 'RIDER')
    locked = _admin_put(f'TOUR#{TOUR}', {
        'RIDER': {'prefix': 'U', 'startAt': 1, 'maxValue': 99, 'padLength': 2},
    }, version=1)
    assert locked['statusCode'] == 409
    assert json.loads(locked['body'])['error']['code'] == 'ID_SEQUENCE_LOCKED'
