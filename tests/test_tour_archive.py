"""Tests for stopping and resuming a tour archive when an S3 export fails."""

import importlib.util
import json
import sys

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

sys.path.insert(0, 'src/layers/common')

TOUR_TABLE = 'test-tour-master-archive'
BUCKET = 'test-archive-bucket'
TOUR_ID = 'T-1'


def _table_name(table_type):
    return f'test-stack-{table_type}-{TOUR_ID}'


@pytest.fixture
def archive(monkeypatch):
    with mock_aws():
        monkeypatch.setenv('AWS_DEFAULT_REGION', 'us-east-1')
        monkeypatch.setenv('TOUR_MASTER_TABLE', TOUR_TABLE)
        monkeypatch.setenv('STACK_NAME', 'test-stack')
        monkeypatch.setenv('PHOTOS_BUCKET', BUCKET)

        dynamodb = boto3.resource('dynamodb')
        tours = dynamodb.create_table(
            TableName=TOUR_TABLE,
            KeySchema=[{'AttributeName': 'tourId', 'KeyType': 'HASH'}],
            AttributeDefinitions=[{'AttributeName': 'tourId', 'AttributeType': 'S'}],
            BillingMode='PAY_PER_REQUEST',
        )
        tours.put_item(Item={'tourId': TOUR_ID, 'status': 'COMPLETED'})

        # Only some of the tour tables exist; missing ones must not block archiving.
        for table_type in ('TourRider', 'Ride', 'CheckIn'):
            table = dynamodb.create_table(
                TableName=_table_name(table_type),
                KeySchema=[{'AttributeName': 'id', 'KeyType': 'HASH'}],
                AttributeDefinitions=[{'AttributeName': 'id', 'AttributeType': 'S'}],
                BillingMode='PAY_PER_REQUEST',
            )
            table.put_item(Item={'id': table_type})
        boto3.client('s3').create_bucket(Bucket=BUCKET)

        import dynamodb_utils
        monkeypatch.setattr(dynamodb_utils, 'TABLES', {})
        monkeypatch.setattr(dynamodb_utils, 'dynamodb', dynamodb)

        spec = importlib.util.spec_from_file_location(
            'archive_tour_under_test', 'src/functions/tours/archive_tour.py'
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        yield module, tours


def _run(module):
    event = {
        'requestContext': {'authorizer': {'jwt': {'claims': {
            'sub': 'user-001', 'cognito:groups': 'ADMINISTRATOR',
        }}}},
        'pathParameters': {'tourId': TOUR_ID},
    }
    response = module.lambda_handler(event, None)
    return response['statusCode'], json.loads(response['body'])


def _existing_tables():
    return set(boto3.client('dynamodb').list_tables()['TableNames'])


def _tour(tours):
    return tours.get_item(Key={'tourId': TOUR_ID})['Item']


def test_failed_export_stops_and_rerun_continues(archive, monkeypatch):
    module, tours = archive
    put_object = module.s3_client.put_object

    def fail_on_ride(**kwargs):
        if kwargs['Key'].endswith('/Ride.json'):
            raise ClientError({'Error': {'Code': 'AccessDenied'}}, 'PutObject')
        return put_object(**kwargs)

    monkeypatch.setattr(module.s3_client, 'put_object', fail_on_ride)
    status, body = _run(module)

    assert status == 500
    assert body['error']['code'] == 'ARCHIVE_EXPORT_FAILED'
    assert body['error']['details'] == {'failedTable': 'Ride', 'deletedTables': 1}
    assert _table_name('TourRider') not in _existing_tables()
    assert {_table_name('Ride'), _table_name('CheckIn')} <= _existing_tables()
    assert _tour(tours)['status'] == 'COMPLETED'
    assert set(_tour(tours)['archiveExportKeys']) == {'TourRider'}

    monkeypatch.setattr(module.s3_client, 'put_object', put_object)
    status, body = _run(module)

    assert status == 200, body
    assert body['data']['exportedTables'] == ['TourRider', 'Ride', 'CheckIn']
    assert _existing_tables() == {TOUR_TABLE}
    assert _tour(tours)['status'] == 'ARCHIVED'
    assert set(_tour(tours)['archiveExportKeys']) == {'TourRider', 'Ride', 'CheckIn'}
    exported = boto3.client('s3').get_object(
        Bucket=BUCKET, Key=f'archives/{TOUR_ID}/TourRider.json'
    )['Body'].read()
    assert json.loads(exported) == [{'id': {'S': 'TourRider'}}]


def test_missing_bucket_setting_deletes_nothing(archive, monkeypatch):
    module, tours = archive
    monkeypatch.delenv('PHOTOS_BUCKET')

    status, body = _run(module)

    assert status == 500
    assert body['error']['code'] == 'ARCHIVE_EXPORT_FAILED'
    assert len(_existing_tables()) == 4
    assert _tour(tours)['status'] == 'COMPLETED'
