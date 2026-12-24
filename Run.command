#!/bin/bash
set -eu
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/bin:/bin:$PATH"
if [ ! -f inbox.txt ]; then
  cp -n examples/inbox.txt inbox.txt
fi
if [ ! -s data/ggml-small.bin ]; then
  echo "Missing model. See README.md."
  exit 1
fi
result=0
python3 review.py batch inbox.txt || result=$?
if [ -f data/report.html ]; then open data/report.html; fi
exit "$result"
