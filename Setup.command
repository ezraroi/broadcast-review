#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if [[ "$(uname -s)" != Darwin ]]; then echo "macOS setup only"; exit 1; fi
need=()
if ! python3 -c 'import sys,sqlite3;sys.exit(sys.version_info < (3,10))' 2>/dev/null; then need+=(python); fi
command -v ffmpeg >/dev/null || need+=(ffmpeg)
command -v yt-dlp >/dev/null || need+=(yt-dlp)
command -v whisper-cli >/dev/null || need+=(whisper.cpp)
if (( ${#need[@]} )); then
  command -v brew >/dev/null || { echo 'Homebrew required: https://brew.sh'; exit 1; }
  brew install "${need[@]}"
  hash -r
fi
python3 -c 'import sys,sqlite3;sys.exit(sys.version_info < (3,10))'
for tool in ffmpeg yt-dlp whisper-cli; do command -v "$tool"; done
mkdir -p data
model=data/ggml-small.bin
verify() {
  echo "1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b  $1" | shasum -a 256 -c -
}
if [[ ! -e "$model" ]]; then
  temp=$(mktemp data/model.XXXXXXXX)
  trap 'rm -f "$temp"' EXIT
  curl -fL --proto '=https' --proto-redir '=https' --retry 2 --connect-timeout 20 https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.bin -o "$temp"
  verify "$temp"
  mv -n "$temp" "$model"
fi
verify "$model"
if [[ ! -e inbox.txt ]]; then cp -n examples/inbox.txt inbox.txt; fi
python3 -m unittest discover -s tests -q
python3 review.py report
echo "Local setup verified. No schedule created."
