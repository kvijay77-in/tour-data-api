"""The API reference's "Function name" column must match the SAM templates."""

import os
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
API_REFERENCE = ROOT / "docs/design/api-reference.md"
TEMPLATES = ("template.yaml", "stacks/payments/template.yaml")


class CloudFormationLoader(yaml.SafeLoader):
    """Safe YAML loader that ignores CloudFormation intrinsic tags."""


CloudFormationLoader.add_multi_constructor("!", lambda loader, suffix, node: None)


def _route(method, path):
    """Route key that ignores path parameter names."""
    return method.upper(), re.sub(r"\{[^}]*\}", "{}", path)


def _template_routes():
    """Map each HTTP API route to the handler files declared for it."""
    routes = {}
    for template in TEMPLATES:
        document = yaml.load((ROOT / template).read_text(), Loader=CloudFormationLoader)
        for resource in document["Resources"].values():
            if resource.get("Type") != "AWS::Serverless::Function":
                continue
            properties = resource["Properties"]
            for event in (properties.get("Events") or {}).values():
                if event["Type"] != "HttpApi":
                    continue
                module = properties["Handler"].rsplit(".", 1)[0].replace(".", "/")
                handler = os.path.normpath(
                    os.path.join(
                        os.path.dirname(template), properties["CodeUri"], f"{module}.py"
                    )
                )
                route = _route(
                    event["Properties"]["Method"], event["Properties"]["Path"]
                )
                routes.setdefault(route, set()).add(Path(handler).as_posix())
    return routes


def _catalog_routes():
    """Map each Endpoint Catalog row to the handler files it links to."""
    section = (
        API_REFERENCE.read_text().split("### Endpoint Catalog")[1].split("\n### ")[0]
    )
    rows = [
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in section.splitlines()
        if line.startswith("|")
    ]
    header = rows[0]
    method, path, function = (
        header.index(n) for n in ("Method", "Path", "Function name")
    )
    routes = {}
    for cells in rows[2:]:  # skip the header and separator rows
        links = re.findall(r"\]\(([^)]+)\)", cells[function])
        files = {Path(os.path.normpath(API_REFERENCE.parent / link)) for link in links}
        route = _route(cells[method], cells[path].strip("`"))
        assert route not in routes, f"Duplicate catalog row: {route}"
        routes[route] = {file.relative_to(ROOT).as_posix() for file in files}
    return routes


def test_endpoint_catalog_function_names_match_templates():
    expected, documented = _template_routes(), _catalog_routes()

    problems = [
        f"No catalog row for {route}" for route in expected.keys() - documented.keys()
    ]
    problems += [
        f"No template route for {route}"
        for route in documented.keys() - expected.keys()
    ]
    problems += [
        f"{route}: catalog {sorted(documented[route])}, template {sorted(expected[route])}"
        for route in expected.keys() & documented.keys()
        if expected[route] != documented[route]
    ]

    assert not problems, "\n".join(sorted(problems))
