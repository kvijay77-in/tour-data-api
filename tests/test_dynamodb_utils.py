"""Tests for shared DynamoDB helpers."""

import os
import sys

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "src", "layers", "common")
)

import dynamodb_utils  # noqa: E402  pylint: disable=wrong-import-position


def test_batch_get_items_ignores_duplicate_keys(dynamodb_resource, monkeypatch):
    dynamodb_resource.create_table(
        TableName="profiles",
        KeySchema=[{"AttributeName": "profileId", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "profileId", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    ).put_item(Item={"profileId": "p1"})
    monkeypatch.setattr(dynamodb_utils, "dynamodb", dynamodb_resource)
    monkeypatch.setenv("RIDER_PROFILE_TABLE", "profiles")

    items = dynamodb_utils.batch_get_items(
        "RIDER_PROFILE_TABLE", [{"profileId": "p1"}, {"profileId": "p1"}]
    )

    assert items == [{"profileId": "p1"}]
