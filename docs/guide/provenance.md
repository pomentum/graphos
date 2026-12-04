# Provenance

What can be checked about where this repository's history comes from, and how. It
states facts that outside records or a signature back up, and says plainly what
they do not show. It was written on 2026-12-04.

## 1. The dates

| Fact | Value | Where it comes from |
|---|---|---|
| The GitHub repository was created | 2026-10-02 09:13 UTC | GitHub (`created_at`) |
| First tag, `0.1.0` | 2026-10-02 19:07 +03 | the tag object (annotated, not signed) |
| First release on PyPI the registry still lists | `0.14.12`, 2026-11-08 | PyPI |
| Current release | `0.16.3` | tag, PyPI and `ghcr.io/pomentum/graphos-api` |

The first commit, `df0054135ade8e866080ce87a52450694ca75363`, has **an author date of
2026-05-17 17:50 +03 and a committer date of 17:57 +03**. Those two dates are written
by whoever made the commit, and the commit is not signed. **No outside record backs
them**: the earliest independent record of this repository is GitHub's, on
2026-10-02. This file does not claim that the code existed before that.

## 2. The signed tag on the first commit

On 2026-12-04 the maintainer signed a tag on the first commit with an SSH key that is
registered on GitHub as a signing key:

| | |
|---|---|
| Tag | `first-commit`, pointing at `df0054135ade8e866080ce87a52450694ca75363` |
| Tag date | 2026-12-04 16:39 UTC (the day it was made; it cannot be earlier) |
| Key | `SHA256:k1RAUvfS2oq+7MGag+pHoHLlyd9buXMVhjzmAbD8N2Q` (ED25519) |
| Public key | `ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAY49OW+e++mJg9r9zkewQ9qiHRIARl78YJI15CUX3Td` |

The signature covers the commit's hash, which contains its content and its dates, so
the commit cannot change without breaking it. It shows that the maintainer stood
behind that commit on 2026-12-04. It does not date the commit.

To check it yourself:

```bash
git fetch origin tag first-commit
echo 'zandinux@users.noreply.github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAY49OW+e++mJg9r9zkewQ9qiHRIARl78YJI15CUX3Td' > allowed_signers
git -c gpg.ssh.allowedSignersFile=allowed_signers tag -v first-commit
```

GitHub also shows the tag as verified. The release tags `0.1.0` to `0.16.3` are
annotated and **not signed**; they stay as they are and are not recreated.

## 3. Independent records of the history as of 2026-12-04

- **Software Heritage** holds a complete copy of the repository: snapshot
  `swh:1:snp:6905ddba0f118500fb79eeaed96d068cc99ae439`, visited
  2026-12-04 16:47 UTC (save request 2725524). It contains `main` at `7865771`, the
  `first-commit` tag and the release tags.
  <https://archive.softwareheritage.org/swh:1:snp:6905ddba0f118500fb79eeaed96d068cc99ae439>
- **OpenTimestamps** proofs of a manifest of the root commit, `main`, all tags and the
  archive snapshot: [`docs/provenance/graphos-manifest-v2-2026-12-04.txt`](../provenance/graphos-manifest-v2-2026-12-04.txt),
  SHA-256 `5288d4d478169c4a83907f8b1a516f2a516455cdeba60b5f16f7c37a241b16b7`, with its proof
  [`.ots`](../provenance/graphos-manifest-v2-2026-12-04.txt.ots). The proof was
  submitted on 2026-12-04 and **was still waiting for Bitcoin confirmation when this was
  written**; the committed copy is replaced by the completed one once it is. Check it
  with `ots verify` or at <https://opentimestamps.org>.

Each of these shows that the history existed in that form by its date, not before.

## 4. Protection

Since 2026-12-04, two rulesets with no bypass list apply: `main` cannot be
force-pushed or deleted, and no tag can be deleted, moved or updated. Before that date
`main` could not be force-pushed except by an organisation admin, and tags had no
protection. Pull requests to `main` are required, with an administrator bypass.

## 5. What this does not show

- That anything was written on 2026-05-17, or at any time before 2026-10-02.
- Who wrote the code beyond what the commits and the signed tag say.
- That the history was never changed before the records in §3 were made.
