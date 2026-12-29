#!/usr/bin/env bash
# bb runs this in a new worktree. Links the repositories that this one expects next to it, unless
# the environment has worktrees of them there already.
set -euo pipefail
checkout=$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")
for name in lumicore lumicore-spec; do
    source=$(dirname "$checkout")/$name
    if [[ ! -e ../$name && -d $source ]]; then
        ln -s "$source" "../$name"
    fi
done
