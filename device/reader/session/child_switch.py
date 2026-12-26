"""FAM-11: 按孩子隔离的会话切换与异步结果令牌。

本模块只使用标准库，提供 :class:`ChildSessionSwitcher` 管理 ``child_id``。
首次选择孩子只提交身份，不调用任何回调；切换到不同孩子时严格按以下顺序执行：

1. ``save_checkpoint(old_child_id)``
2. ``cancel_pending(old_child_id)``
3. 提交新孩子，并递增代际（generation）

两个回调都成功后才提交新身份。任一回调抛出异常时，异常原样向上传播，当前孩子
和代际均保持不变，因此旧会话的令牌仍然有效。

回调幂等约定（调用方与回调实现者都必须遵守）
------------------------------------------------
两个回调都可能因失败重试而被多次调用，并且每次收到的都是同一个旧的
``old_child_id``：

* ``save_checkpoint(old_child_id)``：保存旧会话的检查点。在成功一次后必须可以再次
  成功调用，不能因为“已经保存过”而报错，也不能产生重复/破坏性的副作用。保存失败
  时不得留下会被下一次保存误认为“已完成”的半成品状态。
* ``cancel_pending(old_child_id)``：取消旧会话的问答并清理待播留言。必须可重复调用；
  即使上一次调用已经取消了一部分内容后才抛错，下一次调用也必须能安全完成剩余清理，
  且不能因为内容已被取消而报错。

回调以“抛出异常”表示失败，返回值会被忽略。回调本身不应提交新身份；新身份只由
切换器在两个回调成功后提交。切换失败后，调用方可以直接重试 ``switch_to``（目标可以
是同一个孩子，也可以是另一个合法孩子），无需人工回滚。

异步结果令牌
------------
``issue_token()`` 返回一个带代际的 :class:`SessionToken`。异步结果到达时，调用方必须用
``is_token_valid(token)``（或别名 ``validate_token``）校验后再应用结果。只有当前代际且
属于当前孩子的令牌有效。每次成功换人都会递增代际，所以换人后旧令牌永久失效，即使
之后又切回原来的孩子，旧令牌也不会恢复有效。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import unicodedata
from typing import Callable

__all__ = ["ChildSessionSwitcher", "SessionToken"]


@dataclass(frozen=True)
class SessionToken:
    """与某次会话身份绑定、带代际的异步结果令牌。

    令牌由 :meth:`ChildSessionSwitcher.issue_token` 创建，对调用方应视为不透明对象。
    ``generation`` 和 ``child_id`` 可用于日志或诊断，但不能仅凭这两个字段自行构造
    有效令牌（令牌还会校验签发它的切换器实例）。
    """

    generation: int
    child_id: str
    _issuer: object = field(default=None, repr=False, compare=False)


class ChildSessionSwitcher:
    """管理当前 ``child_id``，并在切换时保存旧检查点、取消旧待处理内容。"""

    def __init__(
        self,
        save_checkpoint: Callable[[str], object],
        cancel_pending: Callable[[str], object],
    ) -> None:
        if not callable(save_checkpoint):
            raise TypeError("save_checkpoint must be callable")
        if not callable(cancel_pending):
            raise TypeError("cancel_pending must be callable")

        self._save_checkpoint = save_checkpoint
        self._cancel_pending = cancel_pending
        self._current_child_id: str | None = None
        self._generation = 0
        self._issuer = object()

    @property
    def current_child_id(self) -> str | None:
        """当前已提交的孩子 ID；尚未选择孩子时为 ``None``。"""

        return self._current_child_id

    @property
    def generation(self) -> int:
        """当前会话代际；每次成功提交新的孩子身份时递增一次。"""

        return self._generation

    @property
    def current_token(self) -> SessionToken | None:
        """当前代际的令牌；尚未选择孩子时为 ``None``。"""

        if self._current_child_id is None:
            return None
        return self.issue_token()

    def switch_to(self, child_id: str) -> None:
        """切换到 ``child_id``。

        * 首次选择：不调用回调，直接提交身份。
        * 与当前孩子相同：幂等返回，不调用回调，不递增代际，令牌保持有效。
        * 切换到不同孩子：先调用保存回调，再调用取消回调；全部成功后才提交新身份
          并递增代际。回调失败时异常原样传播，旧身份和旧令牌保持不变，可直接重试。

        失败重试会对同一个 ``old_child_id`` 再次调用回调，因此回调必须满足模块文档
        中的幂等约定。回调的返回值被忽略，失败必须通过抛出异常表示。
        """

        new_child_id = self._validate_child_id(child_id)
        old_child_id = self._current_child_id

        if new_child_id == old_child_id:
            return

        if old_child_id is not None:
            self._save_checkpoint(old_child_id)
            self._cancel_pending(old_child_id)

        # 只有两个回调都成功返回后才提交身份与代际。
        self._current_child_id = new_child_id
        self._generation += 1

    def switch(self, child_id: str) -> None:
        """``switch_to`` 的别名。"""

        self.switch_to(child_id)

    def issue_token(self) -> SessionToken:
        """为当前已提交的孩子签发一个带代际的异步结果令牌。

        尚未选择任何孩子时抛出 ``RuntimeError``，因为此时不存在可绑定的会话身份。
        """

        if self._current_child_id is None:
            raise RuntimeError("cannot issue a token before a child is selected")
        return SessionToken(
            generation=self._generation,
            child_id=self._current_child_id,
            _issuer=self._issuer,
        )

    def is_token_valid(self, token: object) -> bool:
        """判断 ``token`` 是否属于当前孩子且处于当前代际。

        任何畸形、伪造、由其他切换器签发、或来自旧代际的令牌都只返回 ``False``，
        不会抛出异常。旧代际的令牌永久失效，切回旧孩子也不会重新有效。
        """

        if not isinstance(token, SessionToken):
            return False
        return (
            token._issuer is self._issuer
            and self._current_child_id is not None
            and token.generation == self._generation
            and token.child_id == self._current_child_id
        )

    def validate_token(self, token: object) -> bool:
        """``is_token_valid`` 的别名。"""

        return self.is_token_valid(token)

    @staticmethod
    def _validate_child_id(child_id: object) -> str:
        """校验孩子 ID：非空字符串，无首尾空白和控制/格式字符。"""

        if not isinstance(child_id, str):
            raise ValueError("child_id must be a non-empty string")
        if not child_id or child_id != child_id.strip():
            raise ValueError(
                "child_id must be non-empty and have no leading/trailing whitespace"
            )
        if any(unicodedata.category(char) in {"Cc", "Cf"} for char in child_id):
            raise ValueError("child_id must not contain control or format characters")
        return child_id
