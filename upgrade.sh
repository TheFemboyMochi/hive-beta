#!/usr/bin/env bash
# One-line upgrade for Hive installs that have no update button yet (v0.1, v0.2).
# Run it inside your Hive folder:
#
#   curl -fsSL https://raw.githubusercontent.com/TheFemboyMochi/hive-beta/main/upgrade.sh | bash
#
# Keeps your .env, config.toml, User.md, terms.txt, memory (data) and personas.
set -euo pipefail
repo="TheFemboyMochi/hive-beta"
root="${1:-$PWD}"
if [ ! -d "$root/src/jarvis" ] || [ ! -x "$root/.venv/bin/python" ]; then
  echo "$root is not a Hive folder. cd into your Hive folder and run this again."
  exit 1
fi
if [ -d "$root/.git" ]; then
  echo "This Hive is a git clone: updating with git pull."
  git -C "$root" pull --ff-only
  "$root/.venv/bin/python" -m pip install --quiet -e "$root"
  exit 0
fi
script="$(mktemp --suffix=.py)"
trap 'rm -f "$script"' EXIT
curl -fsSL "https://raw.githubusercontent.com/$repo/main/src/jarvis/update.py" -o "$script"
"$root/.venv/bin/python" "$script" "$root" --repo "$repo"
