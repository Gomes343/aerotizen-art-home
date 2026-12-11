#!/usr/bin/env bash
# Art Home tests: the server (Python stdlib), the launcher in a fake TV (node --test) and the package
# build against the current AeroTizen tree. No network, no TV.   ./test.sh
# Both halves always run, so a red Python half never hides the launcher's tests; exit = the worse one.
set -uo pipefail
cd "$(dirname "$0")"
rc=0
python3 -m unittest discover -s tests -t tests || rc=$?
node --test tests/*.test.cjs || rc=$?
exit $rc
