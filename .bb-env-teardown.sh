#!/usr/bin/env bash
# bb runs this before it removes a worktree. Removes the links that .bb-env-setup.sh has made, if
# they are still the same.
set -euo pipefail
made=$(git rev-parse --path-format=absolute --git-dir)/bb-links
[[ -f $made ]] || exit 0
while IFS=$'\t' read -r name source; do
    if [[ -L ../$name && $(readlink "../$name") == "$source" ]]; then
        unlink "../$name"
    fi
done <"$made"
unlink "$made"
