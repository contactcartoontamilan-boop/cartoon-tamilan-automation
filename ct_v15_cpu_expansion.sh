#!/usr/bin/env bash
# Offline CPU expansion, isolated from the live publishing environment.
set -uo pipefail
umask 077
ROOT="$HOME/ct-ai/free-stack"
mkdir -p "$ROOT"
exec 8>"$HOME/ct-ai/image-test.lock"
flock -w 600 8 || { echo "HOLD: image engine busy"; exit 75; }
exec 9>"$ROOT/expansion.lock"
flock -n 9 || exit 75
REPORT="$ROOT/expansion-report.txt"
: > "$REPORT"
report(){ printf '%s\n' "$*" | tee -a "$REPORT"; }
guard(){
 local free used
 read -r free used < <(df -Pk "$ROOT" | awk 'NR==2 {gsub(/%/,"",$5); print $4,$5}')
 [[ "$free" =~ ^[0-9]+$ && "$used" =~ ^[0-9]+$ ]] && ((free >= 10485760 && used < 72))
}
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 PIP_NO_CACHE_DIR=1
export PIP_INDEX_URL=https://pypi.org/simple PIP_CONFIG_FILE=/dev/null PIP_DISABLE_PIP_VERSION_CHECK=1
unset PIP_EXTRA_INDEX_URL PIP_FIND_LINKS PIP_TRUSTED_HOST
writer(){
 local src="$ROOT/llama.cpp-b9354" model="$ROOT/qwen2.5-0.5b-instruct-q4_k_m.gguf"
 local hash=74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db
 guard || return 1
 if [[ ! -d "$src" ]]; then
   timeout 240 git clone --depth 1 --branch b9354 https://github.com/ggml-org/llama.cpp.git "$src" || return 1
 fi
 [[ "$(git -C "$src" remote get-url origin)" == https://github.com/ggml-org/llama.cpp.git ]] || return 1
 [[ "$(git -C "$src" rev-parse --short=7 HEAD)" == 9777256 ]] || return 1
 [[ -z "$(git -C "$src" status --porcelain --untracked-files=no)" ]] || return 1
 if [[ ! -x "$src/build/bin/llama-cli" ]]; then
   cmake -S "$src" -B "$src/build" -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=OFF -DGGML_CUDA=OFF -DGGML_VULKAN=OFF -DLLAMA_CURL=OFF -DLLAMA_BUILD_TESTS=OFF || return 1
   guard || return 1
   timeout 2400 nice -n 15 cmake --build "$src/build" --parallel 1 --target llama-cli || return 1
 fi
 guard || return 1
 if ! printf '%s  %s\n' "$hash" "$model" | sha256sum -c --status; then
   curl --fail --location --retry 2 --max-time 900 --max-filesize 550000000 --proto '=https' \
    https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/6dd44a1/qwen2.5-0.5b-instruct-q4_k_m.gguf -o "$model.part" || return 1
   printf '%s  %s\n' "$hash" "$model.part" | sha256sum -c || return 1
   mv "$model.part" "$model" || return 1
 fi
 # Capture terminal-oriented llama-cli output without a controlling terminal.
 # The previous interactive test could generate text but leave stdout empty.
 local cli="$src/build/bin/llama-cli"
 local help
 help=$("$cli" --help 2>&1) || true
 local -a flags=(--single-turn)
 if [[ "$help" == *"--simple-io"* ]]; then flags+=(--simple-io); fi
 if [[ "$help" == *"--no-display-prompt"* ]]; then flags+=(--no-display-prompt); fi
 local rc=0
 setsid --wait timeout 180 nice -n 10 "$cli" -m "$model" -t 2 -c 1024 -n 32 "${flags[@]}" -p 'Write a short English headline about a fictional animation trailer.' > "$ROOT/writer-smoke.log" 2>&1 </dev/null || rc=$?
 if ((rc != 0)); then report "Writer inference exit: $rc"; return 1; fi
 # Require measured generation throughput, not just the CLI banner or prompt.
 python3 - "$ROOT/writer-smoke.log" "$ROOT/writer-smoke.txt" <<'PY'
import re,sys
from pathlib import Path
s=Path(sys.argv[1]).read_text(errors="replace")
s=re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]","",s)
rates=re.findall(r"Generation:\s*([0-9.]+)\s*t/s",s,re.I)
if not rates:
    rates=re.findall(r"(?m)^\s*(?:llama_perf_context_print:\s*)?eval time\s*=.*?/\s*([1-9][0-9]*)\s+runs",s)
if not rates or not any(float(x)>0 for x in rates):
    raise SystemExit("No measured generation in captured output")
Path(sys.argv[2]).write_text(s)
print("WRITER_GENERATION_TELEMETRY_PASS")
PY
}
upscale(){
 guard || return 1
 local env="$ROOT/vision-venv" src="$ROOT/fsrcnn-source"
 if [[ ! -x "$env/bin/python" ]]; then python3 -m venv "$env" || return 1; fi
 if ! "$env/bin/python" -c 'import cv2; assert cv2.__version__=="4.11.0"; assert hasattr(cv2,"dnn_superres")'; then
   timeout 600 "$env/bin/python" -m pip install --only-binary=:all: 'numpy==1.26.4' 'opencv-contrib-python-headless==4.11.0.86' || return 1
 fi
 if [[ ! -d "$src" ]]; then
   timeout 180 git clone --depth 1 --filter=blob:none --sparse https://github.com/Saafke/FSRCNN_Tensorflow.git "$src" || return 1
   timeout 180 git -C "$src" sparse-checkout set models || return 1
 fi
 [[ "$(git -C "$src" remote get-url origin)" == https://github.com/Saafke/FSRCNN_Tensorflow.git ]] || return 1
 [[ -z "$(git -C "$src" status --porcelain --untracked-files=no)" ]] || return 1
 grep -q 'Apache License' "$src/LICENSE" || return 1
 test -s "$src/models/FSRCNN_x2.pb" || return 1
 "$env/bin/python" - "$src/models/FSRCNN_x2.pb" <<'PY'
import sys,cv2,numpy as np
cv2.setNumThreads(1)
sr=cv2.dnn_superres.DnnSuperResImpl_create()
sr.readModel(sys.argv[1]); sr.setModel("fsrcnn",2)
a=np.zeros((64,64,3),np.uint8); a[:,32:]=200
b=sr.upsample(a)
assert b.shape==(128,128,3) and b.std()>10
print("FSRCNN_CPU_SMOKE_PASS")
PY
 local rc=$?
 ((rc==0)) || return "$rc"
 git -C "$src" rev-parse HEAD > "$ROOT/fsrcnn-revision.txt"
 sha256sum "$src/models/FSRCNN_x2.pb" > "$ROOT/fsrcnn-model.sha256"
}
failed=0
if writer; then report "llama.cpp + Qwen 0.5B: inference smoke passed; Tamil factual quality NOT approved"; else report "llama.cpp: HOLD (build/model/inference)"; failed=1; fi
if upscale; then report "OpenCV FSRCNN: CPU x2 upscale smoke passed"; else report "OpenCV FSRCNN: HOLD (wheel/model/inference)"; failed=1; fi
report "GFPGAN/Real-ESRGAN: not installed; lightweight FSRCNN alternative tested if PASS"
report "ALwrity/MoneyPrinterTurbo: existing editorial and renderer are alternatives, not integrations"
report "ComfyUI/Wan2.2/Blender/Remotion: not installed; resource or license validation pending"
report "Postiz/Mautic/Matomo: not installed; service/account integration pending"
df -h "$ROOT" | tee -a "$REPORT"
exit "$failed"
