#!/usr/bin/env bash
# Resolve or download a Spook release for the contract tests.
#   fetch_spook.sh latest              print the newest stable release tag
#   fetch_spook.sh <tag> <directory>   check that release out into <directory>
set -euo pipefail

repo=https://github.com/frenck/spook.git

if [ "${1:-}" = latest ] && [ $# -eq 1 ]; then
  tags=$(git ls-remote --tags --refs --sort=-v:refname "$repo" 'v*')
  # Prereleases such as v7.0.0b1 are left out.
  tag=$(awk -F/ '$NF ~ /^v[0-9]+\.[0-9]+\.[0-9]+$/ && !seen++ { print $NF }' <<<"$tags")
  if [ -z "$tag" ]; then
    echo "No stable Spook release found" >&2
    exit 1
  fi
  echo "$tag"
elif [ $# -eq 2 ] && [[ "$1" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  git init --quiet "$2"
  git -C "$2" fetch --quiet --depth 1 "$repo" "refs/tags/$1"
  git -C "$2" checkout --quiet FETCH_HEAD
else
  echo "Usage: fetch_spook.sh latest | fetch_spook.sh vX.Y.Z <directory>" >&2
  exit 2
fi
