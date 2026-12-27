#!/usr/bin/env bash
set -eu

# Install into a new, isolated directory. Existing installations are untouched.
root="${1:?用法：bash setup.sh /absolute/path/to/new-directory}"
case "$root" in /*) ;; *) echo '请使用绝对路径' >&2; exit 1 ;; esac
if [ -e "$root" ]; then echo '目标已存在，请指定新目录' >&2; exit 1; fi
mkdir -p "$root"
archive="$root/model.tar.bz2"
curl -fL 'https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-icefall-zh-aishell3.tar.bz2' -o "$archive"
echo "ab468db3a3308cdd861495e0db2f25d79418a0c00639f74944c7cdf5dd8c6ec1  $archive" | sha256sum -c -
python3 - "$archive" "$root" <<'PY'
import pathlib, shutil, sys, tarfile

archive, root = sys.argv[1:]
prefix = 'vits-icefall-zh-aishell3'
names = {'model.onnx', 'lexicon.txt', 'tokens.txt', 'phone.fst', 'date.fst', 'number.fst', 'speakers.txt'}
destination = pathlib.Path(root) / prefix
destination.mkdir()
found = set()
with tarfile.open(archive, 'r|bz2') as model:
    for member in model:
        parts = pathlib.PurePosixPath(member.name).parts
        if len(parts) == 2 and parts[0] == prefix and parts[1] in names and member.isfile():
            if parts[1] in found:
                raise ValueError('duplicate model file')
            with model.extractfile(member) as source, (destination / parts[1]).open('wb') as target:
                shutil.copyfileobj(source, target)
            found.add(parts[1])
if found != names:
    raise ValueError('incomplete model archive')
PY
python3 -m venv --without-pip "$root/venv"
python3 -m pip --python "$root/venv/bin/python" install 'numpy==1.26.4' 'sherpa-onnx==2.0.4'
rm "$archive"
echo "安装完成：$root"
