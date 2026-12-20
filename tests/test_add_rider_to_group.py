"""
Tests for the rider pool PostConfirmation trigger.
"""

# pylint: disable=wrong-import-position

import copy
import logging
import sys
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError

sys.path.insert(0, "src/layers/common")
sys.path.insert(0, "src/functions/users")

import add_rider_to_group


def _event(trigger_source):
    return {
        "triggerSource": trigger_source,
        "userPoolId": "us-east-1_rider",
        "userName": "user-sub-1",
        "request": {"userAttributes": {"email": "rider@example.com"}},
        "response": {},
    }


@pytest.mark.parametrize("trigger_source", add_rider_to_group.TRIGGER_SOURCES)
def test_adds_user_to_rider_group_and_returns_event(trigger_source):
    event = _event(trigger_source)
    with patch.object(add_rider_to_group, "cognito") as cognito:
        result = add_rider_to_group.lambda_handler(copy.deepcopy(event), None)

    assert result == event
    cognito.admin_add_user_to_group.assert_called_once_with(
        UserPoolId="us-east-1_rider", Username="user-sub-1", GroupName="RIDER"
    )


def test_other_trigger_source_is_ignored():
    event = _event("PostConfirmation_Other")
    with patch.object(add_rider_to_group, "cognito") as cognito:
        assert add_rider_to_group.lambda_handler(event, None) is event
    cognito.admin_add_user_to_group.assert_not_called()


def test_cognito_error_is_logged_and_event_returned(caplog, capsys):
    event = _event("PostConfirmation_ConfirmSignUp")
    error = ClientError(
        {"Error": {"Code": "TooManyRequestsException", "Message": "slow down"}},
        "AdminAddUserToGroup",
    )
    with patch.object(add_rider_to_group, "cognito") as cognito:
        cognito.admin_add_user_to_group.side_effect = error
        with caplog.at_level(logging.ERROR):
            result = add_rider_to_group.lambda_handler(event, None)

    assert result is event
    assert "us-east-1_rider" in caplog.text
    assert "user-sub-1" in caplog.text
    assert "rider@example.com" not in caplog.text
    assert add_rider_to_group.FAILURE_METRIC in capsys.readouterr().out
