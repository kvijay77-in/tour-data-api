"""Stop a deployment that would remove a nested stack.

CloudFormation deletes a nested stack that the deployed template no longer defines, for
example when deploying from a branch that does not have it yet. The deploy roles may not
delete stacks, so the nested stack is left orphaned and blocks the next deployment of it.

Usage: python scripts/check_nested_stacks.py --config-env default
Set ALLOW_NESTED_STACK_REMOVAL=true to remove a nested stack on purpose.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib

OVERRIDE = "ALLOW_NESTED_STACK_REMOVAL"
NESTED_TYPES = ("AWS::Serverless::Application", "AWS::CloudFormation::Stack")


def template_nested_stacks(template: str) -> set[str]:
    """Logical IDs of the nested stacks in a YAML template.

    Read line by line, so that no YAML package is needed where the deployment runs.
    Expects the two-space indentation used by the templates of this project.
    """
    found, in_resources, logical_id = set(), False, None
    for line in template.splitlines():
        if re.match(r"[A-Za-z]", line):
            in_resources = line.startswith("Resources:")
        elif in_resources:
            resource = re.match(r"  (\w+):\s*(#.*)?$", line)
            if resource:
                logical_id = resource.group(1)
                continue
            kind = re.match(r"    Type:\s*['\"]?([\w:]+)", line)
            if kind and logical_id and kind.group(1) in NESTED_TYPES:
                found.add(logical_id)
    return found


def deployed_nested_stacks(stack_name: str, region: str) -> set[str]:
    """Logical IDs of the nested stacks of the deployed stack; none if it does not exist."""
    result = subprocess.run(
        [
            "aws",
            "cloudformation",
            "list-stack-resources",
            "--stack-name",
            stack_name,
            "--region",
            region,
            "--output",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        if f"Stack with id {stack_name} does not exist" in result.stderr:
            return set()
        raise RuntimeError(result.stderr.strip())
    return {
        resource["LogicalResourceId"]
        for resource in json.loads(result.stdout)["StackResourceSummaries"]
        if resource["ResourceType"] == "AWS::CloudFormation::Stack"
        and resource["ResourceStatus"] != "DELETE_COMPLETE"
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--config-env", required=True, help="samconfig.toml environment"
    )
    parser.add_argument("--config-file", default="samconfig.toml")
    parser.add_argument("--template", default="template.yaml")
    args = parser.parse_args()

    with open(args.config_file, "rb") as config_file:
        config = tomllib.load(config_file)[args.config_env]["global"]["parameters"]
    stack_name, region = config["stack_name"], config["region"]
    with open(args.template, encoding="utf-8") as template_file:
        defined = template_nested_stacks(template_file.read())

    try:
        deployed = deployed_nested_stacks(stack_name, region)
    except (RuntimeError, OSError) as error:
        print(
            f"Could not check the nested stacks of '{stack_name}': {error}",
            file=sys.stderr,
        )
        return 1

    missing = ", ".join(sorted(deployed - defined))
    if not missing:
        print(f"Nested stack check passed for '{stack_name}'.")
        return 0
    if os.environ.get(OVERRIDE) == "true":
        print(f"WARNING: {OVERRIDE}=true, removing from '{stack_name}': {missing}")
        return 0
    print(
        f"Deployment stopped: stack '{stack_name}' has nested stacks that {args.template} "
        f"does not define: {missing}\n"
        "Deploying would remove them. Merge the branch that defines them, then deploy again.\n"
        f"To remove them on purpose, see 'Nested stack check' in docs/guides/deployment.md.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
