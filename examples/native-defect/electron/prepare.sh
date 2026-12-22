#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Prepares one variant of the synthetic Electron app: prepare.sh <defect|fixed> <dir>
# <dir> receives the app files, the variant's ship.js and node_modules (npm ci from the lockfile).
set -euo pipefail

variant="${1:?usage: prepare.sh <defect|fixed> <dir>}"
dest="${2:?usage: prepare.sh <defect|fixed> <dir>}"
case "$variant" in defect|fixed) ;; *) echo "variant must be defect or fixed" >&2; exit 2 ;; esac

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mkdir -p "$dest"
cp "$here/package.json" "$here/package-lock.json" "$here/main.js" "$here/index.html" "$here/app.js" "$dest/"
cp "$here/variants/$variant/ship.js" "$dest/ship.js"
# Lifecycle scripts stay off; the one trusted step is Electron's own installer, which downloads the release
# for this platform from the Electron GitHub releases and verifies it against the published SHASUMS256.
(cd "$dest" && npm ci --ignore-scripts --no-audit --no-fund && node node_modules/electron/install.js)
test -f "$dest/node_modules/electron/path.txt"
echo "prepared $variant -> $dest"
