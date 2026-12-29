#!/usr/bin/env bash
# bb runs this in a new worktree. Links the repositories that this one expects next to it, unless
# something with that name is there already. The links are noted for .bb-env-teardown.sh.
set -euo pipefail
checkout=$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")
made=$(git rev-parse --path-format=absolute --git-dir)/bb-links
for name in lumicore lumicore-spec; do
    source=$(dirname "$checkout")/$name
    if [[ ! -e ../$name && ! -L ../$name && -d $source ]]; then
        ln -s "$source" "../$name"
        printf '%s\t%s\n' "$name" "$source" >>"$made"
    fi
done
