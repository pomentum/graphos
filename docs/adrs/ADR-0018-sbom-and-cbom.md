# ADR-0018: An SBOM with every published image, and a CBOM kept by a test

- **Status:** Accepted (2026-12-06); attaching the files by hand superseded by ADR-0020 (2026-12-07)
- **Scope:** the image workflow, the release's files, a file in the service
- **Related:** ADR-0016 (what a release ships), `docs/guide/development.md`

## Context

Whoever runs graphos can be asked what is in it: which packages and versions an image
holds (an SBOM), and which cryptography the software uses (a CBOM). The published images
carried a build provenance attestation and no SBOM; no list of the cryptography existed.
The service declares version ranges, not a lock file, so only the built image knows the
versions that ship. The web UI's JavaScript is bundled into static files, which a scan of
its image cannot see as packages.

## Decision

- **Images:** the publish job builds each platform with `sbom: true`, so BuildKit attaches an
  SPDX SBOM attestation to what it pushes.
- **Release files:** the merge job reads those SBOMs back, fails when one is missing or empty,
  and uploads them as run artifacts (`sbom-api`, `sbom-ui`, kept 90 days) with the service's
  CBOM and a CycloneDX SBOM of the UI's runtime JavaScript (`npm sbom` over the lock file).
  The owner attaches them to the GitHub release by hand; CI gets no permission to edit
  releases.
- **CBOM:** `services/graphos/cbom.cdx.json`, CycloneDX 1.6, one entry per algorithm with
  what it is for and where it is called. `tests/test_cbom.py` reads the source and fails
  when the calls and the file differ, in either direction.

## Decision options

- **A scanner step of our own (Syft) after the build** — left: BuildKit does the same where
  the image is built, and the result travels with the image.
- **A generated CBOM (CBOMkit, cdxgen)** — left: another tool in CI, results to correct by
  hand, and nothing that says what a call is for. The service's own calls are few.
- **Failing a build on known vulnerabilities** — not part of this decision.

## Evidence

The source holds 14 algorithms at 45 places, all read for this decision. The test fails on
an unlisted call. `npm sbom` over the UI's lock file lists 90 runtime components. The
image SBOM step has not run yet: it runs only when images are published.

## Consequences

- A new or removed cryptographic call changes `cbom.cdx.json` in the same commit.
- The CBOM covers the service's own calls only: not TLS, and not what libraries,
  PostgreSQL, nginx or the base images do inside. It says so.
- The published SBOMs tell anyone which versions ship, as for any open image.
- BuildKit pulls its SBOM scanner image during the publish job.
- Releases before the next publish have no SBOM.

## Acceptance

The next publish attaches SBOMs to both images and uploads `sbom-api` and `sbom-ui`;
`tests/test_cbom.py` passes in CI.
