"""Tests of the tour archive: resuming after a failed S3 export, and payments."""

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


def _payment_table(*items):
    table = boto3.resource('dynamodb').create_table(
        TableName=_table_name('Payment'),
        KeySchema=[
            {'AttributeName': 'orderId', 'KeyType': 'HASH'},
            {'AttributeName': 'sk', 'KeyType': 'RANGE'},
        ],
        AttributeDefinitions=[
            {'AttributeName': 'orderId', 'AttributeType': 'S'},
            {'AttributeName': 'sk', 'AttributeType': 'S'},
        ],
        BillingMode='PAY_PER_REQUEST',
    )
    for item in items:
        table.put_item(Item=item)


def _order(order_id, status):
    return {'orderId': order_id, 'sk': 'ORDER', 'status': status}


def _refund(order_id, refund_id, status):
    return {'orderId': order_id, 'sk': f'REFUND#{refund_id}', 'refundStatus': status}


def _run(module, query=None):
    event = {
        'requestContext': {'authorizer': {'jwt': {'claims': {
            'sub': 'user-001', 'cognito:groups': 'ADMINISTRATOR',
        }}}},
        'pathParameters': {'tourId': TOUR_ID},
        'queryStringParameters': query,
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


def test_unfinished_payments_block_the_archive(archive):
    module, tours = archive
    _payment_table(
        _order('ord_1', 'IN_PROGRESS'),
        _order('ord_2', 'PAID'),
        _refund('ord_2', 'rfd_1', 'REQUESTED'),
        _refund('ord_2', 'rfd_2', 'PENDING'),
    )

    status, body = _run(module)

    assert status == 409, body
    assert body['error']['code'] == 'PAYMENTS_NOT_SETTLED'
    assert body['error']['details'] == {'ordersInProgress': 1, 'refundsPending': 2}
    assert len(_existing_tables()) == 5
    assert 'Contents' not in boto3.client('s3').list_objects_v2(Bucket=BUCKET)
    assert _tour(tours)['status'] == 'COMPLETED'


def test_final_payments_are_archived_with_the_retention_tag(archive):
    module, tours = archive
    _payment_table(
        _order('ord_1', 'PAID'),
        _order('ord_2', 'OPEN'),
        _refund('ord_1', 'rfd_1', 'SUCCESS'),
        _refund('ord_1', 'rfd_2', 'FAILED'),
    )

    status, body = _run(module)

    assert status == 200, body
    assert _existing_tables() == {TOUR_TABLE}
    assert _tour(tours)['status'] == 'ARCHIVED'
    s3 = boto3.client('s3')
    tags = {
        table_type: s3.get_object_tagging(
            Bucket=BUCKET, Key=f'archives/{TOUR_ID}/{table_type}.json'
        )['TagSet']
        for table_type in body['data']['exportedTables']
    }
    assert tags.pop('Payment') == [{'Key': 'retention', 'Value': 'payments-8y'}]
    assert tags == {'TourRider': [], 'Ride': [], 'CheckIn': []}


def test_payments_are_exported_even_without_an_export_request(archive):
    module, tours = archive
    _payment_table(_order('ord_1', 'PAID'))

    status, body = _run(module, {'exportToS3': 'false'})

    assert status == 200, body
    assert body['data']['exportedTables'] == ['Payment']
    assert _existing_tables() == {TOUR_TABLE}
    assert set(_tour(tours)['archiveExportKeys']) == {'Payment'}
    s3 = boto3.client('s3')
    keys = [item['Key'] for item in s3.list_objects_v2(Bucket=BUCKET)['Contents']]
    assert keys == [f'archives/{TOUR_ID}/Payment.json']
    assert s3.get_object_tagging(Bucket=BUCKET, Key=keys[0])['TagSet'] == [
        {'Key': 'retention', 'Value': 'payments-8y'}
    ]


def test_tour_without_a_payment_table_has_nothing_to_settle(archive):
    module, _ = archive

    assert module.archive_guard.unsettled(TOUR_ID) == {
        'ordersInProgress': 0,
        'refundsPending': 0,
    }
