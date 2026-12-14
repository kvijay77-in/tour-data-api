import importlib.util
import json
import os
import sys
from decimal import Decimal
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws
from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeSerializer

os.environ.setdefault('AWS_DEFAULT_REGION', 'us-east-1')
os.environ.setdefault('AWS_ACCESS_KEY_ID', 'testing')
os.environ.setdefault('AWS_SECRET_ACCESS_KEY', 'testing')
os.environ.setdefault('AWS_SESSION_TOKEN', 'testing')

sys.path.insert(0, 'src/layers/common')
sys.path.insert(0, 'src/functions/notifications')

import notification_service
from notification_service import notify
import register_device
import delete_device
import get_notifications
import get_unread_count
import mark_read
import create_rule
import update_rule
import send_notification
import send_reminder
import push_sender


@pytest.fixture
def notification_env():
    env = {
        'AWS_ACCESS_KEY_ID': 'testing',
        'AWS_SECRET_ACCESS_KEY': 'testing',
        'AWS_SESSION_TOKEN': 'testing',
        'AWS_DEFAULT_REGION': 'us-east-1',
        'STACK_NAME': 'test-stack',
        'NOTIFICATION_RULE_TABLE': 'test-stack-NotificationRule',
        'RIDER_NOTIFICATION_TABLE': 'test-stack-RiderNotification',
        'MGMT_NOTIFICATION_TABLE': 'test-stack-MgmtNotification',
        'RIDER_PUSH_DEVICE_TABLE': 'test-stack-RiderPushDevice',
        'MGMT_PUSH_DEVICE_TABLE': 'test-stack-MgmtPushDevice',
        'RIDER_COGNITO_USER_TABLE': 'test-stack-RiderCognitoUser',
        'RIDER_TOURS_TABLE': 'test-stack-RiderTours',
        'TOUR_MASTER_TABLE': 'test-stack-TourMaster',
        'APP_CONFIG_TABLE': 'test-stack-AppConfig',
        'EXPO_TOKEN_PARAM_RIDER': '/test/push/rider',
        'EXPO_TOKEN_PARAM_MGMT': '/test/push/mgmt',
    }
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    yield
    for k, v in old.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


@pytest.fixture
def ddb(notification_env):
    with mock_aws():
        ddb = boto3.resource('dynamodb', region_name='us-east-1')

        ddb.create_table(
            TableName=os.environ['NOTIFICATION_RULE_TABLE'],
            KeySchema=[{'AttributeName': 'ruleId', 'KeyType': 'HASH'}],
            AttributeDefinitions=[{'AttributeName': 'ruleId', 'AttributeType': 'S'}],
            BillingMode='PAY_PER_REQUEST',
        )

        for name in ('RIDER_NOTIFICATION_TABLE', 'MGMT_NOTIFICATION_TABLE'):
            ddb.create_table(
                TableName=os.environ[name],
                KeySchema=[{'AttributeName': 'audience', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
                AttributeDefinitions=[{'AttributeName': 'audience', 'AttributeType': 'S'}, {'AttributeName': 'sk', 'AttributeType': 'S'}],
                BillingMode='PAY_PER_REQUEST',
            )

        ddb.create_table(
            TableName=os.environ['RIDER_PUSH_DEVICE_TABLE'],
            KeySchema=[{'AttributeName': 'profileId', 'KeyType': 'HASH'}, {'AttributeName': 'token', 'KeyType': 'RANGE'}],
            AttributeDefinitions=[{'AttributeName': 'profileId', 'AttributeType': 'S'}, {'AttributeName': 'token', 'AttributeType': 'S'}],
            BillingMode='PAY_PER_REQUEST',
        )
        ddb.create_table(
            TableName=os.environ['MGMT_PUSH_DEVICE_TABLE'],
            KeySchema=[{'AttributeName': 'cognitoSub', 'KeyType': 'HASH'}, {'AttributeName': 'token', 'KeyType': 'RANGE'}],
            AttributeDefinitions=[
                {'AttributeName': 'cognitoSub', 'AttributeType': 'S'},
                {'AttributeName': 'token', 'AttributeType': 'S'},
                {'AttributeName': 'groupKey', 'AttributeType': 'S'},
                {'AttributeName': 'updatedAt', 'AttributeType': 'S'},
            ],
            GlobalSecondaryIndexes=[
                {
                    'IndexName': 'GroupKeyIndex',
                    'KeySchema': [
                        {'AttributeName': 'groupKey', 'KeyType': 'HASH'},
                        {'AttributeName': 'updatedAt', 'KeyType': 'RANGE'},
                    ],
                    'Projection': {'ProjectionType': 'ALL'},
                    'ProvisionedThroughput': {'ReadCapacityUnits': 1, 'WriteCapacityUnits': 1},
                }
            ],
            BillingMode='PAY_PER_REQUEST',
        )

        ddb.create_table(
            TableName=os.environ['RIDER_COGNITO_USER_TABLE'],
            KeySchema=[{'AttributeName': 'cognitoUserName', 'KeyType': 'HASH'}],
            AttributeDefinitions=[{'AttributeName': 'cognitoUserName', 'AttributeType': 'S'}],
            BillingMode='PAY_PER_REQUEST',
        )

        ddb.create_table(
            TableName=os.environ['RIDER_TOURS_TABLE'],
            KeySchema=[{'AttributeName': 'profileId', 'KeyType': 'HASH'}, {'AttributeName': 'tourId', 'KeyType': 'RANGE'}],
            AttributeDefinitions=[
                {'AttributeName': 'profileId', 'AttributeType': 'S'},
                {'AttributeName': 'tourId', 'AttributeType': 'S'},
                {'AttributeName': 'status', 'AttributeType': 'S'},
            ],
            GlobalSecondaryIndexes=[
                {
                    'IndexName': 'TourStatusIndex',
                    'KeySchema': [
                        {'AttributeName': 'tourId', 'KeyType': 'HASH'},
                        {'AttributeName': 'status', 'KeyType': 'RANGE'},
                    ],
                    'Projection': {'ProjectionType': 'ALL'},
                    'ProvisionedThroughput': {'ReadCapacityUnits': 1, 'WriteCapacityUnits': 1},
                }
            ],
            BillingMode='PAY_PER_REQUEST',
        )

        ddb.create_table(
            TableName=os.environ['TOUR_MASTER_TABLE'],
            KeySchema=[{'AttributeName': 'tourId', 'KeyType': 'HASH'}],
            AttributeDefinitions=[{'AttributeName': 'tourId', 'AttributeType': 'S'}, {'AttributeName': 'status', 'AttributeType': 'S'}],
            GlobalSecondaryIndexes=[
                {
                    'IndexName': 'StatusIndex',
                    'KeySchema': [{'AttributeName': 'status', 'KeyType': 'HASH'}],
                    'Projection': {'ProjectionType': 'ALL'},
                    'ProvisionedThroughput': {'ReadCapacityUnits': 1, 'WriteCapacityUnits': 1},
                }
            ],
            BillingMode='PAY_PER_REQUEST',
        )

        ddb.create_table(
            TableName=os.environ['APP_CONFIG_TABLE'],
            KeySchema=[{'AttributeName': 'configType', 'KeyType': 'HASH'}, {'AttributeName': 'configId', 'KeyType': 'RANGE'}],
            AttributeDefinitions=[{'AttributeName': 'configType', 'AttributeType': 'S'}, {'AttributeName': 'configId', 'AttributeType': 'S'}],
            BillingMode='PAY_PER_REQUEST',
        )
        ddb.Table(os.environ['APP_CONFIG_TABLE']).put_item(Item={
            'configType': 'NOTIFICATION',
            'configId': 'LIMITS',
            'enabled': True,
            'config': {'maxTitleLength': 120, 'maxMessageLength': 500, 'archiveAfterReadHours': 48},
        })

        ddb.create_table(
            TableName='test-stack-TourRider-TOT-2026',
            KeySchema=[{'AttributeName': 'riderId', 'KeyType': 'HASH'}],
            AttributeDefinitions=[{'AttributeName': 'riderId', 'AttributeType': 'S'}, {'AttributeName': 'profileId', 'AttributeType': 'S'}],
            GlobalSecondaryIndexes=[
                {
                    'IndexName': 'ProfileIdIndex',
                    'KeySchema': [{'AttributeName': 'profileId', 'KeyType': 'HASH'}],
                    'Projection': {'ProjectionType': 'ALL'},
                    'ProvisionedThroughput': {'ReadCapacityUnits': 1, 'WriteCapacityUnits': 1},
                }
            ],
            BillingMode='PAY_PER_REQUEST',
        )
        ddb.create_table(
            TableName='test-stack-CheckIn-TOT-2026',
            KeySchema=[{'AttributeName': 'rideId', 'KeyType': 'HASH'}, {'AttributeName': 'checkInId', 'KeyType': 'RANGE'}],
            AttributeDefinitions=[{'AttributeName': 'rideId', 'AttributeType': 'S'}, {'AttributeName': 'checkInId', 'AttributeType': 'S'}],
            BillingMode='PAY_PER_REQUEST',
        )
        ddb.create_table(
            TableName='test-stack-Event-TOT-2026',
            KeySchema=[{'AttributeName': 'eventId', 'KeyType': 'HASH'}],
            AttributeDefinitions=[{'AttributeName': 'eventId', 'AttributeType': 'S'}],
            BillingMode='PAY_PER_REQUEST',
        )
        ddb.create_table(
            TableName='test-stack-EventActivityLogs-TOT-2026',
            KeySchema=[{'AttributeName': 'occurrenceId', 'KeyType': 'HASH'}, {'AttributeName': 'recordId', 'KeyType': 'RANGE'}],
            AttributeDefinitions=[{'AttributeName': 'occurrenceId', 'AttributeType': 'S'}, {'AttributeName': 'recordId', 'AttributeType': 'S'}],
            BillingMode='PAY_PER_REQUEST',
        )

        ddb.create_table(
            TableName='test-stack-Notification-TOT-2026',
            KeySchema=[{'AttributeName': 'audience', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
            AttributeDefinitions=[{'AttributeName': 'audience', 'AttributeType': 'S'}, {'AttributeName': 'sk', 'AttributeType': 'S'}],
            BillingMode='PAY_PER_REQUEST',
        )
        ddb.create_table(
            TableName='test-stack-NotificationArchive-TOT-2026',
            KeySchema=[{'AttributeName': 'audience', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
            AttributeDefinitions=[{'AttributeName': 'audience', 'AttributeType': 'S'}, {'AttributeName': 'sk', 'AttributeType': 'S'}],
            BillingMode='PAY_PER_REQUEST',
        )

        yield ddb


def _rider_event(body=None, username='rider-user', sub='rider-sub'):
    return {
        'body': json.dumps(body or {}),
        'requestContext': {
            'authorizer': {
                'jwt': {
                    'claims': {
                        'cognito:username': username,
                        'sub': sub,
                        'cognito:groups': 'RIDER',
                    }
                }
            }
        },
        'queryStringParameters': None,
        'pathParameters': {},
    }


def _mgmt_event(body=None, groups='ADMINISTRATOR', sub='mgmt-sub'):
    return {
        'body': json.dumps(body or {}),
        'requestContext': {
            'authorizer': {
                'jwt': {
                    'claims': {
                        'sub': sub,
                        'cognito:groups': groups,
                    }
                }
            }
        },
        'queryStringParameters': None,
        'pathParameters': {},
    }


def test_notify_routes_and_converts_tour_rider(ddb):
    ddb.Table(os.environ['NOTIFICATION_RULE_TABLE']).put_item(Item={
        'ruleId': 'ANNOUNCEMENT',
        'enabled': True,
        'category': 'ANNOUNCEMENT',
        'audiences': ['ALL', 'TOUR#TOT-2026#RIDER#R1'],
        'titleTemplate': '{title}',
        'messageTemplate': '{message}',
        'push': True,
        'priority': 'NORMAL',
        'androidChannel': 'general',
        'target': {'screen': 'Notifications', 'paramKeys': []},
        'ttlHours': 24,
        'allowOverride': True,
    })
    ddb.Table('test-stack-TourRider-TOT-2026').put_item(Item={'riderId': 'R1', 'profileId': 'P001'})

    notification_id = notify('ANNOUNCEMENT', tour_id='TOT-2026', context={'title': 'T', 'message': 'M'})
    assert notification_id

    rider_rows = ddb.Table(os.environ['RIDER_NOTIFICATION_TABLE']).scan()['Items']
    mgmt_rows = ddb.Table(os.environ['MGMT_NOTIFICATION_TABLE']).scan()['Items']
    audiences = {row['audience'] for row in rider_rows}
    assert 'APP#RIDER' in audiences
    tour_rows = ddb.Table('test-stack-Notification-TOT-2026').scan()['Items']
    assert any(row['audience'] == 'TOUR#TOT-2026#RIDER#R1' for row in tour_rows)
    assert any(row['audience'] == 'APP#MGMT' for row in mgmt_rows)


def test_notify_never_raises_for_invalid_rule(ddb):
    ddb.Table(os.environ['NOTIFICATION_RULE_TABLE']).put_item(Item={
        'ruleId': 'BROKEN',
        'enabled': True,
        'category': 'SYSTEM',
        'audiences': ['NOT_VALID'],
        'titleTemplate': 'x',
        'messageTemplate': 'y',
        'push': False,
        'priority': 'NORMAL',
        'androidChannel': 'general',
        'target': {'screen': 'Notifications', 'paramKeys': []},
        'ttlHours': 24,
        'allowOverride': False,
    })
    assert notify('BROKEN') is None


def test_device_register_move_and_delete(ddb):
    map_table = ddb.Table(os.environ['RIDER_COGNITO_USER_TABLE'])
    map_table.put_item(Item={'cognitoUserName': 'rider-1', 'profileId': 'P001'})
    map_table.put_item(Item={'cognitoUserName': 'rider-2', 'profileId': 'P002'})

    os.environ['NOTIFICATION_SCOPE'] = 'rider'
    register_device.lambda_handler(_rider_event({'token': 'ExponentPushToken[x]', 'platform': 'ios'}, username='rider-1'), None)
    register_device.lambda_handler(_rider_event({'token': 'ExponentPushToken[x]', 'platform': 'ios'}, username='rider-2'), None)

    rows = ddb.Table(os.environ['RIDER_PUSH_DEVICE_TABLE']).scan()['Items']
    assert len(rows) == 1
    assert rows[0]['profileId'] == 'P002'

    evt = _rider_event(username='rider-2')
    evt['pathParameters'] = {'token': 'ExponentPushToken[x]'}
    resp = delete_device.lambda_handler(evt, None)
    assert resp['statusCode'] == 204
    assert ddb.Table(os.environ['RIDER_PUSH_DEVICE_TABLE']).scan()['Items'] == []

    os.environ['NOTIFICATION_SCOPE'] = 'mgmt'
    register_device.lambda_handler(_mgmt_event({'token': 'ExponentPushToken[m]', 'platform': 'android'}, groups='ADMINISTRATOR,PS_1_USER', sub='mgmt-1'), None)
    register_device.lambda_handler(_mgmt_event({'token': 'ExponentPushToken[m]', 'platform': 'android'}, groups='ADMINISTRATOR', sub='mgmt-1'), None)
    mgmt_rows = ddb.Table(os.environ['MGMT_PUSH_DEVICE_TABLE']).query(
        KeyConditionExpression=Key('cognitoSub').eq('mgmt-1')
    )['Items']
    assert not any(row.get('groupKey') == 'GROUP#PS_1_USER' for row in mgmt_rows)


def test_inbox_list_and_mark_read(ddb):
    map_table = ddb.Table(os.environ['RIDER_COGNITO_USER_TABLE'])
    map_table.put_item(Item={'cognitoUserName': 'rider-user', 'profileId': 'P001'})
    ddb.Table(os.environ['RIDER_TOURS_TABLE']).put_item(Item={'profileId': 'P001', 'tourId': 'TOT-2026', 'status': 'REGISTERED', 'riderId': 'R1'})

    table = ddb.Table(os.environ['RIDER_NOTIFICATION_TABLE'])
    table.put_item(Item={
        'audience': 'APP#RIDER',
        'sk': '2026-02-11T06:00:00Z#n1',
        'notificationId': 'n1',
        'ruleId': 'RIDE_OPENED',
        'title': 'A',
        'body': 'B',
        'createdAt': '2026-02-11T06:00:00Z',
        'push': False,
    })
    ddb.Table('test-stack-Notification-TOT-2026').put_item(Item={
        'audience': 'TOUR#TOT-2026#ALL',
        'sk': '2026-02-11T06:10:00Z#n2',
        'notificationId': 'n2',
        'ruleId': 'RIDE_STARTED',
        'title': 'C',
        'body': 'D',
        'createdAt': '2026-02-11T06:10:00Z',
        'push': False,
    })

    os.environ['NOTIFICATION_SCOPE'] = 'rider'
    list_resp = get_notifications.lambda_handler(_rider_event(), None)
    body = json.loads(list_resp['body'])['data']
    assert body['unreadCount'] == 2

    mark_read.lambda_handler(_rider_event({'readAt': '2026-02-11T07:00:00Z'}), None)
    unread_resp = get_unread_count.lambda_handler(_rider_event(), None)
    assert json.loads(unread_resp['body'])['data']['unreadCount'] == 0

    bad_mark = mark_read.lambda_handler(_rider_event({'readAt': 'bad-value'}), None)
    assert bad_mark['statusCode'] == 400


def test_rule_crud_validation_and_version_increment(ddb):
    os.environ['NOTIFICATION_SCOPE'] = 'mgmt'

    unauthorized = create_rule.lambda_handler(_mgmt_event({'ruleId': 'ANNOUNCEMENT'}, groups='SUPER_USER'), None)
    assert unauthorized['statusCode'] == 403

    bad = create_rule.lambda_handler(_mgmt_event({'ruleId': 'X', 'enabled': True, 'category': 'BAD'}), None)
    assert bad['statusCode'] == 400

    good_payload = {
        'ruleId': 'ANNOUNCEMENT',
        'enabled': True,
        'category': 'ANNOUNCEMENT',
        'audiences': ['TOUR#{tourId}#ALL'],
        'titleTemplate': '{title}',
        'messageTemplate': '{message}',
        'push': True,
        'priority': 'NORMAL',
        'androidChannel': 'general',
        'target': {'screen': 'Notifications', 'paramKeys': []},
        'ttlHours': 24,
        'allowOverride': True,
    }
    created = create_rule.lambda_handler(_mgmt_event(good_payload), None)
    assert created['statusCode'] == 201

    updated = update_rule.lambda_handler({**_mgmt_event(good_payload), 'pathParameters': {'ruleId': 'ANNOUNCEMENT'}}, None)
    assert updated['statusCode'] == 200
    assert json.loads(updated['body'])['data']['version'] == 2

    invalid_send = send_notification.lambda_handler(_mgmt_event({'ruleId': 'ANNOUNCEMENT', 'audiences': ['INVALID']}), None)
    assert invalid_send['statusCode'] == 400


def test_rule_payload_enforces_message_template_limit(ddb):
    too_long = 'x' * 501
    payload = {
        'ruleId': 'ANNOUNCEMENT',
        'enabled': True,
        'category': 'ANNOUNCEMENT',
        'audiences': ['APP#RIDER'],
        'titleTemplate': 'title',
        'messageTemplate': too_long,
        'push': True,
        'priority': 'NORMAL',
        'androidChannel': 'general',
        'target': {'screen': 'Notifications', 'paramKeys': []},
        'ttlHours': 24,
        'allowOverride': True,
    }
    response = create_rule.lambda_handler(_mgmt_event(payload), None)
    assert response['statusCode'] == 400


def test_send_ride_checkin_reminder_not_started(ddb):
    ddb.Table(os.environ['NOTIFICATION_RULE_TABLE']).put_item(Item={
        'ruleId': 'RIDE_CHECKIN_REMINDER',
        'enabled': True,
        'category': 'ALERT',
        'audiences': ['APP#RIDER'],
        'titleTemplate': 'Reminder',
        'messageTemplate': 'Please start check-in',
        'push': False,
        'priority': 'NORMAL',
        'androidChannel': 'general',
        'target': {'screen': 'Notifications', 'paramKeys': []},
        'ttlHours': 24,
        'allowOverride': True,
    })
    ddb.Table('test-stack-TourRider-TOT-2026').put_item(Item={'riderId': 'R1', 'profileId': 'P001', 'status': 'REGISTERED'})
    ddb.Table('test-stack-TourRider-TOT-2026').put_item(Item={'riderId': 'R2', 'profileId': 'P002', 'status': 'REGISTERED'})
    ddb.Table('test-stack-CheckIn-TOT-2026').put_item(Item={
        'rideId': 'RIDE-1',
        'checkInId': 'R1#000#2026-02-11T06:00:00Z',
        'riderId': 'R1',
        'stageNumber': 0,
        'status': 'CHECKED_IN',
    })
    response = send_reminder.lambda_handler(_mgmt_event({
        'reminderType': 'RIDE_CHECKIN_NOT_STARTED',
        'tourId': 'TOT-2026',
        'rideId': 'RIDE-1',
    }), None)
    assert response['statusCode'] == 200
    data = json.loads(response['body'])['data']
    assert data['targetCount'] == 1
    assert data['riderIds'] == ['R2']


def _seed_applicant_activity(ddb, monkeypatch):
    import dynamodb_utils
    # Shared-table handles are cached per env var; earlier test modules may have
    # cached a table from another mocked account.
    monkeypatch.setattr(dynamodb_utils, 'TABLES', {})
    monkeypatch.setattr(dynamodb_utils, 'dynamodb', ddb)
    ddb.create_table(
        TableName='test-stack-EventOccurrence-TOT-2026',
        KeySchema=[{'AttributeName': 'eventId', 'KeyType': 'HASH'}, {'AttributeName': 'dateSeq', 'KeyType': 'RANGE'}],
        AttributeDefinitions=[{'AttributeName': 'eventId', 'AttributeType': 'S'}, {'AttributeName': 'dateSeq', 'AttributeType': 'S'}],
        BillingMode='PAY_PER_REQUEST',
    )
    ddb.create_table(
        TableName='test-stack-TourApplicant-TOT-2026',
        KeySchema=[{'AttributeName': 'preRegistrationId', 'KeyType': 'HASH'}],
        AttributeDefinitions=[{'AttributeName': 'preRegistrationId', 'AttributeType': 'S'}],
        BillingMode='PAY_PER_REQUEST',
    )
    ddb.Table(os.environ['NOTIFICATION_RULE_TABLE']).put_item(Item={
        'ruleId': 'APPLICANT_ACTIVITY_REMINDER',
        'enabled': True,
        'category': 'ALERT',
        'audiences': ['PROFILE#{profileId}'],
        'titleTemplate': 'Reminder: {activityName}',
        'messageTemplate': 'Please complete {activityName} for {tourName} by {closesOn}.',
        'push': False,
        'priority': 'NORMAL',
        'androidChannel': 'general',
        'target': {'screen': 'TourRegistration', 'paramKeys': ['tourId']},
        'ttlHours': 24,
        'allowOverride': True,
    })
    ddb.Table('test-stack-Event-TOT-2026').put_item(Item={
        'eventId': 'EVT-JOIN', 'participantScope': 'APPLICANT',
        'activities': [{'activityId': 'ACT-003', 'name': 'Tour fee', 'eligibleStatuses': ['CONFIRMED']}],
    })
    ddb.Table('test-stack-EventOccurrence-TOT-2026').put_item(Item={
        'eventId': 'EVT-JOIN', 'dateSeq': '2026-03-01#1', 'occurrenceId': 'EVT-JOIN#2026-03-01#1',
        'startDate': '2026-03-01', 'endDate': '2026-03-31', 'status': 'ACTIVE',
        'activityOverrides': [{'activityId': 'ACT-003', 'closesOn': '2026-03-15'}],
    })
    applicants = ddb.Table('test-stack-TourApplicant-TOT-2026')
    applicants.put_item(Item={'preRegistrationId': 'P1', 'profileId': 'PA', 'status': 'CONFIRMED'})
    applicants.put_item(Item={'preRegistrationId': 'P2', 'profileId': 'PB', 'status': 'CONFIRMED'})
    applicants.put_item(Item={'preRegistrationId': 'P3', 'profileId': 'PC', 'status': 'PRE_REGISTERED'})
    ddb.Table('test-stack-EventActivityLogs-TOT-2026').put_item(Item={
        'occurrenceId': 'EVT-JOIN#2026-03-01#1', 'recordId': 'P2#ACT-003#2026-03-02T00:00:00Z',
        'riderId': 'P2', 'activityId': 'ACT-003',
    })


def test_applicant_activity_reminder_targets_eligible_applicants_without_record(ddb, monkeypatch):
    _seed_applicant_activity(ddb, monkeypatch)
    response = send_reminder.lambda_handler(_mgmt_event({
        'reminderType': 'APPLICANT_ACTIVITY',
        'tourId': 'TOT-2026',
        'eventId': 'EVT-JOIN',
        'occurrenceId': 'EVT-JOIN#2026-03-01#1',
        'activityId': 'ACT-003',
        'ruleId': 'APPLICANT_ACTIVITY_REMINDER',
    }), None)
    assert response['statusCode'] == 200, response['body']
    assert json.loads(response['body'])['data']['targetCount'] == 1
    items = ddb.Table(os.environ['RIDER_NOTIFICATION_TABLE']).scan()['Items']
    assert [item['audience'] for item in items] == ['PROFILE#PA']
    assert items[0]['body'].endswith('by 2026-03-15.')


def test_applicant_activity_reminder_validates_input(ddb, monkeypatch):
    _seed_applicant_activity(ddb, monkeypatch)
    base = {
        'reminderType': 'APPLICANT_ACTIVITY', 'tourId': 'TOT-2026', 'eventId': 'EVT-JOIN',
        'occurrenceId': 'EVT-JOIN#2026-03-01#1', 'activityId': 'ACT-003',
    }
    bad_rule = send_reminder.lambda_handler(_mgmt_event({**base, 'ruleId': 'OTHER'}), None)
    assert bad_rule['statusCode'] == 400
    missing = send_reminder.lambda_handler(_mgmt_event({
        **base, 'activityId': 'ACT-999', 'ruleId': 'APPLICANT_ACTIVITY_OPEN'}), None)
    assert missing['statusCode'] == 404


def test_push_sender_deletes_device_not_registered_token(ddb):
    ddb.Table(os.environ['RIDER_PUSH_DEVICE_TABLE']).put_item(Item={'profileId': 'P001', 'token': 'ExponentPushToken[x]'})

    event = {
        'Records': [
            {
                'eventName': 'INSERT',
                'dynamodb': {
                    'NewImage': {
                        'audience': {'S': 'PROFILE#P001'},
                        'sk': {'S': '2026-02-11T06:00:00Z#n1'},
                        'notificationId': {'S': 'n1'},
                        'title': {'S': 'A'},
                        'body': {'S': 'B'},
                        'push': {'BOOL': True},
                        'androidChannel': {'S': 'general'},
                        'priority': {'S': 'NORMAL'},
                    }
                }
            }
        ]
    }

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self):
            return json.dumps({'data': [{'status': 'error', 'details': {'error': 'DeviceNotRegistered'}}]}).encode('utf-8')

    with patch.object(push_sender, '_get_ssm_parameter', return_value='token'), patch('urllib.request.urlopen', return_value=_Resp()):
        push_sender.lambda_handler(event, None)

    assert ddb.Table(os.environ['RIDER_PUSH_DEVICE_TABLE']).scan()['Items'] == []


def test_push_sender_mgmt_user_delivery(ddb):
    ddb.Table(os.environ['MGMT_PUSH_DEVICE_TABLE']).put_item(Item={'cognitoSub': 'mgmt-1', 'token': 'ExponentPushToken[m1]', 'itemType': 'DEVICE'})

    event = {
        'Records': [
            {
                'eventName': 'INSERT',
                'dynamodb': {
                    'NewImage': {
                        'audience': {'S': 'USER#mgmt-1'},
                        'sk': {'S': '2026-02-11T06:00:00Z#n3'},
                        'notificationId': {'S': 'n3'},
                        'title': {'S': 'A'},
                        'body': {'S': 'B'},
                        'push': {'BOOL': True},
                        'androidChannel': {'S': 'general'},
                        'priority': {'S': 'NORMAL'},
                    }
                }
            }
        ]
    }

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self):
            return json.dumps({'data': [{'status': 'ok', 'id': 't1'}]}).encode('utf-8')

    with patch.object(push_sender, '_get_ssm_parameter', return_value='token'), patch('urllib.request.urlopen', return_value=_Resp()) as mocked:
        push_sender.lambda_handler(event, None)
        assert mocked.called


def test_seeded_payment_rules_are_valid_and_addressed():
    """The payment rules of ``seed_notification_rules.py``."""
    path = os.path.join(os.path.dirname(__file__), "..", "scripts", "seed_notification_rules.py")
    spec = importlib.util.spec_from_file_location("seed_notification_rules", path)
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    rules = {rule["ruleId"]: rule for rule in seed._default_rules("2026-03-10T09:00:00Z")}

    riders = {
        "PAYMENT_SUCCEEDED",
        "PAYMENT_FAILED",
        "PAYMENT_REQUESTED",
        "PAYMENT_DUE_REMINDER",
        "REFUND_PROCESSED",
        "PAYMENT_REQUEST_CANCELLED",
    }
    admins = {
        "PAYMENT_EXCEPTION_RAISED",
        "REFUND_FAILED",
        "PAYMENT_REVERSED",
        "BANK_UPLOAD_PROCESSED",
    }
    for rule_id in riders | admins:
        rule = rules[rule_id]
        notification_service.validate_rule_payload(rule)
        assert rule["version"] == 1
        expected = "PROFILE#{profileId}" if rule_id in riders else "GROUP#ADMINISTRATOR"
        assert rule["audiences"] == [expected]
        assert rule["allowOverride"] is (rule_id == "PAYMENT_DUE_REMINDER")


def _notify_with_target(ddb, rule_id, target, context):
    """The stored rider inbox item of one notification."""
    ddb.Table(os.environ['NOTIFICATION_RULE_TABLE']).put_item(Item={
        'ruleId': rule_id,
        'enabled': True,
        'audiences': ['PROFILE#p1'],
        'titleTemplate': 'T',
        'messageTemplate': 'B',
        'push': True,
        'target': target,
    })
    assert notify(rule_id, context=context)
    items = ddb.Table(os.environ['RIDER_NOTIFICATION_TABLE']).scan()['Items']
    return next(item for item in items if item['ruleId'] == rule_id)


def test_target_params_carry_the_listed_ids(ddb):
    keys = ['tourId', 'stageNumber', 'orderId', 'riderId', 'eventId', 'maskedVpa']

    item = _notify_with_target(
        ddb,
        'PARAMS_LISTED',
        {'screen': 'PaymentReceipt', 'paramKeys': keys},
        {
            'tourId': 'TOT-2027',
            'stageNumber': 0,
            'orderId': 'ord_1',
            'riderId': '',
            'eventId': None,
            'maskedVpa': 'ri****@okaxis',
            'rideId': 'RIDE001',
        },
    )

    assert item['target'] == {
        'screen': 'PaymentReceipt',
        'paramKeys': keys,
        'params': {'tourId': 'TOT-2027', 'stageNumber': '0', 'orderId': 'ord_1'},
    }


def test_a_target_without_values_stays_as_the_rule_has_it(ddb):
    target = {'screen': 'RideStatus', 'paramKeys': ['rideId']}

    item = _notify_with_target(ddb, 'PARAMS_NONE', target, {'tourId': 'TOT-2027'})

    assert item['target'] == target


def test_params_configured_on_a_rule_are_kept(ddb):
    target = {'screen': 'TOUR', 'paramKeys': ['tourId'], 'params': {'tab': 'info'}}

    item = _notify_with_target(ddb, 'PARAMS_STATIC', target, {'tourId': 'TOT-2027'})

    assert item['target']['params'] == {'tab': 'info', 'tourId': 'TOT-2027'}


def test_the_push_payload_carries_the_target_params(ddb):
    ddb.Table(os.environ['RIDER_PUSH_DEVICE_TABLE']).put_item(
        Item={'profileId': 'p1', 'token': 'ExponentPushToken[p1]'}
    )
    item = _notify_with_target(
        ddb,
        'PARAMS_PUSH',
        {'screen': 'RideStatus', 'paramKeys': ['rideId', 'stageNumber']},
        {'rideId': 'RIDE001', 'stageNumber': Decimal('2')},
    )
    image = {key: TypeSerializer().serialize(value) for key, value in item.items()}
    event = {'Records': [{'eventName': 'INSERT', 'dynamodb': {'NewImage': image}}]}
    sent = []

    with patch.object(push_sender, '_push', lambda messages, rider: sent.extend(messages)):
        push_sender.lambda_handler(event, None)

    (message,) = sent
    assert json.loads(json.dumps(message['data']))['target']['params'] == {
        'rideId': 'RIDE001',
        'stageNumber': '2',
    }
