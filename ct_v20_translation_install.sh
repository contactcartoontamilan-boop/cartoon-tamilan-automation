#!/usr/bin/env bash
# Install a small local translation engine in its own environment.
# No changes to production, credentials, or existing Python environment.
set -euo pipefail
umask 077
ROOT="$HOME/ct-ai/free-stack/translation"
LIVE="$HOME/cartoon-tamilan-v14-social-test"
mkdir -p "$ROOT/model"
exec 8>"$ROOT/install.lock"
flock -n 8 || exit 75
read -r free used < <(df -Pk "$ROOT" | awk 'NR==2 {gsub(/%/,"",$5); print $4,$5}')
if (( free < 10485760 || used >= 72 )); then
    echo "TRANSLATION_HOLD_STORAGE"
    exit 1
fi
export OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=1 PIP_NO_CACHE_DIR=1
export PIP_INDEX_URL=https://pypi.org/simple PIP_CONFIG_FILE=/dev/null PIP_DISABLE_PIP_VERSION_CHECK=1
unset PIP_EXTRA_INDEX_URL PIP_FIND_LINKS PIP_TRUSTED_HOST
if [[ ! -x "$ROOT/venv/bin/python" ]]; then python3 -m venv "$ROOT/venv"; fi
if ! "$ROOT/venv/bin/python" -c 'import ctranslate2,sentencepiece; assert ctranslate2.__version__=="4.6.0"; assert sentencepiece.__version__=="0.2.1"'; then
    timeout 600 "$ROOT/venv/bin/python" -m pip install --only-binary=:all: \
        'ctranslate2==4.6.0' 'sentencepiece==0.2.1' 'numpy==1.26.4'
fi
REV=645286f77168c1c18d75c1b3274c062eca6eca7b
URL="https://huggingface.co/gn64/M2M100_418M_CTranslate2/resolve/$REV"
HASH=a1826980fc5c037e69c7ac94fcb56c03001a66f380eb71863cc0a3879e71421b
if ! printf '%s  %s\n' "$HASH" "$ROOT/model/model.bin" | sha256sum -c --status; then
    if ! printf '%s  %s\n' "$HASH" "$ROOT/model/model.bin.part" | sha256sum -c --status 2>/dev/null; then
        curl --fail --location --retry 2 --max-time 900 --max-filesize 550000000 --proto '=https' --proto-redir '=https' "$URL/model.bin" -o "$ROOT/model/model.bin.part"
    fi
    printf '%s  %s\n' "$HASH" "$ROOT/model/model.bin.part" | sha256sum -c
    mv "$ROOT/model/model.bin.part" "$ROOT/model/model.bin"
fi
for file in config.json shared_vocabulary.json sentencepiece.bpe.model; do
    if [[ ! -s "$ROOT/model/$file" ]]; then
        curl --fail --location --retry 2 --max-time 120 --max-filesize 10000000 --proto '=https' --proto-redir '=https' "$URL/$file" -o "$ROOT/model/$file.part"
        mv "$ROOT/model/$file.part" "$ROOT/model/$file"
    fi
done
# Release provenance is kept outside the model directory.
printf '%s\n' "$URL" "Original model: https://huggingface.co/facebook/m2m100_418M (MIT)" > "$ROOT/model-source.txt"
timeout 600 nice -n 15 "$ROOT/venv/bin/python" ct_v20_local_translation.py --live "$LIVE"
