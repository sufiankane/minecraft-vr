# 0015. Pinned CI inputs

- Status: proposed
- Date: 2026-12-31
- Deciders: repository owner
- Consulted: none
- Informed: contributors

ADR number 0014 stays reserved for the S8 feasibility decision
([`docs/questions/S8-HIL.md`](../questions/S8-HIL.md)). This record stays
`proposed` until hosted CI, Nightly and Negative gates have proved it.

## Context and problem statement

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

## Links

- Dossier section(s): 0 rule 2, 4.3.
- Related ADRs: `ADR-0005`.
