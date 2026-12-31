"""Install the pinned clang-format and clang-tidy from the official LLVM Linux release.

The archive is verified against the digest below on every run, whether it was
just downloaded or restored from the CI cache, before anything reads it. Only
the two tools are extracted, into a directory that must not exist yet, and that
directory is published to ``--github-path`` only after both tools report the
pinned version. Any other outcome exits 1. Standard library only, because the
CI job runs this before it sets up Python.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import lzma
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import traceback
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import NamedTuple

TOOLS = ("clang-format", "clang-tidy")

# The line on which each tool states its own version; other lines may name
# versions too, for example the LLVM a tool is based on.
VERSION_FIELDS = {
    "clang-format": r"(?m)^clang-format version (\S+)",
    "clang-tidy": r"(?m)^[ \t]+LLVM version (\S+)",
}


class Pin(NamedTuple):
    version: str
    url: str
    sha256: str


# Reviewed release asset. Changing it is a deliberate edit here, in the cache key
# in .github/workflows/ci.yml and in docs/toolchains.md.
LINUX_X64 = Pin(
    "23.1.2",
    "https://github.com/llvm/llvm-project/releases/download/llvmorg-23.1.2/LLVM-23.1.2-Linux-X64.tar.xz",
    "b5ed9675149cc837c282e9b6962c276c9fa62863d5b2f91537b60848552995b7",
)


class InstallError(Exception):
    """The archive or its tools did not match the pin."""


def download(url: str, destination: Path) -> None:
    """Fetch ``url`` into ``destination``; HTTP error statuses raise."""

    with urllib.request.urlopen(url, timeout=120) as response, destination.open("wb") as output:
        shutil.copyfileobj(response, output, 1 << 20)


def _verify(path: Path, pin: Pin) -> None:
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != pin.sha256:
        raise InstallError(
            f"SHA-256 mismatch for {path} ({path.stat().st_size} bytes) from {pin.url}: "
            f"expected {pin.sha256}, got {actual}"
        )
    print(f"Verified SHA-256 {actual} for {path}", flush=True)


def _obtain(archive: Path, pin: Pin, fetch: Callable[[str, Path], None]) -> None:
    """Leave a verified archive at ``archive``, downloading it only when absent."""

    if archive.exists():
        print(f"Using the existing archive {archive}", flush=True)
        _verify(archive, pin)
        return
    archive.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=archive.parent, suffix=".partial")
    os.close(handle)
    partial = Path(name)
    try:
        print(f"Downloading {pin.url}", flush=True)
        fetch(pin.url, partial)
        _verify(partial, pin)
        partial.replace(archive)
    finally:
        partial.unlink(missing_ok=True)


def _extract(archive: Path, install_dir: Path) -> Path:
    """Extract the two tools and return the one directory that holds both."""

    install_dir.mkdir(parents=True)
    found: dict[str, PurePosixPath] = {}
    # One forward pass: the archive unpacks to many gigabytes, and reading it to
    # the end is what proves that each tool occurs exactly once.
    with tarfile.open(archive, "r|xz") as bundle:
        for member in bundle:
            name = PurePosixPath(member.name)
            if name.name not in TOOLS or name.parent.name != "bin":
                continue
            if name.is_absolute() or ".." in name.parts or not member.isreg():
                raise InstallError(f"unsafe archive member {member.name!r}: a regular file is required")
            if name.name in found:
                raise InstallError(f"ambiguous {name.name}: {found[name.name]} and {name}")
            found[name.name] = name
            bundle.extract(member, path=install_dir, filter="data")
    missing = [tool for tool in TOOLS if tool not in found]
    if missing:
        raise InstallError(f"the archive has no bin/{' or bin/'.join(missing)}")
    directories = {found[tool].parent for tool in TOOLS}
    if len(directories) != 1:
        raise InstallError(f"the tools are in different directories: {sorted(map(str, directories))}")
    return (install_dir / directories.pop()).resolve()


def _probe(tool: Path, version: str) -> None:
    result = subprocess.run([str(tool), "--version"], capture_output=True, text=True, timeout=120, check=False)
    print(f"{tool}\n{result.stdout}{result.stderr}", flush=True)
    if result.returncode != 0 or re.findall(VERSION_FIELDS[tool.name], result.stdout) != [version]:
        raise InstallError(f"{tool} is not version {version} (exit {result.returncode})")


def main(
    argv: Sequence[str] | None = None,
    pin: Pin = LINUX_X64,
    fetch: Callable[[str, Path], None] = download,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--archive", type=Path, required=True, help="compressed archive; downloaded when absent")
    parser.add_argument("--install-dir", type=Path, required=True, help="directory to create for the two tools")
    parser.add_argument("--github-path", type=Path, required=True, help="file that receives the tool directory")
    options = parser.parse_args(argv)
    try:
        _obtain(options.archive, pin, fetch)
        installed = _extract(options.archive, options.install_dir)
        for tool in TOOLS:
            _probe(installed / tool, pin.version)
        with options.github_path.open("a", encoding="utf-8") as output:
            output.write(f"{installed}\n")
    except InstallError as error:
        print(f"::error::ci_llvm: {error}", file=sys.stderr)
        return 1
    except (
        OSError,
        EOFError,
        http.client.HTTPException,
        lzma.LZMAError,
        tarfile.TarError,
        subprocess.SubprocessError,
    ) as error:
        traceback.print_exc()
        print(f"::error::ci_llvm: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(f"Added {installed} to the job path", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
