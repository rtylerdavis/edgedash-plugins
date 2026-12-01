#!/usr/bin/env bash
# Every plugin's tests, or those whose file names contain the words given:
#
#   tools/test.sh                  # all
#   tools/test.sh proxmox seerr    # tests/test_proxmox.py, tests/test_sabnzbd_seerr.py, ...
#
# The modules import `backend.modules.base`, so the tests run with the
# dashboard's own Python and its app folder on the path. EDGE_DASH_APP points
# elsewhere when the dashboard lives somewhere else. The GPU reporter is
# plain Python and runs with python3.
set -uo pipefail
cd "$(dirname "$0")/.."
app="${EDGE_DASH_APP:-$HOME/.local/share/edge-dashboard/app}"
python="$app/.venv/bin/python"
if [[ ! -x "$python" ]]; then
    echo "No Edge Dash at $app (set EDGE_DASH_APP)" >&2
    exit 2
fi

failed=0
for test in tests/test_*.py; do
    if (( $# )); then
        match=0
        for word in "$@"; do [[ "$test" == *"$word"* ]] && match=1; done
        (( match )) || continue
    fi
    if [[ "$test" == tests/test_gpu_reporter.py ]]; then
        output=$(python3 "$test" 2>&1)
    else
        output=$(PYTHONPATH="$app" "$python" "$test" 2>&1)
    fi
    if [[ $? -eq 0 ]]; then
        printf '%-34s %s\n' "$test" "$(tail -n 1 <<<"$output")"
    else
        printf '%-34s FAILED\n' "$test"
        grep -v ' | DEBUG ' <<<"$output" | tail -n 20
        failed=1
    fi
done
exit $failed
