"""Regression checks for the mandatory CI gates and their pinned inputs."""

from __future__ import annotations

import re
from pathlib import Path
from xml.etree import ElementTree

REPO = Path(__file__).parents[2]
NIGHTLY_WORKFLOW = REPO / ".github" / "workflows" / "nightly.yml"
PACKAGES_PROPS = REPO / "dotnet" / "Directory.Packages.props"
BUILD_PROPS = REPO / "dotnet" / "Directory.Build.props"

REVIEWED_JSON_PIN = "10.0.16"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _jobs(workflow: str) -> dict[str, str]:
    """Split a workflow into ``{job id: block}`` with comment lines removed."""

    jobs: dict[str, str] = {}
    current = ""
    body = workflow.split("\njobs:\n", 1)[1]
    for line in body.splitlines():
        if line.lstrip().startswith("#"):
            continue
        header = re.fullmatch(r"  ([A-Za-z0-9_-]+):\s*", line)
        if header:
            current = header.group(1)
            jobs[current] = ""
        elif current:
            jobs[current] += line + "\n"
    return jobs


def _json_pin_errors(packages: str, build: str, nightly: str) -> list[str]:
    errors: list[str] = []
    versions = [
        element.get("Version")
        for element in ElementTree.fromstring(packages).iter("PackageVersion")
        if element.get("Include") == "System.Text.Json"
    ]
    if versions != [REVIEWED_JSON_PIN]:
        errors.append(f"System.Text.Json must be pinned once at {REVIEWED_JSON_PIN}, found {versions}")
    warnings = [element.text for element in ElementTree.fromstring(build).iter("TreatWarningsAsErrors")]
    if warnings != ["true"] or re.search(r"NoWarn|NuGetAudit|WarningsNotAsErrors", packages + build):
        errors.append("warnings, including NuGet audit findings, must stay errors")
    supply_chain = _jobs(nightly)["supply-chain"]
    scan = "dotnet list dotnet/Cubeglass.sln package --vulnerable --include-transitive --format json >"
    if scan not in supply_chain or "python -m depcheck nuget --report" not in supply_chain:
        errors.append("the nightly job must scan the transitive JSON report")
    return errors


def test_json_pin() -> None:
    packages, build, nightly = _text(PACKAGES_PROPS), _text(BUILD_PROPS), _text(NIGHTLY_WORKFLOW)
    assert _json_pin_errors(packages, build, nightly) == []
    for unapproved in ("10.0.12", "99.0.0"):
        mutated = packages.replace(f'"{REVIEWED_JSON_PIN}"', f'"{unapproved}"')
        assert mutated != packages
        assert _json_pin_errors(mutated, build, nightly), unapproved
