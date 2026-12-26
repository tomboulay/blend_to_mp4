#!/bin/bash
# Run on your Mac BEFORE uploading to RunPod: builds the manifest and gets the LLM colors here,
# so the pod needs no API key and spends no tokens. Then packs everything for upload.
#   bash prep_for_runpod.sh ~/Minis
# With ANTHROPIC_API_KEY set to your own key, the LLM step runs automatically. Without it, it writes ask.txt for you
# to paste into a Claude chat; save the answer as reply.txt here and run this script again.
set -e
MINIS="${1:?usage: bash prep_for_runpod.sh /path/to/minis}"
cd "$(dirname "$0")"
say() { echo "[$(date +%H:%M:%S)] $*"; }

say "1/3 Manifest (matching names and colors locally, no tokens)"
python3 build_manifest.py "$MINIS" -o manifest.csv -q

say "2/3 LLM colors for the names the rules couldn't place"
if [ -f reply.txt ]; then
  python3 llm_fill.py manifest.csv --import-reply reply.txt && mv reply.txt "reply_imported_$(date +%Y%m%d_%H%M).txt"
fi
LEFT=$(python3 llm_fill.py manifest.csv --dry-run | head -1)
echo "    $LEFT"
if ! echo "$LEFT" | grep -q " 0 unique names not yet cached"; then
  if [ -n "$ANTHROPIC_API_KEY" ]; then
    python3 llm_fill.py manifest.csv
  else
    python3 llm_fill.py manifest.csv --export-prompt ask.txt
    echo
    echo "No ANTHROPIC_API_KEY set. Paste ask.txt into a Claude chat, save the whole answer as"
    echo "$(pwd)/reply.txt, then run this script again. (Or set the key and re-run.)"
    echo "To skip the LLM and upload with rule colors only, run: SKIP_LLM=1 bash $0 $MINIS"
    [ -n "$SKIP_LLM" ] || exit 0
  fi
fi
python3 build_manifest.py "$MINIS" -o manifest.csv -q     # final manifest with every cached answer applied

say "3/3 Packing blend_to_mp4_upload.zip (code + manifest + saved LLM colors; no renders)"
HERE="$(basename "$PWD")"
[ "$HERE" = blend_to_mp4 ] || { echo "Please name this folder blend_to_mp4 (it is $HERE)."; exit 1; }
cd ..
rm -f blend_to_mp4_upload.zip
zip -qr blend_to_mp4_upload.zip blend_to_mp4 -x "*/holograms/*" "*/blender/*" "*/__pycache__/*" "*/look/*" "*/.git/*" "*/.venv/*" "*.log"
ls -lh blend_to_mp4_upload.zip
echo
echo "Upload it (POD and PORT from the pod's Connect tab, as in the README):"
echo "  scp -P \$PORT $(pwd)/blend_to_mp4_upload.zip \$POD:/workspace/"
echo "  ssh -p \$PORT \$POD \"cd /workspace && python3 -m zipfile -e blend_to_mp4_upload.zip . && bash blend_to_mp4/runpod/setup_runpod.sh\""
echo "On the pod, run_all.sh reuses these colors automatically (no API key needed there)."
