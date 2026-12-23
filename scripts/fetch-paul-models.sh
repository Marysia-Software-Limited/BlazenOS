#!/usr/bin/env bash
# fetch-paul-models.sh paul|rachel|check — the model files behind the gate, at
# pinned revisions, each checked by SHA-256 (docs/paul/services.md §5).
#   paul     Qwen4 IQ4_XS for the RTX 3090 into ~/models/gguf/qwen4-35b-a3b
#   rachel   Qwen4 Q8_0 into /Volumes/storage/models/gguf/qwen4-35b-a3b (run there)
#   check    verify what is on this machine; downloads nothing
# A download resumes; a file already there is left alone (use `check` to verify it).
# Ollama models are pulled by hand, then compared with the digests below.
set -euo pipefail
QWEN=https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/resolve/3260a77d6f04ad2a5b227b1915b6a1d148140fad
PAUL_DIR="$HOME/models/gguf/qwen4-35b-a3b"
RACHEL_VOLUME=/Volumes/storage
RACHEL_DIR="$RACHEL_VOLUME/models/gguf/qwen4-35b-a3b"
PAUL_FILES="UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf 9ac1d6d207656af457571f7acd06896f0af1a71c40cd14ea1c99d2c1d2bd1832
UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf 419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4"
RACHEL_FILES="Q8_0/Qwen4-35B-A3B-Q8_0-00001-of-00002.gguf 6c05843b3969dfe5cddd363859390cbd3c945442feee71928c03a15ac539ba04
Q8_0/Qwen4-35B-A3B-Q8_0-00002-of-00002.gguf 537fac733dd303202d4d13e517fd27eb0726b4e6452a45ae6540fa5db067ba0e"
# The publisher's files came with a SHA256SUMS; the download address is not
# recorded anywhere, so these can only be checked, or restored from the backup.
BOCIAN_DIR="$HOME/models/bocian-gguf"
BOCIAN_FILES="Bocian-S-1.01-IQ3_S.gguf 92c13da37c5388cd559cf640f74c6793d142c681276d07221574a85b423b6880
Bocian-S-1.01-ple-Q4_0.gguf 3e56a392cb12c86e0601d1cd69a513ac6ead5d809f7a009faf66a2a4f9cbb620"
OLLAMA_MODELS="bge-m3:latest 7907646426070047a77226ac3e684fbbe8410524f7b4a74d02837e43f2146bab
SpeakLeash/bielik-11b-v2.3-instruct:Q8_0 ba23d6cc4b649c9a2d3e9a7a7f835234cfea3f8e3ef7bcd53e0c7873c0eb8530"

sha() { if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1; }

fetch() { # DIR FILES
  mkdir -p "$1"
  while read -r path want; do
    f="$1/${path##*/}"
    if [ -f "$f" ]; then echo "have  $f"; continue; fi
    curl -fL --retry 8 -C - -o "$f.part" "$QWEN/$path"
    if [ "$(sha "$f.part")" != "$want" ]; then echo "BAD CHECKSUM  $f.part" >&2; exit 1; fi
    mv "$f.part" "$f"; echo "ok    $f"
  done <<<"$2"
}

rc=0
verify() { # DIR FILES
  if [ ! -d "$1" ]; then echo "none  $1"; return; fi
  while read -r path want; do
    f="$1/${path##*/}"
    if [ ! -f "$f" ]; then echo "MISSING  $f"; rc=1
    elif [ "$(sha "$f")" = "$want" ]; then echo "ok    $f"
    else echo "DIFFERS  $f"; rc=1; fi
  done <<<"$2"
}

case "${1:-}" in
  paul) fetch "$PAUL_DIR" "$PAUL_FILES" ;;
  rachel)
    [ -d "$RACHEL_VOLUME" ] || { echo "$RACHEL_VOLUME is not mounted" >&2; exit 1; }
    fetch "$RACHEL_DIR" "$RACHEL_FILES" ;;
  check)
    if [ -d "$RACHEL_VOLUME" ]; then verify "$RACHEL_DIR" "$RACHEL_FILES"
    else verify "$PAUL_DIR" "$PAUL_FILES"; verify "$BOCIAN_DIR" "$BOCIAN_FILES"; fi
    tags="$(curl -fsS -m 5 http://127.0.0.1:11434/api/tags || true)"
    while read -r name want; do
      if grep -q "$want" <<<"$tags"; then echo "ok    ollama $name"
      else echo "MISSING  ollama $name (or another version)"; rc=1; fi
    done <<<"$OLLAMA_MODELS"
    exit "$rc" ;;
  *) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
