"""校验 Beside 目录、文档相对路径和归档样书。仅使用 Python 标准库。"""
from hashlib import sha256
from pathlib import Path
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile
import json
import re

ROOT = Path(__file__).resolve().parents[1]
IGNORE = {".git", ".venv", "node_modules", "oh_modules", "build", "dist", ".hvigor", "private"}


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def check_docs():
    links = 0
    for name in ("device", "software", "content", "contracts", "tests", "docs",
                 "ops", "lab", "software/server/db", "software/server/app/ai"):
        require((ROOT / name).is_dir(), f"缺失目录 {name}")
    for doc in ROOT.rglob("*.md"):
        if IGNORE.intersection(doc.relative_to(ROOT).parts):
            continue
        # 原始 BOM 含嵌套商品链接，跳过外部采购资料。
        if doc == ROOT / "docs/硬件BOM表.md":
            continue
        text = doc.read_text(encoding="utf-8-sig")
        for match in re.finditer(r"\]\(([^)\s]+)\)", text):
            url = urlsplit(match[1])
            if url.scheme or url.netloc:
                continue
            target = (doc.parent / unquote(url.path)).resolve() if url.path else doc
            require(target.is_relative_to(ROOT) and target.exists(),
                    f"{doc.relative_to(ROOT)} 引用无效路径 {match[1]}")
            links += 1
    return links


def check_demo():
    base = ROOT / "lab/storypack/boat"
    app = ROOT / "lab/apps/preview.html"
    for ref in re.findall(r'(?:href|src)="(\.\./[^"]+)"', app.read_text(encoding="utf-8")):
        require((app.parent / ref).is_file(), f"原型缺少资源 {ref}")
    with ZipFile(base / "boat.storypack.zip") as archive:
        files = json.loads(archive.read("manifest.json"))["files"]
        require(set(archive.namelist()) == set(files) | {"manifest.json"}, "样包清单与文件不符")
        for name, entry in files.items():
            data = archive.read(name)
            require(len(data) == entry["bytes"] and sha256(data).hexdigest() == entry["sha256"],
                    f"样包校验失败 {name}")
            if name == "story.json" or name.endswith(".svg"):
                require((base / name).read_bytes() == data, f"样包源文件有变化 {name}")
    return len(files)


if __name__ == "__main__":
    print(f"已验证 {check_docs()} 个本地文档链接和 {check_demo()} 个样包资源。")
