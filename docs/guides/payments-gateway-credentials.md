# Payment gateway credentials: administrator guide
_Last updated: 2026-12-14_

This guide is for an **Administrator** who stores the payment provider's keys in AWS. No programming is needed. A technical owner does one setup step first.

> **Status:** no real payment provider is connected yet. Until one is, there is nothing to store. The test environments use a built-in mock gateway, which needs [no action from you](#test-environments-nothing-to-do).

```mermaid
flowchart LR
    A[1. Access setup<br/>technical owner, once] --> B[2. Store each credential]
    B --> C[3. Check in Payment settings]
    C --> D[4. Give the provider<br/>the callback address]
    D -. later .-> E[5. Replace a key]
    E --> C
```

## Rules

> **Follow these every time.**
> - Always choose type **SecureString**. **Never use String.**
> - Never send a key or secret by email or chat.
> - Never put a key or secret in app settings (AppConfig) or type it into the management or rider app.
> - Production keys go **only** into the production AWS account. Test keys never go there.
> - After replacing a key, remove the old value ([step 5](#5-replace-a-key-or-secret)).

## Before you start

You need:

- an AWS sign-in that has the credentials access (step 1)
- the environment you are working on: `dev`, `test` or `prod`
- the **region** the platform runs in: **Asia Pacific (Mumbai), `ap-south-1`**
- a sign-in to the payment provider's dashboard
- the name of the provider as the platform knows it (written `<provider>` below), from your technical owner

## 1. One-time access setup (technical owner)

Done once per environment: deploy `cloudformation/payments-credentials-access.yaml` and attach its policy to the Administrator's AWS sign-in ([AWS Deploy Access Setup, Step 9](aws-deploy-access-setup.md#step-9-payment-credentials-access)).

With this access you can **save and replace** credentials but **cannot read them back**. Keep the originals only in the provider's dashboard. If your sign-in also has wider rights (for example full administrator rights), those rights still allow reading.

## 2. Store each credential

Repeat these steps for each row of the [names table](#parameter-names).

1. Sign in to the AWS Console. At the top right, choose the region **Asia Pacific (Mumbai)**.
2. Open **Systems Manager**, then **Parameter Store**, then **Create parameter**.
3. **Name:** copy it exactly from the [names table](#parameter-names), for example `/prod/payments/<provider>/api-key-secret`. A wrong letter means the platform will not find it.
4. **Tier:** Standard.
5. **Type:** SecureString.
6. **KMS key:** `alias/aws/ssm` (the default).
7. **Value:** paste the value from the provider's dashboard. Check there are no spaces before or after it.
8. **Tags:** add these three.

   | Key | Value |
   |---|---|
   | `Project` | `tour-data-api` |
   | `Environment` | `dev`, `test` or `prod` |
   | `feature` | `payments` |

9. Choose **Create parameter**.

_Screenshot 1 (to be added by the technical owner): the Parameter Store list and the Create parameter button._

_Screenshot 2 (to be added by the technical owner): the Create parameter form, filled in, with the value hidden._

## 3. Check in Payment settings

1. In the management app, open **Payment settings**.
2. Make sure the merchant details name the same `<provider>`.
3. The screen shows **Credentials configured ✓** for the active provider and mode.
4. If something is missing, the screen names it. Go back to step 2 and create that one.

The check only confirms that each credential **exists**. It cannot tell whether the value is correct.

_Screenshot 3 (to be added by the technical owner): Payment settings showing the credential status._

## 4. Give the provider the callback address

The provider reports payment results to the platform at this address:

```text
<PaymentCallbackEndpoint>/v1/payments/callbacks/<provider>
```

1. Ask the technical owner for the `PaymentCallbackEndpoint` of your environment. It is in the AWS Console under **CloudFormation**, the stack named after the environment, **Outputs**.
2. In the provider's dashboard, paste the full address into the **webhook** (callback) setting.

## 5. Replace a key or secret

Nothing needs to be redeployed. The platform picks up a new value **within 5 minutes**.

To replace a value, open the parameter in Parameter Store, choose **Edit**, paste the new value and save. If the console does not let you open the parameter, ask the technical owner to use the [command line](#appendix-aws-command-line-technical-operators).

_Screenshot 4 (to be added by the technical owner): the Edit parameter form._

### API key ID and secret

1. In the provider's dashboard, create the new key. Keep the old key active.
2. Edit `api-key-id` and `api-key-secret` with the new values.
3. Wait 5 minutes and check that a payment works.
4. Disable the old key in the provider's dashboard.

### Callback secret

Both the old and the new secret are accepted while you change it.

1. Copy the **current** secret from the provider's dashboard into `callback-secret-previous` (create it the first time, edit it afterwards). Wait 5 minutes.
2. Create the new secret in the provider's dashboard.
3. Edit `callback-secret` with the new value. Wait 5 minutes and check that a payment works.
4. Remove the old value: edit `callback-secret-previous` and paste the **new** secret. The old one is now refused. The technical owner may delete the parameter instead.

If the provider will not show the current secret, ask your technical owner before you start.

## Parameter names

Replace `<env>` with `dev`, `test` or `prod`.

| Name | What it is | When |
|---|---|---|
| `/<env>/payments/<provider>/api-key-id` | API key ID | Always |
| `/<env>/payments/<provider>/api-key-secret` | API key secret | Always |
| `/<env>/payments/<provider>/callback-secret` | Secret that signs the provider's callbacks | Always |
| `/<env>/payments/<provider>/callback-secret-previous` | The secret before the last change | Only while changing the callback secret |

Provider-specific values (the `<provider>` name and where each value is in that provider's dashboard) are added when a provider is chosen:

| Provider | `<provider>` | Where to find the values |
|---|---|---|
| Not chosen yet | — | — |

## Test environments: nothing to do

In `dev` and `test`, payments run in `MOCK` mode against the built-in mock gateway. Its only secret, `/<env>/payments/mock/callback-secret`, is created with a random value by `make deploy-env`, once. It is never created in `prod`.

## Appendix: AWS command line (technical operators)

The same access, without the console. `read -rs` keeps the value off the screen and out of the shell history.

```bash
ENVIRONMENT=prod            # dev, test or prod
PROVIDER=your-provider      # the provider's name in the platform
NAME=api-key-secret         # see Parameter names
read -rs VALUE              # paste the value, then press Enter

# Create (with tags)
aws ssm put-parameter --region ap-south-1 --type SecureString --tier Standard \
  --name "/$ENVIRONMENT/payments/$PROVIDER/$NAME" --value "$VALUE" \
  --tags Key=Project,Value=tour-data-api Key=Environment,Value="$ENVIRONMENT" Key=feature,Value=payments

# Replace an existing value (AWS does not accept tags together with --overwrite)
aws ssm put-parameter --region ap-south-1 --type SecureString --overwrite \
  --name "/$ENVIRONMENT/payments/$PROVIDER/$NAME" --value "$VALUE"

unset VALUE

# List the names that exist (values are not shown)
aws ssm describe-parameters --region ap-south-1 \
  --parameter-filters "Key=Name,Option=BeginsWith,Values=/$ENVIRONMENT/payments/" \
  --query "Parameters[].Name"
```

## Related

- [Payments design](../design/payments.md#security-and-operations)
- [Deployment](deployment.md#payments-nested-stack)
