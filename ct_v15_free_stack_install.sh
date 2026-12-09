#!/usr/bin/env bash
# V15 phase 1: isolated, free local tools; no production config or services changed.
set -u -o pipefail
umask 077
ROOT="$HOME/ct-ai/free-stack"
mkdir -p "$ROOT" || exit 1
exec 9>"$ROOT/install.lock"
flock -n 9 || { echo "Installer already running"; exit 75; }
REPORT="$ROOT/install-report.txt"
: > "$REPORT"
report() { printf '%s\n' "$*" | tee -a "$REPORT"; }
guard() {
  local free used
  read -r free used < <(df -Pk "$ROOT" | awk 'NR==2 {gsub(/%/,"",$5); print $4,$5}')
  [[ "$free" =~ ^[0-9]+$ && "$used" =~ ^[0-9]+$ ]] &&
  (( free >= 8388608 && used < 75 ))
}
for cmd in git python3 ffmpeg ffprobe cmake curl sha1sum flock nice; do
  command -v "$cmd" >/dev/null || { report "MISSING prerequisite: $cmd"; exit 1; }
done
guard || { report "STOP: requires 8 GiB free and disk usage below 75%"; exit 1; }
# Do not overlap the existing local image test.
exec 8>"$HOME/ct-ai/image-test.lock"
flock -n 8 || { report "STOP: local image engine busy; run again after it finishes"; exit 75; }
export PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
export PIP_INDEX_URL=https://pypi.org/simple
export PIP_CONFIG_FILE=/dev/null
unset PIP_EXTRA_INDEX_URL PIP_FIND_LINKS PIP_TRUSTED_HOST
export FFMPEG_BINARY="$(command -v ffmpeg)"
export IMAGEIO_FFMPEG_EXE="$FFMPEG_BINARY"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
moviepy_test() {
  guard || return 1
  python3 -m venv "$ROOT/video-venv" || return 1
  "$ROOT/video-venv/bin/python" -m pip install --only-binary=:all: 'moviepy==2.2.1' || return 1
  "$ROOT/video-venv/bin/python" - "$ROOT/moviepy-test.mp4" <<'PY'
import sys
from moviepy import ColorClip
with ColorClip(size=(320, 180), color=(20, 40, 60), duration=2) as clip:
    clip.write_videofile(sys.argv[1], fps=24, codec="libx264", audio=False,
                         threads=1, logger=None)
PY
  local rc=$?
  (( rc == 0 )) || return "$rc"
  ffmpeg -v error -xerror -i "$ROOT/moviepy-test.mp4" -f null - || return 1
  "$ROOT/video-venv/bin/python" -m pip freeze > "$ROOT/video-versions.txt"
}
marketing_reference() {
  guard || return 1
  if [[ ! -e "$ROOT/marketingskills" ]]; then
    git clone --depth 1 https://github.com/coreyhaines31/marketingskills.git "$ROOT/marketingskills" || return 1
  fi
  [[ "$(git -C "$ROOT/marketingskills" remote get-url origin)" == https://github.com/coreyhaines31/marketingskills.git ]] || return 1
  grep -q 'MIT License' "$ROOT/marketingskills/LICENSE" || return 1
  git -C "$ROOT/marketingskills" rev-parse HEAD > "$ROOT/marketing-revision.txt"
}
whisper_test() {
  guard || return 1
  local src="$ROOT/whisper.cpp"
  if [[ ! -e "$src" ]]; then
    git clone --depth 1 --branch v1.7.6 https://github.com/ggml-org/whisper.cpp.git "$src" || return 1
  fi
  [[ "$(git -C "$src" remote get-url origin)" == https://github.com/ggml-org/whisper.cpp.git ]] || return 1
  [[ "$(git -C "$src" describe --tags --exact-match HEAD)" == v1.7.6 ]] || return 1
  [[ -z "$(git -C "$src" status --porcelain --untracked-files=no)" ]] || return 1
  cmake -S "$src" -B "$src/build" -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_TESTS=OFF || return 1
  nice -n 15 cmake --build "$src/build" --parallel 1 --target whisper-cli || return 1
  guard || return 1
  local model="$ROOT/ggml-tiny.bin"
  local hash=bd577a113a864445d4c299885e0cb97d4ba92b5f
  if ! printf '%s  %s\n' "$hash" "$model" | sha1sum -c --status; then
    curl --fail --location --retry 2 --max-time 900 --proto '=https' \
      https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-tiny.bin \
      -o "$model.part" || return 1
    printf '%s  %s\n' "$hash" "$model.part" | sha1sum -c || return 1
    mv "$model.part" "$model" || return 1
  fi
  "$src/build/bin/whisper-cli" -m "$model" -f "$src/samples/jfk.wav" -l en -t 1 -otxt -of "$ROOT/whisper-test" || return 1
  test -s "$ROOT/whisper-test.txt"
}
failed=0
if moviepy_test; then report "MoviePy: VIDEO SMOKE TEST PASSED"; else report "MoviePy: FAILED"; failed=1; fi
if marketing_reference; then report "MarketingSkills: REFERENCE READY (not integrated or executed)"; else report "MarketingSkills: FAILED"; failed=1; fi
if whisper_test; then report "whisper.cpp: ENGLISH SMOKE TEST PASSED; Tamil accuracy pending"; else report "whisper.cpp: FAILED"; failed=1; fi
report "llama.cpp: PENDING local Tamil model selection and CPU test"
report "ALwrity: PENDING offline feature review"
report "ComfyUI: DEFERRED resource and workflow test"
report "MoneyPrinterTurbo: PENDING offline workflow adaptation"
report "GFPGAN: PENDING ARM64 CPU compatibility test"
report "Real-ESRGAN: PENDING ARM64 CPU compatibility test"
report "Remotion: PENDING license eligibility and render test"
report "Blender: DEFERRED resource test"
report "Wan2.2: DEFERRED GPU requirement"
report "Postiz: DEFERRED service and credential review"
report "Mautic: DEFERRED service and mail review"
report "Matomo: DEFERRED website integration and storage review"
report "No production integration performed; no paid APIs configured."
df -h "$ROOT" | tee -a "$REPORT"
exit "$failed"
