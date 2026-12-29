#!/usr/bin/env bash
# bb runs this before it removes a worktree. Removes the links of .bb-env-setup.sh, never a folder.
set -euo pipefail
for name in lumicore lumicore-spec; do
    if [[ -L ../$name ]]; then
        rm "../$name"
    fi
done
