#!/usr/bin/env bash
# One invocation for supported offline installation and candidate checks.
# No sudo, production edits, publication, credential exports or live deletion.
set -euo pipefail
umask 077
LIVE="$HOME/cartoon-tamilan-v14-social-test"
BASE="$HOME/ct-ai/v15-master"
STACK="$HOME/ct-ai/free-stack"
[[ $# -eq 1 ]] || exit 2
COMMIT="$1"
[[ "$COMMIT" =~ ^[a-f0-9]{40}$ ]] || exit 2
mkdir -p "$BASE" "$STACK"
exec 7>"$BASE/master-setup.lock"
flock -n 7 || { echo "MASTER_SETUP_ALREADY_RUNNING"; exit 75; }
cd "$LIVE"
test -x .venv/bin/python
git merge-base --is-ancestor "$COMMIT" refs/remotes/origin/feature/v14-verified-media-lifecycle
exec 9>"$BASE/auto-release.lock"
flock -w 14400 9 || { echo "PREVIOUS_RELEASE_BUSY"; exit 75; }
WORK=$(mktemp -d "$BASE/setup-source.XXXXXX")
trap 'rm -rf -- "$WORK"' EXIT
git archive "$COMMIT" | tar -x -C "$WORK"
cd "$WORK"
bash -n ct_v15_free_stack_install.sh
bash -n ct_v15_cpu_expansion.sh
export ENABLE_AI_MEDIA_API=false DRY_RUN=true HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
failed=0
if [[ -x "$STACK/video-venv/bin/python" && -s "$STACK/moviepy-test.mp4" && -s "$STACK/whisper-test.txt" && -s "$STACK/marketing-revision.txt" ]] &&
   "$STACK/video-venv/bin/python" -c 'import moviepy' &&
   ffmpeg -v error -xerror -i "$STACK/moviepy-test.mp4" -f null -; then
   echo "PHASE_ONE_REUSED"
else
   if ! nice -n 15 bash ct_v15_free_stack_install.sh; then failed=1; fi
fi
if ! nice -n 15 bash ct_v15_cpu_expansion.sh; then failed=1; fi
if ! nice -n 15 bash ct_v20_translation_install.sh; then echo "TRANSLATION_ENGINE_HOLD"; failed=1; fi
flock -u 9
exec 9>&-
if ! nice -n 15 "$LIVE/.venv/bin/python" -u ct_v15_auto_release.py --live "$LIVE" --commit "$COMMIT"; then failed=1; fi
"$LIVE/.venv/bin/python" ct_v15_control_plane.py --root "$LIVE" > "$BASE/operations-report.tmp"
mv "$BASE/operations-report.tmp" "$BASE/operations-report.json"
echo "OPERATIONS_REPORT: $BASE/operations-report.json"
echo "SOFTWARE_REPORT: $STACK/expansion-report.txt"
echo "MASTER_SETUP_EXIT: $failed"
echo "PRODUCTION_NOT_ACTIVATED"
exit "$failed"
