# Infrastructure guide
_Last updated: 2026-12-14_

## Ownership

This repository owns and manages **all AWS infrastructure for the entire Cycling Tour Management Platform**, including resources used by both the management and rider apps. This includes both Cognito user pools, API Gateway HTTP APIs, Lambda functions and layers, DynamoDB tables, S3 buckets, EventBridge rules, SQS dead-letter queues, IAM roles, and CloudWatch monitoring. App repositories do not own platform AWS infrastructure.

The primary infrastructure definition is `/template.yaml`. Deployment access is defined separately and created manually by an administrator ([AWS Deploy Access Setup](aws-deploy-access-setup.md)): `cloudformation/github-oidc.yaml` (GitHub OIDC identity provider, one per account) and `cloudformation/deploy-access.yaml` (one stack per environment: least-privilege deploy roles and policies, the SAM artifacts bucket, and the permissions boundary applied to every Lambda execution role through `Globals.Function.PermissionsBoundary` in `template.yaml`), and `cloudformation/consumer-read-access.yaml` (one stack per app per environment: read-only roles the app repositories use to read the [client app configuration](../design/client-configuration.md) parameters). `cloudformation/payments-credentials-access.yaml` (one stack per environment) creates the policy that lets an Administrator [store payment credentials](payments-gateway-credentials.md). Payment resources are in the nested stack `stacks/payments/template.yaml`. Runtime tour-table creation and cleanup are managed by `src/layers/common/tour_provisioning.py` and the scripts in `scripts/`.

## Tagging

The SAM template defines common tags, including `Project`, `Environment`, `Application`, `ManagedBy`, and `SubscriptionId`, and applies resource-specific tags where declared. The `PaymentsStack` nested stack resource tags `SubscriptionId` as `unassigned` when the parameter is empty, because CloudFormation rejects empty stack tag values. `ResourceOwner` is used by selected resources. Runtime-provisioned tour tables are tagged by the provisioning code with project, environment, application, management, and optional subscription metadata. The GitHub OIDC bootstrap stack and each deploy-access stack have their own tags (`Project`, `Environment`, `ManagedBy`, and `Purpose` where supported); IAM managed policies do not support tags.

Payment resources also carry `feature=payments`, so their cost can be reported on its own. EventBridge Scheduler schedules cannot be tagged.

Check `template.yaml`, `stacks/payments/template.yaml`, `cloudformation/github-oidc.yaml`, `cloudformation/deploy-access.yaml`, and `src/layers/common/tour_provisioning.py` when changing tagging behavior; not every AWS resource type supports identical stack-level tag propagation. Review newly added resources for the project and environment tags required for cost attribution.

For cost reports, activate the applicable cost-allocation tags in the AWS Billing console. Use the AWS Resource Groups Tagging API to inspect tagged resources:

```bash
aws resourcegroupstaggingapi get-resources \
  --tag-filters Key=Project,Values=tour-data-api
```

## Monitoring and operations

- Lambda logs are available in CloudWatch Logs. Use `make logs FUNCTION=<LambdaFunctionName>` to tail a function's logs.
- Review Lambda `Invocations`, `Errors`, `Duration`, `Throttles`, and concurrent execution metrics, along with API Gateway request, 4xx/5xx, and latency metrics.
- The template defines CloudWatch alarms for notification push sender and hotel-upload processing failures. Inspect those alarms and `PushSenderDlq` when async delivery or processing fails.
- `PaymentsStack` defines seven alarms for payment failures; see [Security and operations](../design/payments.md#security-and-operations). Payment functions log one JSON object per line.
- No alarm has a notification action. Check them in the CloudWatch console.
- Hotel upload outcomes and row-level validation errors are stored in upload status records; clients poll the upload-status API.
- Notification push credentials are stored as SSM SecureString parameters. Follow the [deployment guide](deployment.md#after-deployment-notification-push-setup) to configure and rotate them.
- Log retention should be reviewed against account requirements and cost. Do not assume a retention period unless it is explicitly configured for the resource.

## Cost management

Costs vary by account, region, traffic, retained data, logging volume, and S3 transfer. Monitor actual usage with AWS Cost Explorer and the Billing console instead of treating an estimate as a fixed charge.

Primary cost controls:

- DynamoDB tables use on-demand billing in the SAM template and runtime provisioning definitions.
- Keep tour-specific tables only while needed; use the tour archive and cleanup workflows deliberately and retain exports according to the data-retention policy.
- Set an appropriate CloudWatch Logs retention policy for deployed environments and avoid verbose or sensitive log output.
- Review S3 object retention, uploads, and data transfer. The artifact and rider-photo buckets are private; hotel allocation uploads also use the artifact bucket.
- Use resource tags to compare usage by project, environment, and subscription where applicable.
- Review Lambda duration/memory, API request volume, and asynchronous retry/DLQ metrics before changing resource settings.

Payments:

- The status poller is invoked every minute (about 43,000 invocations a month per environment) and the settlement fetch every hour. Both return early when nothing is due.
- `PaymentLookup`, `PaymentReconciliation` and each tour's `Payment` table use on-demand billing.
- Each environment adds seven alarms and four custom metrics (`tour-data-api/Payments`). CloudWatch's free tier counts alarms and metrics per account, so environments that share an account can exceed it; check the current CloudWatch prices.

See [Data model](../design/data-model.md) for table scope and [Deployment](deployment.md) for environments and resource setup.
