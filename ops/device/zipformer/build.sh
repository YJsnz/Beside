#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 2 ]]; then
  echo "Usage: bash build.sh <rknn_model_zoo_root> <build_dir>" >&2
  exit 2
fi
z=$(realpath "$1")
b=$(realpath -m "$2")
mkdir -p "$b"
p="$z/examples/zipformer/cpp"
t="$z/3rdparty"
inc=(-I"$p" -I"$z/utils" -I"$t/rknpu2/include" -I"$t/kaldi_native_fbank/include" -I"$t/libsndfile/include" -I"$t/timer")
compiler=${CROSS_PREFIX:-aarch64-linux-gnu-}
"${compiler}gcc" -O2 "${inc[@]}" -c "$z/utils/audio_utils.c" -o "$b/audio_utils.o"
"${compiler}g++" -no-pie -O2 -std=c++17 "${inc[@]}" \
  "$p/main.cc" "$p/process.cc" "$p/rknpu2/zipformer.cc" "$b/audio_utils.o" \
  "$t/kaldi_native_fbank/Linux/aarch64/libkaldi-native-fbank-core.a" \
  "$t/libsndfile/Linux/aarch64/libsndfile.a" \
  -L"$t/rknpu2/Linux/aarch64" -lrknnrt -lpthread -lm -o "$b/rknn_zipformer_demo"
script_dir=$(cd -- "$(dirname -- "$0")" && pwd)
"${compiler}g++" -no-pie -O2 -std=c++17 "${inc[@]}" \
  "$script_dir/stream.cc" "$p/process.cc" \
  "$t/kaldi_native_fbank/Linux/aarch64/libkaldi-native-fbank-core.a" \
  -L"$t/rknpu2/Linux/aarch64" -lrknnrt -lpthread -lm -o "$b/rknn_zipformer_stream"
