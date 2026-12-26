"""FAM-10：儿童档案选择状态机（纯标准库，无硬件依赖）。

``ChildSelection`` 接收有序的儿童 ID 与显示名，以及注入的 ``speak(text)``
语音回调，并通过 ``handle_event(event)`` 处理按键事件。事件对象只需提供
``key`` 与 ``kind`` 属性，无需导入任何按钮模块。

行为约定：

* 单档案：初始化即播报默认提示并自动选中。
* 多档案：初始播报第一个候选；``previous`` / ``next`` 短按循环切换候选；
  ``listen`` 短按确认；``finish`` 短按取消。
* 空档案：播报清晰提示，任何情况下都不能确认。
* 长按及未知事件被忽略。
* 任何语音回调抛出的异常都会原样传播，且状态保持事务性一致：
  只有提示成功播报后才会提交新状态。
* ``restart()`` 可从任意状态重新开始选择。
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, Optional, Sequence, Tuple

__all__ = ["ChildSelection"]

EMPTY_PROMPT = "没有可选择的儿童档案，无法确认。"
CANCEL_PROMPT = "已取消选择"

_SHORT_KINDS = frozenset(
    {
        "short",
        "short_press",
        "shortpress",
        "short-press",
        "single",
        "single_press",
        "tap",
        "click",
        "press",
    }
)

_KEY_ALIASES = {
    "previous": "previous",
    "prev": "previous",
    "next": "next",
    "listen": "listen",
    "confirm": "listen",
    "finish": "finish",
    "cancel": "finish",
}


def _normalize(value: Any) -> Optional[str]:
    """把事件属性或枚举值统一成小写字符串；缺失时返回 None。"""
    if value is None:
        return None
    value = getattr(value, "value", value)
    if value is None:
        return None
    text = str(value).strip().lower()
    return text or None


def _as_list(value: Any, label: str) -> list:
    if value is None:
        raise ValueError(f"{label} 不能为空")
    if isinstance(value, (str, bytes)):
        raise ValueError(f"{label} 必须是序列，不能直接传入字符串")
    try:
        return list(value)
    except TypeError as exc:
        raise ValueError(f"{label} 必须是可迭代序列") from exc


def _is_pair(item: Any) -> bool:
    return isinstance(item, (tuple, list)) and len(item) == 2


class ChildSelection:
    """有序儿童档案选择状态机。

    支持的构造方式::

        ChildSelection(child_ids, display_names, speak)
        ChildSelection(children=[(child_id, display_name), ...], speak=speak)
        ChildSelection([(child_id, display_name), ...], speak=speak)

    ``speak`` 为必填的可调用对象，接收一条提示文本。
    """

    def __init__(
        self,
        child_ids: Optional[Sequence[str]] = None,
        display_names: Optional[Sequence[str]] = None,
        speak: Optional[Callable[[str], Any]] = None,
        *,
        children: Optional[Iterable[Tuple[str, str]]] = None,
    ) -> None:
        # 兼容 ChildSelection(children_pairs, speak) 这种两参数写法。
        if speak is None and children is None and callable(display_names):
            speak = display_names
            display_names = None

        if not callable(speak):
            raise TypeError("speak 必须是可调用的语音输出函数")

        raw_pairs = self._collect_pairs(child_ids, display_names, children)
        validated = self._validate_children(raw_pairs)

        self._speak: Callable[[str], Any] = speak
        self._children: Tuple[Tuple[str, str], ...] = tuple(validated)
        self._index: Optional[int] = 0 if self._children else None
        self._selected_child_id: Optional[str] = None
        self._state: str = "selecting" if self._children else "empty"

        # 初始播报属于“开始选择”流程；语音失败会向上抛出。
        self.restart()

    # ------------------------------------------------------------------
    # 构造期校验
    # ------------------------------------------------------------------
    @staticmethod
    def _collect_pairs(
        child_ids: Optional[Sequence[str]],
        display_names: Optional[Sequence[str]],
        children: Optional[Iterable[Tuple[str, str]]],
    ) -> list:
        if children is not None:
            if child_ids is not None or display_names is not None:
                raise ValueError("使用 children 参数时不能再同时传入 child_ids 或 display_names")
            raw = _as_list(children, "children")
            pairs = []
            for item in raw:
                if not _is_pair(item):
                    raise ValueError("children 的每一项必须是 (child_id, display_name) 二元组")
                pairs.append((item[0], item[1]))
            return pairs

        if display_names is None:
            # 允许直接传入 [(id, name), ...] 作为第一个参数。
            raw = _as_list(child_ids, "child_ids")
            if not raw:
                return []
            if all(_is_pair(item) for item in raw):
                return [(item[0], item[1]) for item in raw]
            raise ValueError("缺少 display_names，或请传入 (child_id, display_name) 二元组序列")

        ids = _as_list(child_ids, "child_ids")
        names = _as_list(display_names, "display_names")
        if len(ids) != len(names):
            raise ValueError("child_ids 与 display_names 长度必须一致")
        return list(zip(ids, names))

    @staticmethod
    def _validate_children(raw_pairs: list) -> list:
        validated = []
        seen_ids = set()
        for child_id, display_name in raw_pairs:
            if not isinstance(child_id, str) or not child_id.strip():
                raise ValueError("儿童 ID 必须是非空字符串")
            if not isinstance(display_name, str) or not display_name.strip():
                raise ValueError("儿童显示名必须是非空字符串")
            normalized_id = child_id.strip()
            if normalized_id in seen_ids:
                raise ValueError(f"儿童 ID 重复：{normalized_id!r}")
            seen_ids.add(normalized_id)
            validated.append((normalized_id, display_name.strip()))
        return validated

    # ------------------------------------------------------------------
    # 只读属性
    # ------------------------------------------------------------------
    @property
    def selected_child_id(self) -> Optional[str]:
        """已确认的儿童 ID；未确认、已取消或空列表时为 None。"""
        return self._selected_child_id

    @property
    def selected_display_name(self) -> Optional[str]:
        if self._selected_child_id is None:
            return None
        for child_id, display_name in self._children:
            if child_id == self._selected_child_id:
                return display_name
        return None

    @property
    def current_child_id(self) -> Optional[str]:
        if self._index is None:
            return None
        return self._children[self._index][0]

    @property
    def current_display_name(self) -> Optional[str]:
        if self._index is None:
            return None
        return self._children[self._index][1]

    @property
    def state(self) -> str:
        """当前状态：``selecting`` / ``selected`` / ``cancelled`` / ``empty``。"""
        return self._state

    @property
    def children(self) -> Tuple[Tuple[str, str], ...]:
        return self._children

    @property
    def is_empty(self) -> bool:
        return not self._children

    def __len__(self) -> int:
        return len(self._children)

    # ------------------------------------------------------------------
    # 提示文本
    # ------------------------------------------------------------------
    def _candidate_prompt(self, index: int, *, initial: bool = False) -> str:
        name = self._children[index][1]
        position = f"第 {index + 1} 个，共 {len(self._children)} 个"
        if initial:
            return f"请选择儿童档案，当前候选：{name}（{position}）"
        return f"当前候选：{name}（{position}）"

    # ------------------------------------------------------------------
    # 状态迁移（先播报成功，再提交状态）
    # ------------------------------------------------------------------
    def restart(self) -> None:
        """重新开始选择：清除已确认/已取消状态并播报初始提示。"""
        count = len(self._children)
        if count == 0:
            self._speak(EMPTY_PROMPT)
            self._state = "empty"
            self._index = None
            self._selected_child_id = None
            return

        if count == 1:
            child_id, display_name = self._children[0]
            prompt = f"只有一个儿童档案，已默认选择：{display_name}"
            self._speak(prompt)
            self._state = "selected"
            self._index = 0
            self._selected_child_id = child_id
            return

        self._speak(self._candidate_prompt(0, initial=True))
        self._state = "selecting"
        self._index = 0
        self._selected_child_id = None

    # 语义化别名：便于不同调用方使用。
    reset = restart
    start = restart

    def handle_event(self, event: Any) -> None:
        """处理一个按键事件；长按、未知事件与非法事件对象被安全忽略。"""
        key = _KEY_ALIASES.get(_normalize(getattr(event, "key", None)))
        kind = _normalize(getattr(event, "kind", None))
        if key is None or kind not in _SHORT_KINDS:
            return

        # 空列表：只能给出清晰提示，永远不能确认。
        if not self._children:
            if key == "listen":
                self._speak(EMPTY_PROMPT)
            return

        # 已取消后必须显式 restart() 才能重新进入选择。
        if self._state == "cancelled":
            return

        if self._state == "selected":
            # 已确认后仅允许 finish 取消；重新选择请调用 restart()。
            if key == "finish":
                self._speak(CANCEL_PROMPT)
                self._state = "cancelled"
                self._selected_child_id = None
                self._index = 0
            return

        # 此时为多档案的选择中状态（单档案初始化即已选中）。
        if key in ("previous", "next"):
            self._move_candidate(-1 if key == "previous" else 1)
        elif key == "listen":
            self._confirm_current()
        elif key == "finish":
            self._speak(CANCEL_PROMPT)
            self._state = "cancelled"
            self._selected_child_id = None
            self._index = 0

    # 兼容常见事件入口命名。
    on_event = handle_event
    process_event = handle_event

    def _move_candidate(self, step: int) -> None:
        assert self._index is not None
        target = (self._index + step) % len(self._children)
        prompt = self._candidate_prompt(target)
        # 先播报；若 speak 抛异常，索引保持原值，状态保持一致。
        self._speak(prompt)
        self._index = target

    def _confirm_current(self) -> None:
        assert self._index is not None
        child_id, display_name = self._children[self._index]
        prompt = f"已选择：{display_name}"
        # 先播报；失败时 selected_child_id 保持 None，仍可重试确认。
        self._speak(prompt)
        self._selected_child_id = child_id
        self._state = "selected"
