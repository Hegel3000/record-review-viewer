#!/usr/bin/env bash
# Build the password-protected website of the record reviews and publish it with GitHub Pages.
#
#   build/publish_site.sh path/to/config.json
#
# The website is written to $SITE_DIR (default ~/record-review-site) and pushed to the GitHub
# repository record-review-site of the logged-in gh account. That repository holds only the latest
# build: each publish REPLACES its history, so old encrypted copies do not pile up.
# build_site.py asks for the password (or reads RECORDS_SITE_PASSWORD).
set -euo pipefail

config="${1:?usage: build/publish_site.sh path/to/config.json}"
here="$(cd "$(dirname "$0")/.." && pwd)"
out="${SITE_DIR:-$HOME/record-review-site}"
py="${PYTHON:-$here/.venv/bin/python}"
[ -x "$py" ] || py=python3
owner="$(gh api user --jq .login)"
id="$(gh api user --jq .id)"
repo="record-review-site"
description="Password-protected website of a record review collection (encrypted in the browser)"

# Never overwrite a repository of that name which this script did not make.
if found="$(gh repo view "$owner/$repo" --json description --jq .description 2>/dev/null)"; then
  [ "$found" = "$description" ] || { echo "$owner/$repo exists and is not this website; stopping." >&2; exit 1; }
  exists=yes
else
  exists=no
fi

"$py" "$here/build/build_site.py" "$config" "$out"

cd "$out"
rm -rf .git
git init -q -b main
git add -A
git -c user.name="$owner" -c user.email="$id+$owner@users.noreply.github.com" commit -qm "Publish encrypted archive"

echo "Uploading …"
if [ "$exists" = no ]; then
  gh repo create "$repo" --public --description "$description"
fi
git remote add origin "https://github.com/$owner/$repo.git"
git -c http.postBuffer=524288000 push -q -f -u origin main

# Turn on Pages from the main branch (fails harmlessly if it is already on).
gh api -X POST "repos/$owner/$repo/pages" -f "source[branch]=main" -f "source[path]=/" >/dev/null 2>&1 || true
echo "Website: https://$owner.github.io/$repo/  (Pages may take a few minutes to show the new version)"
