#!/bin/bash
# One command for the whole collection (Mac or Linux). Safe to re-run: finished minis are skipped.
#   bash run_all.sh ~/Minis                 # uses ./manifest.csv and ./holograms
#   bash run_all.sh ~/Minis --limit 5       # any extra options are passed to run_batch.py
# Set BLENDER=/path/to/Blender if 4.5.17 isn't found automatically.
set -e
MINIS="${1:?usage: bash run_all.sh /path/to/minis [run_batch options]}"
cd "$(dirname "$0")"

# 1. manifest (no LLM). Existing rows you locked or already rendered are kept.
python3 build_manifest.py "$MINIS" -o manifest.csv -q

# 2. LLM help only for names the rules couldn't place (cached, batched). Skipped if you haven't set your own API key.
if [ -n "$ANTHROPIC_API_KEY" ]; then
  python3 llm_fill.py manifest.csv
else
  python3 llm_fill.py manifest.csv --dry-run | head -1
  echo "(No ANTHROPIC_API_KEY: those rows keep rule/type colors. See README for the paste-into-chat option.)"
fi

# 3. render. On a Mac, caffeinate keeps it awake (plug it in). Ctrl-C any time, re-run to resume.
KEEP_AWAKE=""
command -v caffeinate >/dev/null && KEEP_AWAKE="caffeinate -i -s"
$KEEP_AWAKE python3 run_batch.py manifest.csv "$MINIS" --out holograms "${@:2}"
command -v open >/dev/null && [ "$(uname)" = "Darwin" ] && open holograms/review.html || true
