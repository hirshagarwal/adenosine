#!/usr/bin/env bash
# Optional one-time download. Inference never downloads files.
set -euo pipefail

BASE="https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FOLDER="$ROOT/local/models"
mkdir -p "$FOLDER"

MODEL="$FOLDER/model.onnx"
TOKENIZER="$FOLDER/tokenizer.json"

curl -fSL "$BASE/onnx/model_quint8_avx2.onnx" -o "$MODEL"
curl -fSL "$BASE/tokenizer.json" -o "$TOKENIZER"

sha256_file() {
  if command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | awk '{print tolower($1)}'
  else
    sha256sum "$1" | awk '{print tolower($1)}'
  fi
}

if [[ "$(sha256_file "$MODEL")" != "b941bf19f1f1283680f449fa6a7336bb5600bdcd5f84d10ddc5cd72218a0fd21" ]]; then
  echo "Unexpected model checksum" >&2
  exit 1
fi

if [[ "$(sha256_file "$TOKENIZER")" != "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037" ]]; then
  echo "Unexpected tokenizer checksum" >&2
  exit 1
fi

echo "MiniLM weights downloaded and verified in $FOLDER"
