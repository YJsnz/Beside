"""检查 TODO 编号、需求覆盖和验收证据，按阶段输出进度。"""
from collections import Counter
from datetime import date
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
TASK = re.compile(r"- \[([ xX])\] ([A-Z][A-Z0-9]*-\d{2,}) (.+?) → (.+)")
REQ = re.compile(r"[RP]\d{2,}")


def check(todo, requirements):
    required = set(re.findall(r"^\| ([RP]\d{2,}) \|", requirements, re.M))
    if not required:
        raise ValueError("未找到需求编号")
    seen, evidence, done = set(), set(), set()
    counts, passed, coverage = Counter(), Counter(), Counter()
    stage = ""
    for number, line in enumerate(todo.splitlines(), 1):
        if line.startswith("## "):
            stage = line[3:]
        elif line.startswith("- ["):
            match = TASK.fullmatch(line)
            if not stage or not match:
                raise ValueError(f"第 {number} 行应有阶段、复选框、编号、任务与验收条件")
            state, key, work, acceptance = match.groups()
            if key in seen:
                raise ValueError(f"重复任务 {key}")
            if not work.strip() or not acceptance.strip():
                raise ValueError(f"缺少任务或验收条件 {key}")
            seen.add(key)
            prefix = key.split("-")[0]
            if REQ.fullmatch(prefix):
                coverage[prefix] += 1
            counts[stage] += 1
            if state.lower() == "x":
                done.add(key)
                passed[stage] += 1
        elif stage == "验证记录" and line.startswith("|"):
            cols = [cell.strip() for cell in line.strip("|").split("|")]
            if cols[0] in {"日期", "---"}:
                continue
            if len(cols) != 4 or not all(cols):
                raise ValueError(f"第 {number} 行验证记录缺日期、编号、环境或证据")
            date.fromisoformat(cols[0])
            if cols[1] in evidence:
                raise ValueError(f"重复验收记录 {cols[1]}")
            evidence.add(cols[1])

    missing = sorted(req for req in required if coverage[req] < 2)
    if missing:
        raise ValueError(f"需求缺失或未拆分 {missing}")
    if set(coverage) - required:
        raise ValueError(f"未登记的需求 {sorted(set(coverage) - required)}")
    if done - evidence:
        raise ValueError(f"已勾选但无验收记录 {sorted(done - evidence)}")
    if evidence - done:
        raise ValueError(f"记录与勾选不一致 {sorted(evidence - done)}")
    return counts, passed, len(required)


if __name__ == "__main__":
    try:
        total, done, covered = check(
            (ROOT / "TODO.md").read_text(encoding="utf-8-sig"),
            (ROOT / "docs/requirements.md").read_text(encoding="utf-8-sig"),
        )
    except ValueError as error:
        raise SystemExit(f"TODO 检查失败，{error}") from error
    for section, count in total.items():
        print(f"{done[section]:>3} / {count:<3} {section}")
    print(f"已覆盖 {covered} 项需求，已验收 {sum(done.values())} / {sum(total.values())} 项任务。")
