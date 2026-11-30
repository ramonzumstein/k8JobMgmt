#!/usr/bin/env bash
# Test scripts/image-tag.sh on a throwaway copy of application/.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/scripts" "$WORK/application/src/jobapi"
cp "$HERE/../image-tag.sh" "$WORK/scripts/image-tag.sh"
printf 'FROM python:3.12-slim\n' > "$WORK/application/Dockerfile"
printf 'print("v1")\n' > "$WORK/application/src/jobapi/app.py"
tag() { "$WORK/scripts/image-tag.sh"; }

failures=0
assert() { # name command...
  local name="$1"
  shift
  if "$@"; then
    echo "PASS  $name"
  else
    echo "FAIL  $name"
    failures=$((failures + 1))
  fi
}

first="$(tag)"
assert "the tag has the form dev-<12 hex digits>" grep -Eq '^dev-[0-9a-f]{12}$' <<<"$first"
assert "the same files give the same tag" [ "$(tag)" = "$first" ]

mkdir -p "$WORK/application/src/jobapi/__pycache__" "$WORK/application/.pytest_cache"
echo x > "$WORK/application/src/jobapi/__pycache__/app.cpython-312.pyc"
echo x > "$WORK/application/.pytest_cache/state"
assert "caches do not change the tag" [ "$(tag)" = "$first" ]

printf 'print("v2")\n' > "$WORK/application/src/jobapi/app.py"
second="$(tag)"
assert "an edited file changes the tag" [ "$second" != "$first" ]

printf 'print("v1")\n' > "$WORK/application/src/jobapi/app.py"
assert "restoring the file restores the tag" [ "$(tag)" = "$first" ]

echo new > "$WORK/application/src/jobapi/extra.py"
assert "a new file changes the tag" [ "$(tag)" != "$first" ]
rm "$WORK/application/src/jobapi/extra.py"

printf 'FROM python:3.13-slim\n' > "$WORK/application/Dockerfile"
assert "a Dockerfile change changes the tag" [ "$(tag)" != "$first" ]

echo
if [ "$failures" -eq 0 ]; then echo "All image-tag tests passed."; else echo "$failures image-tag test(s) failed."; fi
exit "$failures"
