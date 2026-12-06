#!/usr/bin/env bash
# Attach a version's SBOMs and CBOM to its GitHub release (ADR-0020). The image
# workflow runs this on a version tag, after both images are published.
#
# A release that does not exist yet is created as a draft: the owner writes its
# notes and publishes it. One that exists keeps its notes and gets the files.
#
# Usage: tools/release/attach-sbom.sh <tag> <directory with the files>
# Needs the GitHub CLI, with GH_TOKEN allowed to write the repository's contents.

set -euo pipefail

if (( $# != 2 )); then
    echo "usage: $0 <tag> <directory>" >&2
    exit 2
fi
tag="$1"
dir="$2"
if [[ ! "$tag" =~ ^[0-9]+\.[0-9]+\.[0-9]+([.+-][0-9A-Za-z.-]+)?$ ]]; then
    echo "::error::'$tag' is not a version tag" >&2
    exit 1
fi

# All six or none: a release must not look complete with a file missing.
files=(
    "$dir/graphos-api-$tag-linux-amd64.spdx.json"
    "$dir/graphos-api-$tag-linux-arm64.spdx.json"
    "$dir/graphos-api-$tag.cbom.cdx.json"
    "$dir/graphos-ui-$tag-linux-amd64.spdx.json"
    "$dir/graphos-ui-$tag-linux-arm64.spdx.json"
    "$dir/graphos-ui-$tag-javascript.cdx.json"
)
missing=0
for file in "${files[@]}"; do
    if [[ ! -s "$file" ]]; then
        echo "::error::missing or empty: ${file##*/}" >&2
        missing=1
    fi
done
(( missing == 0 )) || exit 1

if ! gh release view "$tag" >/dev/null 2>&1; then
    gh release create "$tag" --verify-tag --draft --title "$tag" \
        --notes "Draft made by the image workflow with the SBOM and CBOM files. Write the notes from CHANGELOG.md, then publish."
fi
gh release upload "$tag" "${files[@]}" --clobber
echo "attached ${#files[@]} files to the release $tag"
