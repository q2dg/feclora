# Audit findings and verification log

This document records repository-audit observations that should survive beyond an individual chat or review session. It is an engineering work log, not a security certification, release approval, or claim that every execution path has been exhaustively audited.

## Current baseline

- **Branch:** `main`
- **Reviewed commit:** [`a4fd269e0db285d577b4eb9a1e5fd2e75c71f91d`](https://github.com/q2dg/feclora/commit/7859c93ebd4a40d88823f856514ab85f19ef52db)
- **Review date:** 2026-12-24
- **Confirmed defects found in this audit:** seven maintainability/integration defects, all fixed in the reviewed baseline.
- **Open, actionable findings:** none currently established.

A finding is recorded as a defect only when there is a specific affected path, a credible failure mode, and evidence sufficient to distinguish it from an intentional design choice. Hypotheses that lack a concrete reproducer or code path are not promoted to findings.

## Findings

### Confirmed defects

- **AUD-2026-001 — PXE/multicast capability matrix was ambiguous.** `docs/FEATURE-MATRIX.md` described the unattended PXE answer adapter as not being the multicast deployment path, without distinguishing the legacy schema-v2 local restore adapter from schema-v1 shared DeploymentJobs. The implementation and `docs/PXE-UNATTENDED.md` show that schema-v1 jobs are handed to the persistent authenticated Server/Client runtime and support unicast or multicast restore. **Status: fixed** in [`c029918`](https://github.com/q2dg/feclora/commit/c029918ed4cf45b11d3c5fe7c8a3630363ad3031); the matrix now describes both paths separately. No runtime code change was required.
- **AUD-2026-002 — PXE telemetry documentation generalized the legacy HTTP reporter.** `docs/PXE-UNATTENDED.md` and the feature matrix described all PXE restore events as best-effort HTTP reports, although schema-v1 shared DeploymentJobs use the persistent authenticated Client/Server runtime and its TLS control channel, while the local `/var/lib/feclora/pxe/operations.jsonl` journal and `/pxe/report/<job-uuid>` HTTP callback belong to the legacy schema-v2 local restore adapter. **Status: fixed** in [`51517ba`](https://github.com/q2dg/feclora/commit/51517ba35b9db8ab6b520dd73b95bdda9a7fb9d6); both documents now distinguish the reporting paths. No runtime code change was required.

- **AUD-2026-003 — Unused duplicate runtime package manifest and misplaced build-host manifest.** `packages/base.txt` duplicated the explicit runtime package set already consumed from `kickstart/feclora-live.ks`, but no build or installation step read it; its only functional reference was the required-file list in `build/validate.sh`. Meanwhile, `packages/build-host.txt` was consumed only by `build/install-host-deps.sh`. **Status: fixed** in [`7abc2e4`](https://github.com/q2dg/feclora/commit/7abc2e4e7ddb92c3e752e9540c5493396be02c65): removed the duplicate `packages/base.txt` and moved the host list under `build/`. Follow-up consolidation in [`fbf4a51`](https://github.com/q2dg/feclora/commit/fbf4a51d306fedfeedb15f001330d3a87f14106c) inlined the seven host packages into their sole installer, removed `build/host-packages.txt`, and moved the Kickstart to `build/kickstarts/feclora-live.ks`; all defaults, validators, tests and traceability references were updated. The Kickstart remains the single source of truth for Live ISO packages; no ISO runtime package selection was changed.

### Additional confirmed defects

- **AUD-2026-004 — Feature traceability validator retained obsolete package roots.** `build/check_feature_traceability.py` recognized `src/`, `build/`, `kickstart/` and `docs/` as source roots, but the application package had already moved to `feclora/`. As a result, ten rows whose only implementation paths were under `feclora/` failed with “feature needs source and automated-test references”, making `make -f build/Makefile validate` fail in CI. **Status: fixed** in [`c4b38ac`](https://github.com/q2dg/feclora/commit/c4b38ac5d5e9ecdec23ed58e01b1ad2677f3f81e); the validator now recognizes `feclora/` and the current build/docs roots.
- **AUD-2026-005 — GitHub Pages passed a host-only absolute source path into its build container.** `.github/workflows/pages.yml` assembled the site under `$RUNNER_TEMP` and passed `${{ runner.temp }}/feclora-pages` to `actions/jekyll-build-pages`. The action runs in a container where that host path is not mounted at the same absolute location; Jekyll consequently resolved a nonexistent path below `/github/workspace/` and failed during SCSS conversion. **Status: fixed** in [`c4b38ac`](https://github.com/q2dg/feclora/commit/c4b38ac5d5e9ecdec23ed58e01b1ad2677f3f81e); the source is now assembled under `$GITHUB_WORKSPACE/.pages-source` and passed to the action as the workspace-relative `.pages-source` path.

- **AUD-2026-006 — Standalone gettext catalog validator used a removed source root.** `build/export_gettext_catalogs.py` prepended the obsolete `src/` directory to `sys.path`, although the package now lives at repository root in `feclora/`. The project validation wrapper masked this defect by exporting `PYTHONPATH`, but the documented direct command in `po/README.md` failed when run in a clean environment without that variable. **Status: fixed** in [`91f7e34`](https://github.com/q2dg/feclora/commit/91f7e341bf0b822bb0fa3f92acb6c3ad693c346d): the exporter now imports from the repository root and `tests/test_gettext_catalogs.py` checks the documented standalone invocation with `PYTHONPATH` removed.

- **AUD-2026-007 — Build-host dependency regression test matched literal escape sequences.** `tests/test_validation_shell.py::test_build_host_dependencies_have_one_source_of_truth` used a Python string containing literal `\\n` sequences, so it could never match the actual multiline Bash array in `build/install-host-deps.sh`. This caused the required Project validation workflow to fail after the documentation-only commit `4693229`, despite the installer content being correct. **Status: fixed** in [`7859c93`](https://github.com/q2dg/feclora/commit/7859c93ebd4a40d88823f856514ab85f19ef52db): the assertion now uses actual newline characters, matching the file's contents.

### Pending observations

None currently documented as actionable. A general desire to re-check an area is not, by itself, a finding. If a later pass identifies a concrete race, invariant violation, missing test, or reproducible failure, add an entry here with:
- a stable identifier (for example, `AUD-YYYY-NNN`);
- affected files and symbols;
- the triggering conditions and impact;
- evidence (test, trace, CI run, or reproducible steps);
- status, owner/next action where applicable, and the commit at which it was observed.

### Deliberate scope decisions and external acceptance work

These are known project decisions or validation boundaries, not defects raised by this audit:

- PXE clients do not use TLS.
- The HTTP service is not configured for HTTPS.
- The project maintainer handles building the ISO and testing on physical hardware, including BIOS/UEFI behavior and real multi-host multicast networks. Repository inspection and CI do not substitute for those acceptance tests.

Do not reopen these as accidental regressions unless the project requirements change or evidence shows that the implementation differs from the stated decision.

## Review log

Each entry records the scope inspected and the strength of the conclusion. “No defect confirmed” means that no actionable defect was established in that pass; it does not mean that every possible input, platform, or runtime condition was tested.

| Date / baseline | Area reviewed | Result |
|---|---|---|
| 2026-12-23 · `8c5113f` | Restore integrity, image manifests, artifact writing, disk/partition/LVM restore, source safety, deployment journal, PXE admission, UDPcast, validators and CI | No reproducible defect confirmed in the inspected paths. |
| 2026-12-23 · `8c5113f` | GTK4 UI, privileged-operation bridge, callbacks, packaging and gettext integration | No actionable defect confirmed in the inspected paths. |
| 2026-12-23 · `8c5113f` | Build/preflight scripts, dependency manifests, validation harnesses and BIOS/UEFI/PXE boot test assets | No actionable defect confirmed by repository inspection. Physical boot testing was not performed. |
| 2026-12-23 · `8c5113f` | Restore execution, multicast transfer, remote-clone protocol and persistent deployment jobs | No reproducible defect confirmed. Interrupted jobs are recorded for operator inspection; recovery does not automatically resume destructive work. |
| 2026-12-23 · `8c5113f` | Privilege boundaries, systemd services, PXE answer import and translation integration | No actionable defect confirmed in the inspected paths. This was a targeted review, not a formal security audit. |
| 2026-12-23 · `8c5113f` | Remote repositories and credentials: SSHFS, NFS, SMB, S3, mount leases, credential lifecycle and P2V staging | No reproducible defect confirmed in the inspected paths. |
| 2026-12-23 · `8c5113f` | Persistent job creation/import, journal reconstruction, state transitions, start/stop/cancel, reconciliation and client runtime | No reproducible defect confirmed. Reconciliation marks interrupted work failed after explicit operator confirmation; it does not restart writes. |
| 2026-12-23 · `9e10e8d` | PXE integration: DHCP/iPXE handoff, BIOS/UEFI TFTP assets, Live HTTP staging, admission limits, answer validation/publication/revocation, report ingestion and service lifecycle | No reproducible defect confirmed in the inspected paths. Failure paths and publication ordering were inspected; no real PXE network boot or multi-client run was performed. |
| 2026-12-23 · `6c38140` | PXE network boundary: interface/address discovery, dnsmasq/Caddy preflight, temporary firewalld zone creation/adoption/rollback, and runtime service interaction | No actionable defect confirmed in the inspected paths. Validation used repository code and unit-test inspection; firewalld behavior was not exercised on a live host. |
| 2026-12-23 · `c029918` | PXE documentation cross-check against schema-v1/v2 answer dispatch and multicast capability | Found and corrected AUD-2026-001 in the feature matrix; no runtime behavior change. |
| 2026-12-23 · `51517ba` | PXE telemetry documentation cross-check against legacy local restore and persistent shared-job reporting | Found and corrected AUD-2026-002 in the PXE guide and feature matrix; no runtime behavior change. |
| 2026-12-23 · `7abc2e4` | ISO package manifest ownership and references across Kickstart, build scripts and validation | Found and corrected AUD-2026-003: removed the unused duplicate Live package list and moved build-host dependencies under `build/`; no ISO package selection change. |
| 2026-12-23 · `1867f62` | Build-input ownership and Kickstart path consistency | Inlined the single-consumer host package list into its installer, moved the Kickstart into `build/kickstarts/`, and updated references; runtime ISO package selection unchanged. |
| 2026-12-24 · `e340e64` | Current CI failure triage: feature traceability and GitHub Pages container source path | Found AUD-2026-004 and AUD-2026-005 from failing GitHub Actions logs; both corrections committed in `c4b38ac`. |
| 2026-12-24 · `91f7e34` | Direct gettext catalog validation outside the project wrapper | Found and fixed AUD-2026-006: removed the stale `src/` import path and added a clean-environment subprocess regression test. |
| 2026-12-24 · `7859c93` | CI failure triage after installer dependency assertion | Found and fixed AUD-2026-007: the test asserted literal backslash-n text instead of the installer's actual multiline package array. |
| 2026-12-24 · `a4fd269` | Generated manifest/PXE/layout invariants, DeploymentJob↔PXE schema contract, feature traceability and exact-head CI | No additional defect confirmed in the new tests or referenced contracts. The new deterministic input corpus and cross-component contract tests pass in Project validation; CodeQL, documentation link audit and Pages deployment also pass on this exact commit. |

## CI and verification evidence

Historical GitHub Actions results from the earlier audit baseline reported 1,688 tests passing, along with successful ShellCheck, Bash syntax checks, Python compile checks, static validation and CodeQL Python/JavaScript analysis. Those historical results do not describe the current head. On `e340e64`, Project validation failed because the traceability validator rejected the relocated package paths, and the Pages build failed because of its container source path; both causes were corrected in `c4b38ac`. The later `91f7e34` commit fixed the standalone gettext exporter path and added a regression test. Its predecessor validation run exposed a separate test-only failure: the dependency assertion searched for literal escape sequences rather than actual newlines. That assertion was corrected in `7859c93`. On the current reviewed head `a4fd269e0db285d577b4eb9a1e5fd2e75c71f91d`, GitHub Actions reports all four workflows successful: [Project validation](https://github.com/q2dg/feclora/actions/runs/51462685765), [CodeQL](https://github.com/q2dg/feclora/actions/runs/51462685710), [Documentation link audit](https://github.com/q2dg/feclora/actions/runs/51462685762) and [Documentation site](https://github.com/q2dg/feclora/actions/runs/51462685920). The Pages workflow also ran its published-route HTTP checks. This is CI evidence for that exact commit, not a local independent test run.

These are CI results reported by GitHub Actions; the audit did **not** independently run the test suite or `make -f build/Makefile validate` in a local checkout. Nor do these results establish successful ISO boot or hardware/network interoperability.

Additional qualifications:

- The Pages build succeeded, but an independent HTTP check of the published site could not be completed because DNS resolution was unavailable in the audit environment.
- The gettext catalog review checked catalog presence and structural/statistical properties; it was not a native-speaker linguistic review of every translation.
- `msgfmt` reported missing editorial metadata fields (`PO-Revision-Date`, `Last-Translator`, `Language-Team`) in catalogs. No identities or dates were invented to silence those warnings.
- The GitHub API calls used for this review did not provide a reliable result for code-scanning and Dependabot alert inventories. Their alert state is therefore **unknown**, not “clear”.
- No ISO was built or booted, no physical disks were written, and no BIOS/UEFI or real multi-host multicast acceptance test was performed.

## Updating this log

Update this file in the same commit as any audit-driven documentation or code correction where practical. Always record the exact commit reviewed. When an observation is disproved, retain a short disposition rather than silently converting it into a defect. When a defect is fixed, link the fixing commit and add the regression test or verification evidence. Keep intentional design decisions separate from defects and pending findings.
