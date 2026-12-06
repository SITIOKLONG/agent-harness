#!/usr/bin/env bash
# Create a new project profile and drop the .swarm/ contract into a repo.
#
#   scripts/new_project.sh <name> <repo-path>
#
# It creates profiles/<name>/manifest.yaml, <repo>/.swarm/verify.sh and
# <repo>/.swarm/verify.py, and <repo>/AGENTS.md if absent.
set -euo pipefail

if [ $# -lt 2 ]; then
  echo "usage: $0 <name> <repo-path>" >&2
  exit 1
fi

name="$1"
repo="$(cd "$2" && pwd)"
root="$(cd "$(dirname "$0")/.." && pwd)"

mkdir -p "$repo/.swarm" "$root/profiles/$name"
cp "$root/docs/templates/project/.swarm/verify.sh" "$repo/.swarm/verify.sh"
cp "$root/docs/templates/project/.swarm/verify.py" "$repo/.swarm/verify.py"
chmod +x "$repo/.swarm/verify.sh" "$repo/.swarm/verify.py"
[ -f "$repo/AGENTS.md" ] || cp "$root/docs/templates/project/AGENTS.md" "$repo/AGENTS.md"

python3 - "$root/docs/templates/profile.manifest.yaml" "$root/profiles/$name/manifest.yaml" "$name" "$repo" <<'PY'
import sys

src, dst, name, repo = sys.argv[1:]
text = open(src).read().replace("__NAME__", name).replace("__REPO__", repo)
open(dst, "w").write(text)
PY

echo "created:"
echo "  $root/profiles/$name/manifest.yaml"
echo "  $repo/.swarm/verify.sh"
echo "  $repo/.swarm/verify.py"
echo "  $repo/AGENTS.md"
echo
echo "next: edit .swarm/verify.py, run 'bash .swarm/verify.sh smoke' in $repo,"
echo "      then start a run from the dashboard."
