#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 3 ]]; then
  echo "Usage: RKNN_PYTHON=/path/to/python bash convert.sh <zoo_root> <onnx_dir> <output_dir>" >&2
  exit 2
fi
python=${RKNN_PYTHON:-python3}
z=$(realpath "$1")
src=$(realpath "$2")
out=$(realpath -m "$3")
mkdir -p "$out"
for name in encoder decoder joiner; do
  model="$name-epoch-99-avg-1"
  if [[ ! -s "$src/$model.onnx" || -e "$out/$model.rknn" ]]; then
    echo "Missing input or output already exists: $model" >&2
    exit 1
  fi
done
for name in encoder decoder joiner; do
  model="$name-epoch-99-avg-1"
  "$python" "$z/examples/zipformer/python/convert.py" "$src/$model.onnx" rk3568 fp "$out/$model.rknn"
  test -s "$out/$model.rknn"
done
