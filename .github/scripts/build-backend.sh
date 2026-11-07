#!/usr/bin/env bash
# Assemble the backend Lambda bundle for arm64 Python 3.14; usage: build-backend.sh OUTPUT_DIR
set -euo pipefail

output=$1
requirements=$(mktemp)
trap 'rm -f "$requirements"' EXIT

rm -rf "$output"
mkdir -p "$output"
uv export --frozen --no-dev --package envplat-backend --no-emit-workspace --no-hashes \
  --no-header --no-annotate --quiet -o "$requirements"
uv pip install --quiet --target "$output" --python-version 3.14 \
  --python-platform aarch64-manylinux_2_28 --only-binary :all: -r "$requirements"
cp -r packages/contracts/src/envplat_contracts packages/backend/src/envplat_backend "$output/"
find "$output" -type d \( -name __pycache__ -o -name '*.dist-info' \) -prune -exec rm -rf {} +
