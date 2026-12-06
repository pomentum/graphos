# ADR-0020: CI attaches the SBOMs and the CBOM to a version's release

- **Status:** Accepted (2026-12-07)
- **Scope:** the image workflow, GitHub releases
- **Related:** ADR-0018, `docs/guide/development.md`

## Context

ADR-0018 left the release's files to the owner: the workflow uploaded them as run
artifacts, to be downloaded and attached by hand, so that CI needed no permission to
write releases. In practice it is a step to forget, and a release without the files
looks no different until someone looks for them.

## Decision

- On a version tag, once both images are published, a job of the image workflow attaches
  the six files (`tools/release/attach-sbom.sh`) to the tag's GitHub release. All six, or
  the job fails and attaches none.
- A release that does not exist is created as a **draft**. Writing the notes and
  publishing stay with the owner.
- Only that job has `contents: write`. It runs on version tags only, which people with
  write access push.

This supersedes ADR-0018's "attached by hand; CI gets no permission to edit releases".
The rest of ADR-0018 stands.

## Decision options

- **Publish the release from CI** — left: a release is the owner's act, with notes.
- **Keep attaching by hand, with a checklist** — left: the step the owner asked to lose.
- **Attach from each matrix job** — left: two jobs would race to create the release.

## Evidence

The script was run against a stand-in for the GitHub CLI: it refuses a missing file
before calling anything, creates a draft only when there is no release, and attaches the
six files. The job itself runs first on the next version tag.

## Consequences

- A version tag's run has a job that can write the repository's contents.
- After a tag, the release may already exist as a draft: publish that one
  (`gh release edit`) instead of creating another.
- A re-run replaces the files of the same names.

## Acceptance

The next version tag leaves a release holding the six files, as a draft unless the owner
had created it.
