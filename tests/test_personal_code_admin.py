"""Personal-code administration endpoints (ADMINISTRATOR only)."""

import json
import sys

import boto3
import pytest
from moto import mock_aws

sys.path.insert(0, 'src/layers/common')
sys.path.insert(0, 'src/functions/riders')

TOUR = 'TOT-2027'


@pytest.fixture
def profiles(monkeypatch):
    for key, value in {
        'AWS_ACCESS_KEY_ID': 'testing', 'AWS_SECRET_ACCESS_KEY': 'testing',
        'AWS_DEFAULT_REGION': 'us-east-1', 'STACK_NAME': 'test-stack',
        'RIDER_PROFILE_TABLE': 'test-rider-profile', 'APP_CONFIG_TABLE': 'test-app-config',
    }.items():
        monkeypatch.setenv(key, value)
    with mock_aws():
        dynamodb = boto3.resource('dynamodb', region_name='us-east-1')
        dynamodb.create_table(
            TableName='test-rider-profile',
            KeySchema=[{'AttributeName': 'profileId', 'KeyType': 'HASH'}],
            AttributeDefinitions=[{'AttributeName': 'profileId', 'AttributeType': 'S'},
                                  {'AttributeName': 'personalCode', 'AttributeType': 'S'}],
            GlobalSecondaryIndexes=[{
                'IndexName': 'PersonalCodeIndex',
                'KeySchema': [{'AttributeName': 'personalCode', 'KeyType': 'HASH'}],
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
        ).put_item(Item={
            'configType': 'ID_CODE_FORMAT', 'configId': 'SUBSTRING', 'enabled': True,
            'config': {'method': 'SUBSTRING', 'personalCode': {'startPosition': 2, 'length': 4}},
        })
        for table_type, key in (('TourApplicant', 'preRegistrationId'), ('TourRider', 'riderId')):
            dynamodb.create_table(
                TableName=f'test-stack-{table_type}-{TOUR}',
                KeySchema=[{'AttributeName': key, 'KeyType': 'HASH'}],
                AttributeDefinitions=[{'AttributeName': key, 'AttributeType': 'S'}],
                BillingMode='PAY_PER_REQUEST',
            )
        table = dynamodb.Table('test-rider-profile')
        # PB is an incomplete profile (no email): it can still receive a code.
        table.put_item(Item={'profileId': 'PA', 'name': 'Asha', 'email': 'asha@x.test',
                             'personalCode': 'A001', 'phone': '+911'})
        table.put_item(Item={'profileId': 'PB', 'name': 'Bala'})
        table.put_item(Item={'profileId': 'PC', 'name': 'Chen', 'email': 'chen@x.test'})
        dynamodb.Table(f'test-stack-TourApplicant-{TOUR}').put_item(
            Item={'preRegistrationId': 'P1', 'profileId': 'PB', 'status': 'CONFIRMED'})
        dynamodb.Table(f'test-stack-TourRider-{TOUR}').put_item(
            Item={'riderId': 'R1', 'profileId': 'PA', 'status': 'ACTIVE'})

        import dynamodb_utils
        monkeypatch.setattr(dynamodb_utils, 'TABLES', {})
        monkeypatch.setattr(dynamodb_utils, 'dynamodb', dynamodb)
        yield dynamodb


def _event(groups, path=None, query=None, body=None, method='GET'):
    return {
        'requestContext': {'http': {'method': method}, 'authorizer': {'jwt': {'claims': {
            'sub': 'admin-sub', 'cognito:groups': ','.join(groups)}}}},
        'pathParameters': path or {},
        'queryStringParameters': query,
        'rawPath': 'ignored',
        'body': json.dumps(body) if body is not None else None,
    }


def _search(query=None, groups=('ADMINISTRATOR',)):
    from search_rider_profiles import lambda_handler
    return lambda_handler(_event(list(groups), query=query), None)


def _update(profile_id, code, groups=('ADMINISTRATOR',)):
    from update_personal_code import lambda_handler
    return lambda_handler(_event(list(groups), {'profileId': profile_id},
                                 body={'personalCode': code}, method='PUT'), None)


def _body(response):
    return json.loads(response['body'])


def test_only_administrator_can_use_the_endpoints(profiles):
    for group in ('SUPER_USER', 'HOTEL_STAFF', 'GUEST', 'RIDER'):
        assert _search(groups=(group,))['statusCode'] == 403
        assert _update('PB', 'B002', groups=(group,))['statusCode'] == 403


def test_search_returns_minimal_fields_and_filters(profiles):
    data = _body(_search())['data']
    assert {item['profileId'] for item in data['items']} == {'PA', 'PB', 'PC'}
    assert set(data['items'][0]) == {'profileId', 'name', 'email', 'personalCode',
                                     'updatedAt', 'missingPersonalCode'}

    missing = _body(_search({'missingPersonalCode': 'true'}))['data']['items']
    assert {item['profileId'] for item in missing} == {'PB', 'PC'}
    by_name = _body(_search({'search': 'CHEN'}))['data']['items']
    assert [item['profileId'] for item in by_name] == ['PC']
    by_code = _body(_search({'search': 'a001'}))['data']['items']
    assert [item['profileId'] for item in by_code] == ['PA']
    assert _search({'limit': '500'})['statusCode'] == 400


def test_search_paging(profiles):
    first = _body(_search({'limit': '2'}))['data']
    assert first['count'] == 2 and first['nextToken']
    second = _body(_search({'limit': '2', 'nextToken': first['nextToken']}))['data']
    ids = [item['profileId'] for item in first['items'] + second['items']]
    assert sorted(ids) == ['PA', 'PB', 'PC']
    assert _search({'nextToken': 'not-a-token'})['statusCode'] == 400


def test_search_limited_to_tour_applicants_and_riders(profiles):
    data = _body(_search({'tourId': TOUR}))['data']
    assert [item['profileId'] for item in data['items']] == ['PA', 'PB']


def test_set_code_on_incomplete_profile_and_audit_fields(profiles):
    response = _update('PB', ' b002 ')
    assert response['statusCode'] == 200, response['body']
    assert _body(response)['data']['personalCode'] == 'B002'
    stored = profiles.Table('test-rider-profile').get_item(Key={'profileId': 'PB'})['Item']
    assert stored['personalCode'] == 'B002'
    assert stored['personalCodeUpdatedBy'] == 'admin-sub'
    assert stored['personalCodeUpdatedAt']


def test_format_and_uniqueness(profiles):
    wrong_length = _update('PB', 'B02')
    assert wrong_length['statusCode'] == 400
    bad_chars = _update('PB', 'B-02')
    assert bad_chars['statusCode'] == 400
    duplicate = _update('PB', 'A001')
    assert duplicate['statusCode'] == 409
    assert _body(duplicate)['error']['code'] == 'PERSONAL_CODE_ALREADY_EXISTS'
    assert _update('NOPE', 'B002')['statusCode'] == 404


def test_clear_code(profiles):
    response = _update('PA', None)
    assert response['statusCode'] == 200
    assert _body(response)['data']['missingPersonalCode'] is True
    stored = profiles.Table('test-rider-profile').get_item(Key={'profileId': 'PA'})['Item']
    assert 'personalCode' not in stored


def test_concurrent_change_conflict(profiles, monkeypatch):
    import update_personal_code
    real_get_item = update_personal_code.get_item

    def stale_get_item(table_env, key):
        item = real_get_item(table_env, key)
        # Someone else changes the code after this request read the profile.
        profiles.Table('test-rider-profile').update_item(
            Key={'profileId': 'PA'}, UpdateExpression='SET personalCode = :c',
            ExpressionAttributeValues={':c': 'Z999'})
        return item

    monkeypatch.setattr(update_personal_code, 'get_item', stale_get_item)
    response = _update('PA', 'A002')
    assert response['statusCode'] == 409
    assert _body(response)['error']['code'] == 'PROFILE_CHANGED'
