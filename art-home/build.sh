#!/usr/bin/env bash
# Builds the Art Home TV package: our screen + AeroTizen's background service, unchanged.
#
#   ./build.sh [path/to/config.json]      → dist/package/ (folder) and dist/ArtHome.wgt
#
# The service and config.xml come from AeroTizen's own build (launcher 3.x is TypeScript): this script
# runs it (`npm ci` the first time, then `node tools/build-launcher.mjs`, ~2 s) and takes
# ../dist/launcher/{service,config.xml,js/build-info.js}. AEROTIZEN_DIST=<folder> uses a build you
# already have instead. The launcher-side client (vendor/homewatch.js) is AeroTizen 2.5.0's, kept here
# because 3.x folded it into its Preact app; the service still answers the same /home /leave /watch.
#
# The package keeps AeroTizen's identity (DclHome001 / DclHome001.Home / DclHome001.Watcher) on
# purpose: the native helpers that assign the Home button (shipped prebuilt and checksum-verified in
# the AeroTizen CLI) look for exactly that id. Renaming would mean rebuilding them (.NET 6).
# Install with `aerotizen install dist/package` (signs + installs), or any Tizen signing tool.
set -euo pipefail
cd "$(dirname "$0")"

CONFIG=${1:-${ART_HOME_CONFIG:-config.json}}
[ -f "$CONFIG" ] || { echo "config not found: $CONFIG (copy config.example.json)"; exit 1; }
if [ -z "${AEROTIZEN_DIST:-}" ]; then
  (cd .. && { [ -d node_modules ] || npm ci --no-audit --no-fund >/dev/null; } && node tools/build-launcher.mjs >/dev/null)
  AEROTIZEN_DIST=../dist/launcher
fi
UP=$AEROTIZEN_DIST      # AeroTizen's built launcher (upstream)
[ -f "$UP/service/index.js" ] || { echo "!! no AeroTizen service in $UP/service"; exit 1; }
OUT=dist/package

# empty instead of delete: a server container may bind-mount this folder for previews
mkdir -p "$OUT" && find "$OUT" -mindepth 1 -delete && mkdir -p "$OUT/js"
cp -r "$UP/service" "$OUT/service"
[ ! -f "$UP/js/build-info.js" ] || cp "$UP/js/build-info.js" "$OUT/js/build-info.js"   # the service's diagnostics read it
cp vendor/homewatch.js "$OUT/js/homewatch.js"
cp launcher/* "$OUT/"
cp ../LICENSE "$OUT/LICENSE-AeroTizen.txt"
sed -e 's#<name>AeroTizen</name>#<name>Art Home</name>#' "$UP/config.xml" > "$OUT/config.xml"
grep -q 'id="DclHome001.Home"' "$OUT/config.xml" || { echo "!! upstream config.xml changed the app id"; exit 1; }

# the only per-house values the TV needs: where the server is, and the language
python3 - "$CONFIG" "$OUT/settings.js" <<'EOF'
import json, sys
c = json.load(open(sys.argv[1]))
s = {"server": c.get("server", {}).get("url", ""), "locale": c.get("locale", "en")}
open(sys.argv[2], "w").write("window.ART_HOME_SETTINGS = " + json.dumps(s) + ";\n")
EOF

rm -f dist/ArtHome.wgt
(cd "$OUT" && python3 -c "
import os, zipfile
with zipfile.ZipFile('../ArtHome.wgt', 'w', zipfile.ZIP_DEFLATED) as z:
    for root, _, files in os.walk('.'):
        for f in sorted(files):
            p = os.path.join(root, f)[2:]
            z.write(p, p)
")
echo "built: $OUT/ and dist/ArtHome.wgt ($(du -h dist/ArtHome.wgt | cut -f1))"
