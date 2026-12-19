"""Static checks of the payments nested stack and its wiring into the main stack."""

from pathlib import Path

import pytest
import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode

from foundation import metrics

ROOT = Path(__file__).resolve().parents[1]


class CloudFormationLoader(yaml.SafeLoader):
    """Safe YAML loader that retains CloudFormation intrinsic values."""


def _construct_cloudformation_tag(loader, _tag_suffix, node):
    if isinstance(node, ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, SequenceNode):
        return loader.construct_sequence(node, deep=True)
    if isinstance(node, MappingNode):
        return loader.construct_mapping(node, deep=True)
    raise TypeError(f"Unsupported YAML node: {node}")


CloudFormationLoader.add_multi_constructor("!", _construct_cloudformation_tag)


def _load(relative_path):
    return yaml.load((ROOT / relative_path).read_text(), Loader=CloudFormationLoader)


MAIN = _load("template.yaml")
PAYMENTS = _load("stacks/payments/template.yaml")


def _policy_statements(policy):
    """Inline statements of one entry of a function's `Policies` list."""
    return policy.get("Statement", []) if isinstance(policy, dict) else []


def _function_violations(name, resource, global_tags):
    """Rules every payments function must follow."""
    properties = resource["Properties"]
    violations = []
    policies = properties.get("Policies")
    if not policies:
        violations.append("no explicit policies")
    for policy in policies or []:
        if isinstance(policy, str):
            violations.append(f"managed policy {policy}")
        for statement in _policy_statements(policy):
            actions = statement.get("Action", [])
            actions = [actions] if isinstance(actions, str) else actions
            resources = statement.get("Resource", [])
            resources = resources if isinstance(resources, list) else [resources]
            data_access = any(
                a == "*" or a.startswith(("dynamodb:", "s3:")) for a in actions
            )
            if data_access and "*" in resources:
                violations.append("`*` resource on DynamoDB or S3")
    if {**global_tags, **properties.get("Tags", {})}.get("feature") != "payments":
        violations.append("missing tag feature: payments")
    if name.startswith("MockSimulate") and resource.get("Condition") != "MockAllowed":
        violations.append("mock function without the MockAllowed condition")
    return violations


def test_every_function_follows_the_payments_rules():
    global_tags = PAYMENTS["Globals"]["Function"]["Tags"]
    assert global_tags["feature"] == "payments"
    assert "MockAllowed" in PAYMENTS["Conditions"]
    for name, resource in PAYMENTS["Resources"].items():
        if resource["Type"] == "AWS::Serverless::Function":
            assert not _function_violations(name, resource, global_tags), name


@pytest.mark.parametrize(
    "name, resource, expected",
    [
        ("GetOrderFunction", {"Properties": {}}, "no explicit policies"),
        (
            "GetOrderFunction",
            {
                "Properties": {
                    "Policies": [
                        {"Statement": [{"Action": "dynamodb:GetItem", "Resource": "*"}]}
                    ]
                }
            },
            "`*` resource on DynamoDB or S3",
        ),
        (
            "MockSimulateRiderFunction",
            {"Properties": {"Policies": [{"DynamoDBReadPolicy": {"TableName": "T"}}]}},
            "mock function without the MockAllowed condition",
        ),
    ],
)
def test_rule_check_reports_violations(name, resource, expected):
    assert expected in _function_violations(name, resource, {"feature": "payments"})


def test_main_stack_passes_every_required_parameter():
    passed = set(MAIN["Resources"]["PaymentsStack"]["Properties"]["Parameters"])
    declared = PAYMENTS["Parameters"]
    assert passed <= set(declared)
    assert {name for name, p in declared.items() if "Default" not in p} <= passed


def test_payment_modes_are_restricted_per_environment():
    assert set(MAIN["Rules"]) >= {"ProdAllowsLiveOnly", "NonProdNeverLive"}
    assert (
        MAIN["Parameters"]["PaymentAllowedModes"]["AllowedValues"]
        == PAYMENTS["Parameters"]["PaymentAllowedModes"]["AllowedValues"]
    )


def test_routes_are_on_the_payment_apis():
    routes = {
        (
            event["Properties"]["ApiId"],
            event["Properties"]["Method"],
            event["Properties"]["Path"],
        )
        for resource in PAYMENTS["Resources"].values()
        if resource["Type"] == "AWS::Serverless::Function"
        for event in resource["Properties"].get("Events", {}).values()
        if event["Type"] == "HttpApi"
    }
    assert routes == {
        ("PaymentsRiderApi", "GET", "/v1/payments/config"),
        ("PaymentsMgmtApi", "GET", "/v1/payments/config"),
        ("PaymentsMgmtApi", "GET", "/v1/payments/settings"),
        ("PaymentsMgmtApi", "PUT", "/v1/payments/settings"),
        ("PaymentsMgmtApi", "GET", "/v1/payments/merchant"),
        ("PaymentsMgmtApi", "PUT", "/v1/payments/merchant"),
        ("PaymentsMgmtApi", "PUT", "/v1/tours/{tourId}/payments/enabled"),
        ("PaymentsRiderApi", "POST", "/v1/tours/{tourId}/payments/orders"),
        (
            "PaymentsRiderApi",
            "POST",
            "/v1/tours/{tourId}/payments/orders/{orderId}/attempts",
        ),
        ("PaymentsRiderApi", "GET", "/v1/tours/{tourId}/payments/orders/{orderId}"),
        ("PaymentsRiderApi", "GET", "/v1/tours/{tourId}/payments/me"),
        ("PaymentsRiderApi", "GET", "/v1/payments/me"),
        ("PaymentsRiderApi", "POST", "/v1/payments/mock/simulate"),
        ("PaymentsMgmtApi", "POST", "/v1/payments/mock/simulate"),
        ("PaymentCallbackApi", "POST", "/v1/payments/callbacks/{provider}"),
        ("PaymentsMgmtApi", "POST", "/v1/tours/{tourId}/payments/offline-payments"),
        ("PaymentsMgmtApi", "POST", "/v1/tours/{tourId}/payments/requests"),
        (
            "PaymentsMgmtApi",
            "POST",
            "/v1/tours/{tourId}/payments/requests/{orderId}/cancel",
        ),
        ("PaymentsMgmtApi", "POST", "/v1/tours/{tourId}/payments/reminders"),
        ("PaymentsMgmtApi", "GET", "/v1/tours/{tourId}/payments/summary"),
        ("PaymentsMgmtApi", "GET", "/v1/tours/{tourId}/payments/orders"),
        ("PaymentsMgmtApi", "GET", "/v1/tours/{tourId}/payments/orders/{orderId}"),
        ("PaymentsMgmtApi", "GET", "/v1/tours/{tourId}/payments/export"),
        (
            "PaymentsMgmtApi",
            "POST",
            "/v1/tours/{tourId}/payments/orders/{orderId}/refunds",
        ),
        (
            "PaymentsMgmtApi",
            "POST",
            "/v1/tours/{tourId}/payments/orders/{orderId}/refunds/{refundId}/retry",
        ),
        ("PaymentsMgmtApi", "GET", "/v1/payments/exceptions"),
        ("PaymentsMgmtApi", "POST", "/v1/payments/exceptions/{exceptionId}/resolve"),
        ("PaymentsMgmtApi", "GET", "/v1/payments/settlements"),
        ("PaymentsMgmtApi", "GET", "/v1/payments/settlements/{settlementId}"),
        ("PaymentsMgmtApi", "GET", "/v1/payments/bank-formats"),
        ("PaymentsMgmtApi", "PUT", "/v1/payments/bank-formats/{formatId}"),
        ("PaymentsMgmtApi", "POST", "/v1/payments/bank-uploads"),
        ("PaymentsMgmtApi", "GET", "/v1/payments/bank-uploads"),
        ("PaymentsMgmtApi", "GET", "/v1/payments/bank-uploads/{uploadId}"),
        ("PaymentsMgmtApi", "GET", "/v1/payments/bank-lines"),
        ("PaymentsMgmtApi", "POST", "/v1/payments/bank-lines/{lineId}/match"),
        ("PaymentsMgmtApi", "POST", "/v1/payments/bank-lines/{lineId}/unmatch"),
        ("PaymentsMgmtApi", "POST", "/v1/payments/bank-lines/{lineId}/ignore"),
        ("PaymentsMgmtApi", "GET", "/v1/payments/reconciliation/report"),
    }


# Functions that send notifications also read their length limits.
NOTIFYING = {
    "CreatePaymentOrderFunction",
    "CreatePaymentAttemptFunction",
    "PaymentCallbackFunction",
    "RecordOfflinePaymentFunction",
    "CreatePaymentRefundFunction",
    "RetryPaymentRefundFunction",
    "PaymentStatusPollerFunction",
    "ProcessBankUploadFunction",
    "CreatePaymentRequestsFunction",
    "CancelPaymentRequestFunction",
    "PaymentSettlementFetchFunction",
    "SendPaymentReminderFunction",
}


# Functions that read or write the bank CSV formats.
BANK_FORMATS = {
    "ListBankFormatsFunction",
    "PutBankFormatFunction",
    "PresignBankUploadFunction",
    "ProcessBankUploadFunction",
}


def test_app_config_access_is_limited_to_the_payment_items():
    for name, resource in PAYMENTS["Resources"].items():
        allowed = [["PAYMENT"]] + ([["NOTIFICATION"]] if name in NOTIFYING else [])
        if name in BANK_FORMATS:
            allowed.append(["BANK_CSV_FORMAT"])
        for policy in resource.get("Properties", {}).get("Policies", []):
            for statement in _policy_statements(policy):
                if "AppConfigTableName" in str(statement["Resource"]):
                    condition = statement["Condition"]["ForAllValues:StringEquals"]
                    assert condition["dynamodb:LeadingKeys"] in allowed, name


def test_the_callback_api_is_public_throttled_and_bounded():
    api = PAYMENTS["Resources"]["PaymentCallbackApi"]["Properties"]
    assert "Auth" not in api and "CorsConfiguration" not in api
    assert api["DefaultRouteSettings"] == {
        "ThrottlingBurstLimit": 20,
        "ThrottlingRateLimit": 10,
    }
    function = PAYMENTS["Resources"]["PaymentCallbackFunction"]["Properties"]
    reserved = function["ReservedConcurrentExecutions"]
    # !If [condition, value, AWS::NoValue] as the loader keeps it.
    assert reserved == [
        "ReserveCallbackConcurrency",
        "PaymentCallbackReservedConcurrency",
        "AWS::NoValue",
    ]
    assert MAIN["Parameters"]["PaymentCallbackReservedConcurrency"]["Default"] == 10


def test_every_function_that_applies_a_success_may_await_its_settlement():
    allowed = set()
    for name, resource in PAYMENTS["Resources"].items():
        for policy in resource.get("Properties", {}).get("Policies", []):
            if "SETTLEWAIT#*" in str(_policy_statements(policy)):
                allowed.add(name)
    assert allowed == {
        "CreatePaymentOrderFunction",
        "CreatePaymentAttemptFunction",
        "RecordOfflinePaymentFunction",
        "PaymentCallbackFunction",
        "PaymentStatusPollerFunction",
        "PaymentSettlementFetchFunction",
    }


def test_the_scheduler_may_only_invoke_the_two_jobs():
    resources = PAYMENTS["Resources"]
    role = resources["SchedulerRole"]["Properties"]
    assert role["PermissionsBoundary"].endswith("-lambda-boundary")
    (policy,) = role["Policies"]
    (statement,) = policy["PolicyDocument"]["Statement"]
    assert statement["Action"] == "lambda:InvokeFunction"
    assert statement["Resource"] == [
        "PaymentStatusPollerFunction.Arn",
        "PaymentSettlementFetchFunction.Arn",
    ]
    schedules = {
        item["Properties"]["ScheduleExpression"]: item["Properties"]["Target"]
        for item in resources.values()
        if item["Type"] == "AWS::Scheduler::Schedule"
    }
    assert {key: target["Arn"] for key, target in schedules.items()} == {
        "rate(1 minute)": "PaymentStatusPollerFunction.Arn",
        "rate(1 hour)": "PaymentSettlementFetchFunction.Arn",
    }


def test_only_the_bank_processor_reads_uploads_and_only_the_presigner_writes_them():
    access = {}
    for name, resource in PAYMENTS["Resources"].items():
        for policy in resource.get("Properties", {}).get("Policies", []):
            for statement in _policy_statements(policy):
                if "/bank-uploads/*" in str(statement["Resource"]):
                    access[name] = statement["Action"]
    assert access == {
        "PresignBankUploadFunction": "s3:PutObject",
        "ProcessBankUploadFunction": "s3:GetObject",
    }
    processor = PAYMENTS["Resources"]["ProcessBankUploadFunction"]["Properties"]
    config = processor["EventInvokeConfig"]
    assert config["MaximumRetryAttempts"] == 0
    assert config["DestinationConfig"]["OnFailure"]["Destination"] == (
        "ProcessBankUploadFailureFunction.Arn"
    )


def test_every_notifying_function_may_write_an_inbox():
    for name, resource in PAYMENTS["Resources"].items():
        if resource["Type"] != "AWS::Serverless::Function":
            continue
        statements = str(resource["Properties"]["Policies"])
        writes = "dynamodb:BatchWriteItem" in statements
        assert writes == (name in NOTIFYING), name


def test_the_archive_may_tag_payment_exports_for_their_retention():
    resources = MAIN["Resources"]
    function = resources["ArchiveTourFunction"]["Properties"]
    assert any(
        "s3:PutObjectTagging" in statement["Action"]
        for policy in function["Policies"]
        for statement in _policy_statements(policy)
    )
    bucket = resources["PhotosBucket"]["Properties"]
    (rule,) = [
        rule
        for rule in bucket["LifecycleConfiguration"]["Rules"]
        if rule.get("TagFilters")
    ]
    assert rule["TagFilters"] == [{"Key": "retention", "Value": "payments-8y"}]
    assert rule["ExpirationInDays"] == 2922


def _alarms():
    return {
        name: resource["Properties"]
        for name, resource in PAYMENTS["Resources"].items()
        if resource["Type"] == "AWS::CloudWatch::Alarm"
    }


def test_the_payment_failures_raise_alarms():
    watched = {
        name: (alarm["Namespace"], alarm["MetricName"], alarm["Dimensions"][0]["Value"])
        for name, alarm in _alarms().items()
    }
    custom, parent = "tour-data-api/Payments", "ParentStackName"
    assert watched == {
        "PaymentCallbackSignatureAlarm": (
            custom,
            metrics.CALLBACK_SIGNATURE_FAILURE,
            parent,
        ),
        "PaymentCallbackApiErrorsAlarm": (
            "AWS/ApiGateway",
            "5xx",
            "PaymentCallbackApi",
        ),
        "PaymentsPendingBacklogAlarm": (custom, metrics.PENDING_OLDER_THAN_30M, parent),
        "PaymentsUnknownAttemptsAlarm": (custom, metrics.UNKNOWN_ATTEMPTS, parent),
        "PaymentRefundFailureAlarm": (custom, metrics.REFUND_FAILURE, parent),
        "PaymentSettlementFetchErrorsAlarm": (
            "AWS/Lambda",
            "Errors",
            "PaymentSettlementFetchFunction",
        ),
        "BankUploadProcessorErrorsAlarm": (
            "AWS/Lambda",
            "Errors",
            "ProcessBankUploadFunction",
        ),
    }
    for name, alarm in _alarms().items():
        assert {"Key": "feature", "Value": "payments"} in alarm["Tags"], name


def test_payment_functions_log_json():
    assert PAYMENTS["Globals"]["Function"]["LoggingConfig"] == {"LogFormat": "JSON"}


def test_the_credentials_policy_can_write_but_not_read():
    template = _load("cloudformation/payments-credentials-access.yaml")
    policy = template["Resources"]["PaymentsCredentialsPolicy"]["Properties"]
    statements = policy["PolicyDocument"]["Statement"]
    actions = {}
    for statement in statements:
        assert statement["Effect"] == "Allow"
        found = statement["Action"]
        for action in [found] if isinstance(found, str) else found:
            actions[action] = statement
    assert set(actions) == {
        "ssm:PutParameter",
        "ssm:AddTagsToResource",
        "ssm:ListTagsForResource",
        "ssm:DescribeParameters",
        "kms:Encrypt",
        "kms:GenerateDataKey",
    }
    assert actions["ssm:PutParameter"]["Resource"].endswith(
        "parameter/${Environment}/payments/*"
    )
    assert set(actions["kms:Encrypt"]["Condition"]) == {
        "StringEquals",
        "ForAnyValue:StringEquals",
    }
