"""Regression checks for the mandatory CI gates and their pinned inputs."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import re
import subprocess
import sys
import tarfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from xml.etree import ElementTree

import pytest

REPO = Path(__file__).parents[2]
CI_WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"
NIGHTLY_WORKFLOW = REPO / ".github" / "workflows" / "nightly.yml"
PACKAGES_PROPS = REPO / "dotnet" / "Directory.Packages.props"
BUILD_PROPS = REPO / "dotnet" / "Directory.Build.props"
TOOLCHAINS = REPO / "docs" / "toolchains.md"
REQUIREMENTS_CI = REPO / "python" / "requirements-ci.txt"
HELPER = REPO / "scripts" / "ci_llvm.py"
STRYKER_CONFIG = REPO / "dotnet" / "stryker-config.json"
VOXEL_TESTS = REPO / "dotnet" / "tests" / "Voxel.Tests"

VOXEL_MUTATION_POLICY = {
    "project": "src/Voxel/Cubeglass.Voxel.csproj",
    "test-projects": ["tests/Voxel.Tests/Cubeglass.Voxel.Tests.csproj"],
    "mutate": ["**/*.cs", "!**/AssemblyMarker.cs", "!**/IsExternalInit.cs"],
    "thresholds": {"break": 70, "low": 70, "high": 90},
    "reporters": ["json", "cleartext"],
    "ignore-methods": [],
}

REVIEWED_JSON_PIN = "10.0.16"
CACHE_ACTION = "actions/cache@55cc8345863c7cc4c66a329aec7e433d2d1c52a9"
REQUIRED_JOBS = ("cpp-windows", "cpp-linux-asan", "dotnet", "python", "depcheck", "licences")
TOOLS = ("clang-format", "clang-tidy")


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


def _steps(job: str) -> list[str]:
    return re.split(r"(?m)^      - ", job)[1:]


def _helper() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ci_llvm", HELPER)
    assert spec is not None and spec.loader is not None, f"cannot load {HELPER}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _archive(path: Path, members: list[str], links: dict[str, str] | None = None) -> bytes:
    with tarfile.open(path, "w:xz") as bundle:
        for name in members:
            data = f"fixture {name}\n".encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            bundle.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            bundle.addfile(info)
    return path.read_bytes()


def _versions(tool: str) -> str:
    if tool == "clang-tidy":
        return "LLVM (http://llvm.org/):\n  LLVM version 23.1.2\n  Optimized build.\n"
    return "clang-format version 23.1.2 (https://github.com/llvm/llvm-project 0000000)\n"


class _Run:
    """Stand-in for ``subprocess.run`` that records each version probe."""

    def __init__(self, output: Callable[[str], str] = _versions, returncode: int = 0) -> None:
        self.calls: list[list[str]] = []
        self.output = output
        self.returncode = returncode

    def __call__(self, command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        self.calls.append(command)
        return subprocess.CompletedProcess(command, self.returncode, self.output(Path(command[0]).name), "")


class _Fetch:
    """Stand-in for the HTTP download that records each request."""

    def __init__(self, data: bytes) -> None:
        self.calls: list[str] = []
        self.data = data

    def __call__(self, url: str, destination: Path) -> None:
        self.calls.append(url)
        destination.write_bytes(self.data)


def _install(helper: ModuleType, work: Path, archive: Path, fetch: _Fetch, data: bytes) -> int:
    """Run the production entry point with a pin describing the fixture ``data``."""

    pin = helper.Pin("23.1.2", "https://example.invalid/llvm.tar.xz", hashlib.sha256(data).hexdigest())
    arguments = [
        "--archive",
        str(archive),
        "--install-dir",
        str(work / "tools"),
        "--github-path",
        str(work / "github_path"),
    ]
    code = helper.main(arguments, pin=pin, fetch=fetch)
    assert isinstance(code, int)
    return code


def _linux_delivery_errors(job: str) -> list[str]:
    errors: list[str] = []
    rolling = re.search(
        r"apt\.llvm\.org|llvm-snapshot|apt-cache|clang-(?:format|tidy)-\d+|apt(?:-get)? install[^\n]*(?:clang|llvm)",
        job,
    )
    if rolling:
        errors.append(f"active rolling-pool or distro LLVM dependency: {rolling.group(0)}")
    steps = _steps(job)
    helper_steps = [step for step in steps if "scripts/ci_llvm.py" in step]
    if len(helper_steps) != 1 or re.search(r"(?m)^\s*if:", helper_steps[0]):
        errors.append("the pinned helper must run exactly once, on cache miss and hit alike")
    caches = [step for step in steps if "LLVM-23.1.2-Linux-X64.tar.xz" in step and CACHE_ACTION in step]
    if len(caches) != 1 or "restore-keys" in caches[0]:
        errors.append("the archive needs one exact-key cache step without restore keys")
    elif not re.search(r"(?m)^\s*path: \$\{\{ runner\.temp \}\}/\S+/LLVM-23\.1\.2-Linux-X64\.tar\.xz$", caches[0]):
        errors.append("only the compressed archive may be cached, under the runner's temporary area")
    checks = [step for step in steps if 'command -v "$tool"' in step]
    if len(checks) != 1 or '"$LLVM_TOOLS"/*' not in checks[0]:
        errors.append("both tools must be asserted to resolve inside the verified directory")
    if re.search(r"continue-on-error|clang[^\n]*\|\|", job):
        errors.append("a failed tool delivery must not fall back to image clang")
    return errors


def test_no_rolling_pool() -> None:
    assert _linux_delivery_errors(_jobs(_text(CI_WORKFLOW))["cpp-linux-asan"]) == []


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


def _parity_errors(ci: str, version: str, digest: str, toolchains: str, requirements: str) -> list[str]:
    errors: list[str] = []
    for tool in TOOLS:
        if re.findall(rf"(?m)^\| {tool} \| ([^ |]+) \|", toolchains) != [version]:
            errors.append(f"docs/toolchains.md row for {tool} is not {version}")
    jobs = _jobs(ci)
    windows, linux = jobs["cpp-windows"], jobs["cpp-linux-asan"]
    urls = re.findall(r"llvmorg-([\d.]+)/clang\+llvm-([\d.]+)-x86_64-pc-windows-msvc\.tar\.xz", windows)
    if urls != [(version, version)]:
        errors.append(f"Windows archive URL is not {version}")
    if re.findall(r"\$expected = '(\d+(?:\.\d+)+)'", windows) != [version]:
        errors.append(f"the Windows tool assertion does not expect {version}")
    archive_name = f"LLVM-{version}-Linux-X64.tar.xz"
    cached = re.findall(r"(?m)^\s*path: \$\{\{ runner\.temp \}\}/(\S+\.tar\.xz)$", linux)
    if len(cached) != 1 or cached[0].rsplit("/", 1)[-1] != archive_name:
        errors.append(f"the Linux cache path does not name {archive_name}")
    else:
        arguments = re.findall(r'--(archive|install-dir|github-path) "([^"]*)"', linux)
        if arguments != [
            ("archive", f"$RUNNER_TEMP/{cached[0]}"),
            ("install-dir", f"$RUNNER_TEMP/llvm-{version}"),
            ("github-path", "$GITHUB_PATH"),
        ]:
            errors.append(f"the Linux helper arguments do not match the cache path and version: {arguments}")
    if f'"$RUNNER_TEMP/llvm-{version}/LLVM-{version}-Linux-X64/bin"' not in linux:
        errors.append("the Linux resolution assertion does not name the installed directory")
    windows_digest = re.findall(r"\$expected = '([0-9a-f]{64})'", windows)
    windows_key = re.findall(r"key: llvm-([\d.]+)-win64-([0-9a-f]{12})\n", windows)
    if len(windows_digest) != 1 or windows_key != [(version, windows_digest[0][:12])]:
        errors.append("Windows cache key does not match its version and archive digest")
    linux_key = re.findall(r"key: llvm-([\d.]+)-linux-x64-([0-9a-f]{12})\n", linux)
    if linux_key != [(version, digest[:12])]:
        errors.append("Linux cache key does not match the helper's version and archive digest")
    if windows_digest == [digest]:
        errors.append("the Windows and Linux archives are distinct and need distinct digests")
    if not re.search(rf"(?m)^clang-format=={re.escape(version)} \\\n\s+--hash=sha256:", requirements):
        errors.append(f"requirements-ci.txt does not hash-pin clang-format {version}")
    return errors


def test_platform_pin_parity() -> None:
    pin = _helper().LINUX_X64
    ci, toolchains, requirements = _text(CI_WORKFLOW), _text(TOOLCHAINS), _text(REQUIREMENTS_CI)
    version, digest = pin.version, pin.sha256
    assert version == "23.1.2"
    assert f"llvmorg-{version}/LLVM-{version}-Linux-X64.tar.xz" in pin.url
    assert _parity_errors(ci, version, digest, toolchains, requirements) == []

    windows_digest = re.findall(r"\$expected = '([0-9a-f]{64})'", ci)[0]
    broken = {
        "tool row": (ci, version, digest, toolchains.replace("| clang-tidy | 23.1.2", "| clang-tidy | 23.1.3"), requirements),
        "Windows version": (ci.replace("llvmorg-23.1.2/clang+", "llvmorg-23.1.3/clang+"), version, digest, toolchains, requirements),
        "Linux version": (ci, "23.1.3", digest, toolchains, requirements),
        "Windows key": (ci.replace(f"win64-{windows_digest[:12]}", "win64-000000000000"), version, digest, toolchains, requirements),
        "Linux key": (ci.replace(f"linux-x64-{digest[:12]}", "linux-x64-000000000000"), version, digest, toolchains, requirements),
        "shared digest": (ci, version, windows_digest, toolchains, requirements),
        "wheel": (ci, version, digest, toolchains, requirements.replace("clang-format==23.1.2", "clang-format==23.1.3")),
    }
    for name, old, new in (
        ("Windows assertion", "$expected = '23.1.2'", "$expected = '23.1.3'"),
        ("archive argument", '--archive "$RUNNER_TEMP/llvm-archive/LLVM-23.1.2', '--archive "$RUNNER_TEMP/llvm-archive/LLVM-23.1.3'),
        ("install directory", '--install-dir "$RUNNER_TEMP/llvm-23.1.2"', '--install-dir "$RUNNER_TEMP/llvm-23.1.3"'),
        ("GitHub path", '--github-path "$GITHUB_PATH"', '--github-path "$GITHUB_ENV"'),
        ("resolved directory", '"$RUNNER_TEMP/llvm-23.1.2/LLVM', '"$RUNNER_TEMP/llvm-23.1.3/LLVM'),
    ):
        broken[name] = (ci.replace(old, new), version, digest, toolchains, requirements)
    for name, arguments in broken.items():
        assert arguments != (ci, version, digest, toolchains, requirements), name
        assert _parity_errors(*arguments), name


def test_bad_digest_never_extracts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    helper = _helper()
    data = _archive(tmp_path / "good.tar.xz", [f"LLVM/bin/{tool}" for tool in TOOLS])
    flipped = data[:-1] + bytes([data[-1] ^ 0x01])
    opened: list[object] = []
    run = _Run()
    monkeypatch.setattr(helper.tarfile, "open", lambda *args, **kwargs: opened.append(args))
    monkeypatch.setattr(helper.subprocess, "run", run)

    for path, cached in (("cold", None), ("warm", flipped)):
        work = tmp_path / path
        work.mkdir()
        archive = work / "llvm.tar.xz"
        if cached is not None:
            archive.write_bytes(cached)
        fetch = _Fetch(flipped)
        assert _install(helper, work, archive, fetch, data) == 1, path
        assert len(fetch.calls) == (1 if cached is None else 0), path
        assert opened == [] and run.calls == [], path
        assert not (work / "github_path").exists() and not (work / "tools").exists(), path
        # A rejected download must never become the file the cache step saves.
        assert archive.exists() is (cached is not None), path


def test_cache_hit_revalidates_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    helper = _helper()
    members = [f"LLVM/bin/{tool}" for tool in TOOLS]
    data = _archive(tmp_path / "good.tar.xz", [*members, "LLVM/bin/clang-tidy-extra", "LLVM/lib/libLLVM.a"])
    archive = tmp_path / "cache" / "llvm.tar.xz"
    for path, downloads in (("cold", 1), ("warm", 0)):
        work = tmp_path / path
        work.mkdir()
        run, fetch = _Run(), _Fetch(data)
        monkeypatch.setattr(helper.subprocess, "run", run)
        assert _install(helper, work, archive, fetch, data) == 0, path
        assert len(fetch.calls) == downloads, path
        installed = (work / "tools" / "LLVM" / "bin").resolve()
        assert run.calls == [[str(installed / tool), "--version"] for tool in TOOLS], path
        assert (work / "github_path").read_text(encoding="utf-8") == f"{installed}\n", path
        assert sorted(file.name for file in (work / "tools").rglob("*") if file.is_file()) == sorted(TOOLS), path

    outside = tmp_path / "outside-clang-tidy"
    outside.write_text("not from the archive\n", encoding="utf-8")
    broken: dict[str, tuple[list[str], dict[str, str]]] = {
        "absent tidy": (members[:1], {}),
        "two candidates": ([*members, "other/bin/clang-tidy"], {}),
        "split directories": ([members[0], "other/bin/clang-tidy"], {}),
        "link outside the root": (members[:1], {"LLVM/bin/clang-tidy": str(outside)}),
        "relative escape": (members[:1], {"LLVM/bin/clang-tidy": "../../../outside-clang-tidy"}),
        "path traversal": ([members[0], "../bin/clang-tidy"], {}),
    }
    for name, (files, links) in broken.items():
        work = tmp_path / name
        work.mkdir()
        data = _archive(work / "llvm.tar.xz", files, links)
        run = _Run()
        monkeypatch.setattr(helper.subprocess, "run", run)
        assert _install(helper, work, work / "llvm.tar.xz", _Fetch(data), data) == 1, name
        assert run.calls == [] and not (work / "github_path").exists(), name


def test_version_is_exact_and_multiline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    helper = _helper()
    data = _archive(tmp_path / "good.tar.xz", [f"LLVM/bin/{tool}" for tool in TOOLS])

    def install(name: str, run: _Run) -> int:
        work = tmp_path / name
        work.mkdir()
        monkeypatch.setattr(helper.subprocess, "run", run)
        code = _install(helper, work, tmp_path / "good.tar.xz", _Fetch(data), data)
        assert (work / "github_path").exists() is (code == 0), name
        return code

    second_line = _versions("clang-tidy")
    assert "\n  LLVM version 23.1.2\n" in second_line
    assert install("second line", _Run()) == 0
    format_line = _versions("clang-format")
    wrong_field = {
        "suffixed format": ("clang-format", format_line.replace("23.1.2", "23.1.2_1")),
        "other format": ("clang-format", "clang-format version 23.1.3\n  based on LLVM version 23.1.2\n"),
        "other tidy": ("clang-tidy", second_line.replace("23.1.2", "23.1.3") + "  based on clang version 23.1.2\n"),
        "unindented tidy": ("clang-tidy", "built against LLVM version 23.1.2\n"),
    }
    for name, (broken_tool, text) in wrong_field.items():

        def reported(tool: str, broken_tool: str = broken_tool, text: str = text) -> str:
            return text if tool == broken_tool else _versions(tool)

        assert install(name, _Run(reported)) == 1, name
    for index, bad in enumerate(("23.1.20", "123.1.2", "23.1.2.1", "23.1.2rc1", "23.1.2_1", None)):

        def output(tool: str, bad: str | None = bad) -> str:
            if tool != "clang-tidy":
                return _versions(tool)
            return "" if bad is None else second_line.replace("23.1.2", bad)

        assert install(f"bad {index}", _Run(output)) == 1, bad
    assert install("nonzero exit", _Run(returncode=1)) == 1


def _gate_errors(ci: str, nightly: str) -> list[str]:
    errors: list[str] = []
    jobs = _jobs(ci)
    commands = {
        "cpp-windows": ("ctest --preset ci", "ctest --preset windows-release"),
        "cpp-linux-asan": (
            "ctest --preset linux-asan",
            "ctest --preset linux-tsan",
            "ctest --preset linux-coverage",
            "ctest --preset linux-ci",
            "python -m depcheck coverage --report coverage.cobertura.xml --module core-math --floor 95",
        ),
        "dotnet": ("dotnet build Cubeglass.sln --configuration Release", "python -m depcheck coverage"),
        "python": ("python -m pytest --cov=.",),
        "depcheck": ("python -m depcheck --root .", "python -m depcheck contracts --root ."),
        "licences": ("python -m depcheck licences --root .",),
    }
    skip = re.compile(r"(?m)^    (?:if|continue-on-error):|if:\s*(?:\$\{\{\s*)?false\b|continue-on-error:\s*true")
    for name in REQUIRED_JOBS:
        job = jobs.get(name)
        if job is None:
            errors.append(f"required job {name} is missing")
            continue
        if skip.search(job):
            errors.append(f"required job {name} can be skipped or ignored")
        errors.extend(f"{name} lost: {command}" for command in commands[name] if command not in job)
    compare = _jobs(nightly).get("bench-compare")
    if compare is None or "needs: [bench-cpp, bench-dotnet]" not in compare:
        errors.append("the nightly comparison is missing or no longer needs both suites")
    elif skip.search(compare) or compare.count("python -m depcheck benchregress") != 2:
        errors.append("the nightly comparison is optional or incomplete")
    else:
        formats = ("--format google --prefix cpp", "--format bdn --prefix dotnet")
        errors.extend(f"the nightly comparison lost: {flags}" for flags in formats if flags not in compare)
    return errors


def test_required_gates_survive() -> None:
    ci, nightly = _text(CI_WORKFLOW), _text(NIGHTLY_WORKFLOW)
    assert _gate_errors(ci, nightly) == []

    for name in REQUIRED_JOBS:
        header = f"\n  {name}:\n"
        assert header in ci
        assert _gate_errors(ci.replace(header, f"\n  renamed-{name}:\n"), nightly), name
        assert _gate_errors(ci.replace(header, f"{header}    if: false\n"), nightly), name
    header = "\n  bench-compare:\n"
    assert _gate_errors(ci, nightly.replace(header, "\n  renamed-compare:\n"))
    assert _gate_errors(ci, nightly.replace(header, f"{header}    if: false\n"))
    for command in (
        "ctest --preset windows-release",
        "ctest --preset linux-tsan",
        "ctest --preset linux-coverage",
        "ctest --preset linux-ci",
    ):
        assert command in ci
        assert _gate_errors(ci.replace(command, "echo skipped"), nightly), command
    google, bdn = "--format google --prefix cpp", "--format bdn --prefix dotnet"
    for old, new in ((google, bdn), (bdn, google)):
        assert old in nightly
        assert _gate_errors(ci, nightly.replace(old, new)), old


def _voxel_invocation_errors(nightly: str) -> list[str]:
    """Stryker beside the solution tests every project, so it must start in Voxel.Tests."""

    steps = [step for step in _steps(_jobs(nightly)["mutation"]) if "dotnet stryker" in step]
    if len(steps) != 1:
        return [f"expected one active Stryker step, found {len(steps)}"]
    errors: list[str] = []
    keys = re.findall(r"(?m)^(?:        )?([A-Za-z-]+):", steps[0])
    if sorted(keys) != ["name", "run", "working-directory"]:
        errors.append(f"the Stryker step must have only a name, directory and command, found {keys}")
    found = re.search(r"(?m)^        working-directory: (\S+)$", steps[0])
    directory = (REPO / (found.group(1) if found else "dotnet")).resolve()
    if directory != VOXEL_TESTS or list(directory.glob("*.sln*")):
        errors.append(f"Stryker must start in the Voxel test project, outside solution context: {directory}")
    run = re.search(r"(?m)^        run: (?:>-\n)?(.+(?:\n          .+)*)", steps[0])
    command = run.group(1).split() if run else []
    options = dict(zip(command[2::2], command[3::2], strict=False))
    expected = {
        "--config-file": STRYKER_CONFIG,
        "--test-project": VOXEL_TESTS / "Cubeglass.Voxel.Tests.csproj",
        "--output": REPO / "dotnet" / "StrykerOutput" / "voxel",
    }
    if command[:2] != ["dotnet", "stryker"] or len(command) != 2 + 2 * len(expected) or set(options) != set(expected):
        errors.append(f"the Stryker command must pass exactly {sorted(expected)}: {' '.join(command)}")
        return errors
    errors.extend(
        f"{option} does not resolve to {path}"
        for option, path in expected.items()
        if (directory / options[option]).resolve() != path
    )
    if list(VOXEL_TESTS.glob("*.csproj")) != [expected["--test-project"]] or not STRYKER_CONFIG.is_file():
        errors.append("the Stryker config and the single Voxel test project file must exist")
    return errors


def test_voxel_mutation_runs_from_its_test_project() -> None:
    nightly = _text(NIGHTLY_WORKFLOW)
    assert _voxel_invocation_errors(nightly) == []

    directory = "        working-directory: dotnet/tests/Voxel.Tests\n"
    selection = "--test-project Cubeglass.Voxel.Tests.csproj"
    broken = {
        "solution directory": (directory, ""),
        "other target": (selection, "--test-project ../Mesh.Tests/Cubeglass.Mesh.Tests.csproj"),
        "no CLI selection": (selection, ""),
        "extra filter": (selection, f"{selection} --mutate !**/World.cs"),
        "ignored failure": (selection, f"{selection} || true"),
        "skipped step": (directory, f"{directory}        if: false\n"),
    }
    for name, (old, new) in broken.items():
        assert old in nightly, name
        assert _voxel_invocation_errors(nightly.replace(old, new)), name


def _voxel_policy_errors(config: str, nightly: str) -> list[str]:
    settings = json.loads(config)["stryker-config"]
    errors = [
        f"stryker-config.json changed {key}: {settings.get(key)}"
        for key in sorted(set(settings) | set(VOXEL_MUTATION_POLICY))
        if settings.get(key) != VOXEL_MUTATION_POLICY.get(key)
    ]
    job = _jobs(nightly).get("mutation", "")
    if not re.search(r"(?m)^    timeout-minutes: 120$", job):
        errors.append("the mutation job must exist with a 120 minute limit")
    if re.search(r"(?m)^    (?:if|needs|continue-on-error):|^        (?:if|continue-on-error):", job):
        errors.append("the mutation job can be skipped or its failure ignored")
    return errors


def test_voxel_mutation_policy_is_not_weakened() -> None:
    config, nightly = _text(STRYKER_CONFIG), _text(NIGHTLY_WORKFLOW)
    assert _voxel_policy_errors(config, nightly) == []

    for name, old, new in (
        ("target", "src/Voxel/Cubeglass.Voxel.csproj", "src/Mesh/Cubeglass.Mesh.csproj"),
        ("narrowed glob", '"**/*.cs"', '"**/World.cs"'),
        ("break", '"break": 70', '"break": 60'),
        ("low", '"low": 70', '"low": 60'),
        ("high", '"high": 90', '"high": 80'),
        ("reporter", '"json",', ""),
        ("ignored method", '"ignore-methods": []', '"ignore-methods": ["ToString"]'),
        ("excluded mutations", '"ignore-methods": []', '"ignore-methods": [], "ignore-mutations": ["string"]'),
    ):
        assert old in config, name
        assert _voxel_policy_errors(config.replace(old, new), nightly), name

    header = "\n  mutation:\n"
    assert header in nightly
    for old, new in (
        (header, "\n  renamed-mutation:\n"),
        (header, f"{header}    if: false\n"),
        (header, f"{header}    continue-on-error: true\n"),
        (header + "    name: mutation\n    runs-on: ubuntu-latest\n    timeout-minutes: 120\n", header),
    ):
        assert old in nightly, new
        assert _voxel_policy_errors(config, nightly.replace(old, new)), new
