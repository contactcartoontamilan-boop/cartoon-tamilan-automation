#!/usr/bin/env bash
# One-time candidate validation launcher. Never activates or replaces live code.
set -euo pipefail
umask 077
LIVE="$HOME/cartoon-tamilan-v14-social-test"
BASE="$HOME/ct-ai/v15-master"
COMMIT="d63ed7b1c09abbf5bc7012d5a5c1e4f4274c290e"
mkdir -p "$BASE"
exec 8>"$BASE/candidate-launch.lock"
flock -n 8 || { echo "CANDIDATE_LAUNCH_ALREADY_RUNNING"; exit 75; }
cd "$LIVE"
test -x .venv/bin/python
git fetch origin feature/v14-verified-media-lifecycle
git merge-base --is-ancestor "$COMMIT" FETCH_HEAD
# Existing master owns this lock. Do not interrupt it or launch a second render.
exec 9>"$BASE/auto-release.lock"
flock -w 14400 9 || { echo "EXISTING_RELEASE_BUSY"; exit 75; }
flock -u 9
exec 9>&-
# Reuse a completed passing report for this exact release, if present.
if "$LIVE/.venv/bin/python" - "$BASE" "$COMMIT" <<'PY'
import json, sys
from pathlib import Path
for p in Path(sys.argv[1]).glob("auto-release-*/report.json"):
    try:
        q=json.loads(p.read_text())
        if q.get("commit")==sys.argv[2] and q.get("ready_for_deployment_review") is True:
            print("ALREADY_VALIDATED:",p)
            raise SystemExit(0)
    except (OSError,ValueError,AttributeError):
        continue
raise SystemExit(1)
PY
then
    exit 0
fi
FREE=$(df -Pk "$BASE" | awk 'NR==2 {print $4}')
USED=$(df -Pk "$BASE" | awk 'NR==2 {gsub(/%/,"",$5); print $5}')
if (( FREE < 8388608 || USED >= 80 )); then
    echo "HOLD: STORAGE_GUARD"
    exit 1
fi
WORK=$(mktemp -d "$BASE/candidate-source.XXXXXX")
trap 'rm -rf -- "$WORK"' EXIT
git archive "$COMMIT" | tar -x -C "$WORK"
cd "$WORK"
export ENABLE_AI_MEDIA_API=false DRY_RUN=true HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
set +e
nice -n 15 "$LIVE/.venv/bin/python" -u ct_v15_auto_release.py --live "$LIVE" --commit "$COMMIT"
rc=$?
set -e
echo "CANDIDATE_EXIT_STATUS: $rc"
echo "PRODUCTION_NOT_ACTIVATED"
exit "$rc"
