# Email channel requirements
_Last updated: 2026-12-13_

This document is the source of truth for backend requirements for the Email notification channel. It is a generic capability: payments use it first (receipts and refund confirmations), and tour registration and event lifecycle notifications can use it later. See the [payments solution design](../misc/payments-solution-design.md) (§12) for context.

## Channel

- Email is one more delivery channel of the existing notification framework, next to the inbox and push. Business code keeps calling the notification service; it does not send email itself.
- Each notification rule can switch email on or off and name the email template to use. Rules without email settings behave as today.
- Email is optional. The whole channel can be switched off in `AppConfig`, and an environment without email configured must work normally.
- An email failure must never fail the business operation or remove the inbox item.

## Delivery

- Email is sent through Amazon SES in the stack's region.
- Sending is asynchronous through a queue, with retries and a dead-letter queue for messages that keep failing.
- The recipient address is taken from the rider profile (`email`) at send time.
- The sender address, display name and reply-to address are configured in `AppConfig`, per environment and per use case (for example payments and registration).
- The sending domain is verified in SES with DKIM. A configuration set records delivery, bounce and complaint events.

## Templates

- Email templates are kept as configuration, with a subject, an HTML body and a plain-text body, and use the same placeholders as notification rules.
- Templates must not contain secrets. Values inserted into HTML are escaped.
- Payments provide the first templates: payment receipt and refund confirmation.

## Bounces, complaints and suppression

- Hard bounces and complaints add the address to a suppression list. No further email is sent to a suppressed address until an administrator removes it.
- Soft bounces are retried by SES and are not suppressed.

## Privacy and security

- Email addresses are personal data. Logs carry IDs and outcomes only, never the address or the message body.
- Emails contain only what the recipient may see in the app. Payment emails show the masked VPA and the UPI reference, never secrets.

## Operations and cost

- CloudWatch alarms cover send failures, the dead-letter queue and a high bounce or complaint rate.
- In dev and test, SES may stay in its sandbox, where only verified recipient addresses receive email. Moving prod out of the SES sandbox is a one-time manual step, documented in the deployment guide.
- Every new resource carries the project, environment and `feature=email` tags.

See [Notification requirements](notifications.md) and [Payments requirements](payments.md).
