#!/usr/bin/env bash
# Publish a clean copy of this repo (minus private/) to the public repo.
set -euo pipefail
cd "$(dirname "$0")/.."
MSG="${1:-Update}"
SRC=$(mktemp -d); PUB=$(mktemp -d)
trap 'rm -rf "$SRC" "$PUB"' EXIT
git archive HEAD | tar -x -C "$SRC"
rm -rf "$SRC/private"
if grep -rniE -f private/blocklist.txt "$SRC"; then
  echo "Personal info found above. Not publishing." >&2; exit 1
fi
git clone -q https://github.com/Alkaboom/campaign-poster.git "$PUB"
find "$PUB" -mindepth 1 -maxdepth 1 ! -name .git -exec rm -rf {} +
cp -a "$SRC/." "$PUB/"
cd "$PUB"
git add -A
if git diff --cached --quiet; then echo "Public repo already up to date."; exit 0; fi
git commit -qm "$MSG"
git push -q origin HEAD
echo "Published: https://github.com/Alkaboom/campaign-poster"
