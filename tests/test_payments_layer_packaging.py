"""The payments layer packages must not collide with anything else unpacked for a Lambda.

`foundation`, `integration` and `gateway` are top-level imports, so no layer dependency and no
package bundled with the Lambda runtime may provide the same names. The common layer must never
import them.
"""

import ast
import re
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

from packaging.requirements import Requirement

LAYERS = Path(__file__).resolve().parents[1] / "src" / "layers"
PAYMENT_PACKAGES = {"foundation", "integration", "gateway"}
REQUIREMENT_FILES = [
    LAYERS / "common" / "requirements.txt",
    LAYERS / "payments" / "requirements.txt",
]

# Top-level packages bundled with the AWS Lambda Python runtime.
LAMBDA_RUNTIME_PACKAGES = {
    "awslambdaric",
    "boto3",
    "botocore",
    "dateutil",
    "jmespath",
    "s3transfer",
    "simplejson",
    "six",
    "snapshot_restore_py",
    "urllib3",
}


def _requirements(path):
    lines = (line.split("#")[0].strip() for line in path.read_text().splitlines())
    return [Requirement(line) for line in lines if line]


def _top_level_names(path):
    """Top-level import names provided by the distributions in a requirements file, with dependencies."""
    pending, seen, names = _requirements(path), set(), set()
    while pending:
        requirement = pending.pop()
        key = re.sub(r"[-_.]+", "-", requirement.name).lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            dist = distribution(requirement.name)
        except PackageNotFoundError as error:
            raise AssertionError(
                f"{requirement.name} is not installed; run `make install-dev`"
            ) from error
        for file in dist.files or []:
            if file.suffix in (".py", ".so", ".pyd"):
                names.add(file.parts[0].split(".")[0])
        for dependency in map(Requirement, dist.requires or []):
            if dependency.marker is None or dependency.marker.evaluate({"extra": ""}):
                pending.append(dependency)
    return names


def test_layer_dependencies_do_not_provide_payment_packages():
    for path in REQUIREMENT_FILES:
        assert not PAYMENT_PACKAGES & _top_level_names(path), path


def test_lambda_runtime_does_not_provide_payment_packages():
    assert not PAYMENT_PACKAGES & LAMBDA_RUNTIME_PACKAGES


def test_payment_packages_exist_in_the_payments_layer():
    for name in [*PAYMENT_PACKAGES, "gateway/mock"]:
        assert (LAYERS / "payments" / name / "__init__.py").is_file(), name


def test_common_layer_does_not_import_payment_packages():
    offenders = []
    for path in (LAYERS / "common").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = [node.module or ""]
            else:
                continue
            offenders += [
                f"{path.name}: {m}"
                for m in modules
                if m.split(".")[0] in PAYMENT_PACKAGES
            ]
    assert not offenders
