# 0015. Pinned CI inputs

- Status: proposed
- Date: 2026-12-31
- Deciders: repository owner
- Consulted: none
- Informed: contributors

ADR number 0014 stays reserved for the S8 feasibility decision
([`docs/questions/S8-HIL.md`](../questions/S8-HIL.md)). This record stays
`proposed` until hosted CI, Nightly and Negative gates have proved it.

This record covers two inputs: the `System.Text.Json` pin and the delivery of
the pinned LLVM tools to the Linux C++ job.

## Context and problem statement

### System.Text.Json

Two advisories, both rated high, were published against `System.Text.Json`
10.0.0 to 10.0.15:
[GHSA-jhxf-6qff-p2jg](https://github.com/advisories/GHSA-jhxf-6qff-p2jg) and
[GHSA-mr7c-36pq-2g89](https://github.com/advisories/GHSA-mr7c-36pq-2g89). The
central pin was 10.0.12. NuGet audit warnings are errors here (NU1903), so
`Cubeglass.Voxel` failed to restore. That failed the restore of the solution as a
whole and blocked the jobs that depend on it.

Which version restores the build without relaxing the audit? No contract
changes.

## Decision drivers

- Warnings, including audit findings, stay errors, with no suppression.
- Change one dependency at a time so the result is attributable.
- Stay on the 10.0 line that ADR-0005 adopted.

## Considered options

- Pin `System.Text.Json` 10.0.16, the first patched 10.0 release.
- Merge the whole grouped update in pull request 107.
- Suppress NU1903 or turn NuGet audit off.

## Decision outcome

Chosen option: "Pin `System.Text.Json` 10.0.16", because both advisories name it
as the first patched 10.0 version and it moves nothing outside that package's
own dependency graph. The grouped update changes five other pins or tools that
this failure does not require. Suppression would ship a known vulnerability.

With the new pin, the resolved graph of `Cubeglass.Voxel` changes only in
`System.Text.Json`, `System.Text.Encodings.Web`, `System.IO.Pipelines` and
`Microsoft.Bcl.AsyncInterfaces`, each 10.0.12 to 10.0.16.

### Consequences

- Good, because restore and the transitive vulnerability scan pass with the
  audit intact.
- Bad, because the next advisory will stop the build again until the pin is
  reviewed.
- Follow-up: ADR-0005 names 10.0.12 as the version in use at its date; this
  record supersedes that version number only.

## Confirmation

`python/tests/test_ci_recovery.py::test_json_pin` requires exactly one pin at the
reviewed version, warnings as errors, and the transitive JSON scan in
`.github/workflows/nightly.yml`. The nightly `supply-chain` job runs that scan.
`scripts/sync-unity-plugins.ps1` still deliberately leaves
`System.Text.Json.dll` out of the Unity project.

## LLVM tools on the Linux C++ job

### Context and problem statement

`cpp-linux-asan` installed `clang-format-23` and `clang-tidy-23` from
apt.llvm.org at one exact package version. apt.llvm.org stopped offering that
version, and the job failed before compiling.

Where can the job get LLVM 23.1.2 so that the same bytes stay available and are
checked before use?

### Decision drivers

- The tool version stays 23.1.2 on both platforms (TD-037), with no image or
  distro fallback.
- The input does not disappear when a newer build is published.
- Nothing unverified is run, including a file restored from the CI cache.

### Considered options

- The official `llvmorg-23.1.2` Linux release archive, verified by SHA-256.
- Move the apt.llvm.org pin to the version the pool offers now.
- The hash-pinned Python wheels.

### Decision outcome

Chosen option: "the official release archive", because a release asset is not
rotated out when newer builds appear and one reviewed digest covers both tools.
A new apt pin could fail the same way again. `python/requirements-ci.txt` pins
only clang-format, not clang-tidy.

The inputs are:

- Release:
  <https://github.com/llvm/llvm-project/releases/tag/llvmorg-23.1.2>
- Asset: `LLVM-23.1.2-Linux-X64.tar.xz`, 2,013,958,032 bytes
- SHA-256:
  `b5ed9675149cc837c282e9b6962c276c9fa62863d5b2f91537b60848552995b7`, the
  digest GitHub reports for the asset and the one computed from a download

`scripts/ci_llvm.py` holds the URL and digest. The CI cache holds only the
compressed archive, under a key with the version, platform and digest prefix and
no restore keys. The helper verifies the digest on every run, extracts only
`bin/clang-format` and `bin/clang-tidy` into a fresh directory, rejects a missing,
repeated or non-regular member, and publishes the directory only when both tools
report 23.1.2. Both tools need only the C and C++ system libraries and zlib.

#### Consequences

- Good, because the job no longer depends on a rolling package pool or a signing
  key fetched at run time.
- Bad, because a cold cache downloads about 2 GB and every run decompresses the
  whole archive to find the two tools.
- Bad, because the archive takes about a fifth of the default 10 GB repository
  cache allowance.

### Confirmation

`python/tests/test_ci_recovery.py` checks the workflow delivery steps, the pin
parity with `docs/toolchains.md` and the Windows job, and the helper's rejection
of a wrong digest, an unsafe or ambiguous layout and a wrong version. Hosted CI
has not yet run this delivery.

## Links

- Dossier section(s): 0 rule 2, 4.3.
- Related ADRs: `ADR-0005`.
