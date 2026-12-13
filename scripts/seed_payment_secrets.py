#!/usr/bin/env python3
"""Create the mock payment gateway's callback signing secret (dev and test).

The secret is a random value in SSM SecureString /<stack>/payments/mock/callback-secret.
It is created once, never overwritten and never printed. Stacks whose allowed payment
modes do not include MOCK are skipped, and prod is refused.
"""

import argparse
import secrets
import sys

import boto3
from botocore.exceptions import ClientError

PROD = "prod"


def _stack_parameters(cloudformation, stack_name):
    stack = cloudformation.describe_stacks(StackName=stack_name)["Stacks"][0]
    return {
        entry["ParameterKey"]: entry["ParameterValue"]
        for entry in stack.get("Parameters", [])
    }


def seed_mock_secret(ssm, stack_name):
    """Create the secret unless it exists. Returns True when it was created."""
    name = f"/{stack_name}/payments/mock/callback-secret"
    try:
        ssm.put_parameter(
            Name=name,
            Description="Signing secret of the mock payment gateway",
            Value=secrets.token_urlsafe(32),
            Type="SecureString",
            Overwrite=False,
            Tags=[
                {"Key": "Project", "Value": "tour-data-api"},
                {"Key": "Environment", "Value": stack_name},
                {"Key": "feature", "Value": "payments"},
            ],
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ParameterAlreadyExists":
            raise
        print(f"Kept existing {name}")
        return False
    print(f"Created {name}")
    return True


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Create the mock gateway secret")
    parser.add_argument("--stack-name", required=True, help="Stack name, e.g. dev")
    parser.add_argument("--region", default="ap-south-1", help="AWS region")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if args.stack_name == PROD:
        sys.exit("error: the mock gateway secret is never created for prod")

    cloudformation = boto3.client("cloudformation", region_name=args.region)
    parameters = _stack_parameters(cloudformation, args.stack_name)
    if parameters.get("Environment") == PROD:
        sys.exit("error: the mock gateway secret is never created for prod")
    if "MOCK" not in parameters.get("PaymentAllowedModes", "").split(","):
        print("MOCK is not an allowed payment mode of this stack; nothing to do")
        return

    seed_mock_secret(boto3.client("ssm", region_name=args.region), args.stack_name)


if __name__ == "__main__":
    main()
