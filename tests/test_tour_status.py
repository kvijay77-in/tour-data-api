"""Tests for the OPEN and CANCELLED tour statuses and status-based visibility."""

import importlib.util
import json
import os
import sys

import boto3
import pytest
from moto import mock_aws

sys.path.insert(0, 'src/layers/common')

TOUR_TABLE = 'test-tour-master-status'
STATUSES = ('PLANNING', 'PROVISIONING', 'OPEN', 'ACTIVE', 'COMPLETED', 'ARCHIVED', 'CANCELLED')
PUBLIC = {'OPEN', 'ACTIVE', 'COMPLETED', 'ARCHIVED'}


def _load(folder, name):
    spec = importlib.util.spec_from_file_location(
        f'status_{name}', os.path.join('src', 'functions', folder, f'{name}.py')
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _event(group, path_params=None, query=None):
    claims = {'sub': 'user-001'}
    if group:
        claims['cognito:groups'] = group
    return {
        'requestContext': {'authorizer': {'jwt': {'claims': claims}}},
        'pathParameters': path_params or {},
        'queryStringParameters': query,
    }


def _data(response):
    return json.loads(response['body'])['data']


@pytest.fixture
def tours(monkeypatch):
    with mock_aws():
        dynamodb = boto3.resource('dynamodb', region_name='us-east-1')
        table = dynamodb.create_table(
            TableName=TOUR_TABLE,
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
        for status in STATUSES:
            table.put_item(Item={
                'tourId': f'T-{status}', 'name': status, 'status': status,
                'registrationOpen': True,
            })

        import dynamodb_utils
        monkeypatch.setattr(dynamodb_utils, 'TABLES', {})
        monkeypatch.setattr(dynamodb_utils, 'dynamodb', dynamodb)
        monkeypatch.setenv('TOUR_MASTER_TABLE', TOUR_TABLE)
        monkeypatch.setenv('STACK_NAME', 'test-stack')
        yield table


def _listed(group, query=None):
    response = _load('tours', 'list_tours').lambda_handler(_event(group, query=query), None)
    assert response['statusCode'] == 200, response['body']
    return {tour['status'] for tour in _data(response)['tours']}


@pytest.mark.parametrize('group', ['SUPER_USER', 'RIDER', 'GUEST', None])
def test_list_hides_admin_only_statuses(tours, group):
    assert _listed(group) == PUBLIC
    assert _listed(group, {'includeCancelled': 'true'}) == PUBLIC
    for status in ('PLANNING', 'PROVISIONING', 'CANCELLED'):
        assert _listed(group, {'status': status}) == set()


def test_list_for_administrator(tours):
    assert _listed('ADMINISTRATOR') == set(STATUSES) - {'CANCELLED'}
    assert _listed('ADMINISTRATOR', {'includeCancelled': 'true'}) == set(STATUSES)
    assert _listed('ADMINISTRATOR', {'status': 'cancelled'}) == {'CANCELLED'}
    assert _listed('ADMINISTRATOR', {'status': 'OPEN', 'includeCancelled': 'true'}) == {'OPEN'}


@pytest.mark.parametrize('status', STATUSES)
def test_get_tour_visibility_and_registration_flag(tours, status):
    get_tour = _load('tours', 'get_tour').lambda_handler
    path = {'tourId': f'T-{status}'}

    admin = get_tour(_event('ADMINISTRATOR', path), None)
    assert admin['statusCode'] == 200
    assert _data(admin)['registrationOpen'] is (status == 'OPEN')

    rider = get_tour(_event('RIDER', path), None)
    assert rider['statusCode'] == (200 if status in PUBLIC else 404)


@pytest.mark.parametrize('description, expected', [
    ('Coastal tour', 'Coastal tour - CANCELLED TOUR'),
    (None, 'CANCELLED TOUR'),
])
def test_archive_cancelled_tour_marks_description(tours, description, expected):
    if description:
        tours.update_item(
            Key={'tourId': 'T-CANCELLED'},
            UpdateExpression='SET description = :d',
            ExpressionAttributeValues={':d': description},
        )
    event = _event('ADMINISTRATOR', {'tourId': 'T-CANCELLED'},
                   {'exportToS3': 'false', 'deleteTables': 'false'})

    response = _load('tours', 'archive_tour').lambda_handler(event, None)

    assert response['statusCode'] == 200, response['body']
    saved = tours.get_item(Key={'tourId': 'T-CANCELLED'})['Item']
    assert saved['status'] == 'ARCHIVED'
    assert saved['description'] == expected


@pytest.mark.parametrize('status, allowed', [
    ('PLANNING', True), ('OPEN', True), ('ACTIVE', True),
    ('COMPLETED', False), ('CANCELLED', False),
])
def test_ride_creation_by_tour_status(tours, status, allowed):
    from tour_provisioning import create_tour_table
    create_tour_table(boto3.client('dynamodb', region_name='us-east-1'), 'Ride', f'T-{status}')
    event = _event('ADMINISTRATOR', {'tourId': f'T-{status}'})
    event['body'] = json.dumps({
        'rideId': 'RIDE001', 'date': '2027-01-10', 'rideNo': 1, 'name': 'Day 1',
        'startLocation': 'A', 'finishLocation': 'B', 'totalDistance': 100,
        'flagOffTime': '06:00',
        'stages': [
            {'stageId': 'S000', 'stageNumber': 0, 'type': 'START', 'name': 'Start'},
            {'stageId': 'S001', 'stageNumber': 1, 'type': 'FINISH', 'name': 'Finish'},
        ],
    })
    response = _load('rides', 'create_ride').lambda_handler(event, None)

    assert response['statusCode'] == (201 if allowed else 400), response['body']
    assert ('Cannot create rides for tour' in response['body']) is not allowed
