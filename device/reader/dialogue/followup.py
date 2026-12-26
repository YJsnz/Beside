"""R18-04 设备追问超时回退。

纯标准库 asyncio 实现，不发起任何网络、文件或子进程操作。

生命周期
========
``IDLE`` -> ``RUNNING`` -> ``COMPLETED``（在线或本地分支已播报）
                      -> ``SKIPPED``（用户跳过）
                      -> ``INVALIDATED``（取消/切书/换人/退出等使旧结果失效）
                      -> ``CANCELLED``（运行任务被外部取消，或请求自行取消）
                      -> ``FAILED``（播报回调抛出异常）

* 每个 :class:`FollowupController` 最多调用一次 :meth:`run`；重复调用（包括并发
  重复调用）抛出 :class:`FollowupStateError`，不会发出第二次请求或第二次播报。
* 请求只执行一次；总超时由 ``timeout`` 控制。超时、服务异常、响应格式非法或
  引用越界时，只要当前 token/代次仍有效，就播报已审核的本地分支。
* 只有响应在超时内完成、当前代次未失效、响应自带的 token（若填写）匹配且所有
  引用都位于允许集合内，才会播放在线响应。
* 跳过、取消、切书、换人、退出会立即使旧代次失效并取消在途请求；旧请求即使
  忽略取消而迟到返回，其结果也会被丢弃，既不播报也不回写/恢复旧正文。
* 请求在独立 Task 中运行，但所有退出路径都会取消并 await 清理该 Task，不留下
  后台任务。调用方取消 ``run()`` 时，取消会传播给请求并最终以
  :class:`asyncio.CancelledError` 传播给调用方。

异常约定
========
* 构造参数错误：``TypeError`` / ``ValueError``。
* 重复运行：:class:`FollowupStateError`。
* 请求超时、请求抛出 ``Exception``、响应非法/引用越界：内部消化并回退本地分支，
  不作为异常抛出。
* ``asyncio.CancelledError``：外部取消 ``run()`` 或请求自身取消时向上传播；请求
  任务会被取消并等待结束。因此注入的异步请求应配合取消（让
  ``CancelledError`` 正常结束/传播），以便超时、跳过和取消能及时完成清理。
* 播报回调抛出的异常不会被吞掉：原样向上传播，状态置为 ``FAILED``，且不会
  再次播报。
"""

from __future__ import annotations

import asyncio
import inspect
import math
from dataclasses import dataclass
from enum import Enum
from typing import (
    Awaitable,
    Callable,
    Iterable,
    Optional,
    Tuple,
    Union,
)

__all__ = [
    "DEFAULT_TIMEOUT",
    "FollowupAnswer",
    "FollowupController",
    "FollowupOutcome",
    "FollowupResult",
    "FollowupState",
    "FollowupStateError",
    "FollowupStatus",
    "FollowupToken",
    "ReviewedBranch",
    "run_followup",
]

DEFAULT_TIMEOUT = 8.0


class FollowupStateError(RuntimeError):
    """每次追问控制器只允许运行一次；重复运行抛出此异常。"""


class FollowupState(str, Enum):
    """控制器生命周期状态。"""

    IDLE = "idle"
    RUNNING = "running"
    COMPLETED = "completed"
    SKIPPED = "skipped"
    INVALIDATED = "invalidated"
    CANCELLED = "cancelled"
    FAILED = "failed"


class FollowupStatus(str, Enum):
    """一次运行的结果来源。"""

    ONLINE = "online"
    LOCAL_FALLBACK = "local_fallback"
    SKIPPED = "skipped"
    INVALIDATED = "invalidated"


@dataclass(frozen=True)
class FollowupToken:
    """当前追问所绑定的书版 / 会话 / 题目 token。"""

    book_version: str
    session_id: str
    question_token: str


@dataclass(frozen=True)
class ReviewedBranch:
    """已审核的本地回退分支。"""

    text: str
    citations: Tuple[str, ...] = ()


@dataclass(frozen=True)
class FollowupAnswer:
    """在线追问响应。

    ``token`` 可选；若填写，必须与当前 :class:`FollowupToken` 完全一致，
    否则该在线响应被拒绝并回退本地审核分支。
    """

    text: str
    citations: Tuple[str, ...] = ()
    token: Optional[FollowupToken] = None


@dataclass(frozen=True)
class FollowupOutcome:
    """一次追问的最终结果。"""

    status: FollowupStatus
    text: Optional[str]
    citations: Tuple[str, ...]
    played: bool
    reason: str


# 语义化别名，便于调用方按结果命名。
FollowupResult = FollowupOutcome


def _normalize_citations(value: object, field_name: str) -> Tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    try:
        items = tuple(value)  # type: ignore[arg-type]
    except TypeError as exc:
        raise ValueError(f"{field_name} 必须是字符串可迭代对象") from exc
    if not all(isinstance(item, str) for item in items):
        raise ValueError(f"{field_name} 的元素必须全部是字符串")
    return items


def _normalize_allowed_references(
    value: Iterable[str],
) -> frozenset:
    if isinstance(value, str):
        return frozenset((value,))
    try:
        items = tuple(value)
    except TypeError as exc:
        raise TypeError("allowed_references 必须是字符串可迭代对象") from exc
    if not all(isinstance(item, str) for item in items):
        raise TypeError("allowed_references 的元素必须全部是字符串")
    return frozenset(items)


class FollowupController:
    """单次设备追问控制器（在线一次，失败/超时回退本地审核分支）。"""

    def __init__(
        self,
        token: FollowupToken,
        local_branch: ReviewedBranch,
        allowed_references: Iterable[str],
        request: Callable[[FollowupToken], Awaitable[FollowupAnswer]],
        play: Callable[[str], Union[Awaitable[None], None]],
        *,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        if not isinstance(token, FollowupToken):
            raise TypeError("token 必须是 FollowupToken")
        if not isinstance(local_branch, ReviewedBranch):
            raise TypeError("local_branch 必须是 ReviewedBranch")
        if not isinstance(local_branch.text, str) or not local_branch.text.strip():
            raise ValueError("local_branch.text 必须是非空字符串")
        local_citations = _normalize_citations(
            local_branch.citations, "local_branch.citations"
        )
        if not callable(request):
            raise TypeError("request 必须是可调用对象")
        if not callable(play):
            raise TypeError("play 必须是可调用对象")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(float(timeout))
            or timeout <= 0
        ):
            raise ValueError("timeout 必须是有限正数")

        self._token = token
        self._local_branch = ReviewedBranch(local_branch.text, local_citations)
        self._allowed_references = _normalize_allowed_references(
            allowed_references
        )
        self._request = request
        self._play = play
        self._timeout = float(timeout)

        self._state = FollowupState.IDLE
        self._started = False
        self._committed = False
        self._stop_reason: Optional[str] = None
        self._generation = 0
        self._request_task: Optional[asyncio.Task] = None

    @property
    def state(self) -> FollowupState:
        return self._state

    @property
    def token(self) -> FollowupToken:
        return self._token

    @property
    def local_branch(self) -> ReviewedBranch:
        return self._local_branch

    @property
    def allowed_references(self) -> frozenset:
        return self._allowed_references

    @property
    def timeout(self) -> float:
        return self._timeout

    @property
    def stop_reason(self) -> Optional[str]:
        return self._stop_reason

    # ------------------------------------------------------------------
    # 失效/跳过控制（同步方法，可在事件循环中的任意回调里调用）
    # ------------------------------------------------------------------
    def skip(self) -> None:
        """立即结束本次追问、取消在途请求，且不播报任何内容。"""

        self._stop("skipped", FollowupState.SKIPPED)

    def cancel(self) -> None:
        """使用户取消使旧结果失效；不抛 CancelledError，run 返回 INVALIDATED。"""

        self._stop("cancelled", FollowupState.INVALIDATED)

    def switch_book(self) -> None:
        """切书：旧结果失效并取消在途请求。"""

        self._stop("book_switched", FollowupState.INVALIDATED)

    def switch_person(self) -> None:
        """换人：旧结果失效并取消在途请求。"""

        self._stop("person_switched", FollowupState.INVALIDATED)

    def exit(self) -> None:
        """退出：旧结果失效并取消在途请求。"""

        self._stop("exited", FollowupState.INVALIDATED)

    def invalidate(self, reason: str = "invalidated") -> None:
        """以自定义原因使旧结果失效。"""

        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason 必须是非空字符串")
        self._stop(reason.strip(), FollowupState.INVALIDATED)

    # ------------------------------------------------------------------
    # 运行入口
    # ------------------------------------------------------------------
    async def run(self) -> FollowupOutcome:
        """执行唯一一次追问。重复调用抛出 :class:`FollowupStateError`。"""

        if self._started:
            raise FollowupStateError("该追问已经运行过，最多只能追问一次")
        self._started = True

        # 运行前已被跳过/失效：不请求、不播报，直接返回对应终态。
        if self._stop_reason is not None:
            return self._stop_outcome(self._stop_reason)

        self._state = FollowupState.RUNNING
        try:
            return await self._execute(self._generation, self._token)
        except asyncio.CancelledError:
            task = self._request_task
            if task is not None:
                if not task.done():
                    task.cancel()
                await self._drain_request(task)
                self._request_task = None
            if self._state is FollowupState.RUNNING:
                self._state = FollowupState.CANCELLED
            raise
        except BaseException:
            if self._state is FollowupState.RUNNING:
                self._state = FollowupState.FAILED
            raise

    # ------------------------------------------------------------------
    # 内部实现
    # ------------------------------------------------------------------
    async def _call_request(self, token: FollowupToken) -> FollowupAnswer:
        result = self._request(token)
        if inspect.isawaitable(result):
            return await result
        return result

    async def _execute(
        self, generation: int, token: FollowupToken
    ) -> FollowupOutcome:
        request_task = asyncio.create_task(self._call_request(token))
        self._request_task = request_task
        try:
            try:
                done, _pending = await asyncio.wait(
                    {request_task}, timeout=self._timeout
                )
            except asyncio.CancelledError:
                request_task.cancel()
                await self._drain_request(request_task)
                raise

            # 跳过/切换/退出可能取消了请求并让 wait 返回已取消任务；
            # 必须先检查失效原因，任何旧结果都不得进入播报路径。
            stop_reason = self._stop_reason
            if stop_reason is not None:
                await self._drain_request(request_task)
                return self._stop_outcome(stop_reason)

            if not self._is_current(token, generation):
                await self._drain_request(request_task)
                return self._mark_invalidated("stale_token")

            if not done:
                # 总超时：取消并等待请求清理，随后使用本地审核分支。
                # 若请求吞掉取消后迟到返回，_drain_request 会丢弃其结果。
                request_task.cancel()
                await self._drain_request(request_task)

                stop_reason = self._stop_reason
                if stop_reason is not None:
                    return self._stop_outcome(stop_reason)
                if not self._is_current(token, generation):
                    return self._mark_invalidated("stale_token")
                return await self._play_choice(
                    token,
                    generation,
                    FollowupStatus.LOCAL_FALLBACK,
                    self._local_branch.text,
                    self._local_branch.citations,
                    "timeout",
                )

            if request_task.cancelled():
                # 没有被跳过/失效，也不是超时；请求自身被取消，传播取消。
                raise asyncio.CancelledError()

            try:
                answer = request_task.result()
            except asyncio.CancelledError:
                raise
            except Exception:
                return await self._play_fallback(
                    token, generation, "service_error"
                )

            rejection, validated = self._validate_answer(answer, token)
            if rejection is not None:
                return await self._play_fallback(
                    token, generation, rejection
                )

            text, citations = validated
            return await self._play_choice(
                token,
                generation,
                FollowupStatus.ONLINE,
                text,
                citations,
                "online",
            )
        finally:
            if self._request_task is request_task:
                self._request_task = None
            if not request_task.done():
                request_task.cancel()
            await self._drain_request(request_task)

    async def _play_fallback(
        self, token: FollowupToken, generation: int, reason: str
    ) -> FollowupOutcome:
        stop_reason = self._stop_reason
        if stop_reason is not None:
            return self._stop_outcome(stop_reason)
        if not self._is_current(token, generation):
            return self._mark_invalidated("stale_token")
        return await self._play_choice(
            token,
            generation,
            FollowupStatus.LOCAL_FALLBACK,
            self._local_branch.text,
            self._local_branch.citations,
            reason,
        )

    async def _play_choice(
        self,
        token: FollowupToken,
        generation: int,
        status: FollowupStatus,
        text: str,
        citations: Tuple[str, ...],
        reason: str,
    ) -> FollowupOutcome:
        stop_reason = self._stop_reason
        if stop_reason is not None:
            return self._stop_outcome(stop_reason)
        if not self._is_current(token, generation) or self._committed:
            return self._mark_invalidated("stale_token")

        # 从检查到调用播报回调之间没有 await，切换/跳过无法插入；
        # 一旦提交播报，后续切换不会再次播报或恢复旧正文。
        self._committed = True
        try:
            result = self._play(text)
            if inspect.isawaitable(result):
                await result
        except asyncio.CancelledError:
            if self._state is FollowupState.RUNNING:
                self._state = FollowupState.CANCELLED
            raise

        self._state = FollowupState.COMPLETED
        return FollowupOutcome(
            status=status,
            text=text,
            citations=tuple(citations),
            played=True,
            reason=reason,
        )

    def _validate_answer(
        self, answer: object, token: FollowupToken
    ) -> Tuple[Optional[str], Tuple[str, Tuple[str, ...]]]:
        if not isinstance(answer, FollowupAnswer):
            return "invalid_response", ("", ())
        if answer.token is not None and answer.token != token:
            return "token_mismatch", ("", ())
        if not isinstance(answer.text, str) or not answer.text.strip():
            return "invalid_response", ("", ())
        try:
            citations = _normalize_citations(
                answer.citations, "answer.citations"
            )
        except ValueError:
            return "invalid_response", ("", ())
        if any(citation not in self._allowed_references for citation in citations):
            return "citation_out_of_bounds", ("", ())
        return None, (answer.text, citations)

    def _is_current(self, token: FollowupToken, generation: int) -> bool:
        return (
            token == self._token
            and generation == self._generation
            and self._stop_reason is None
            and self._state is FollowupState.RUNNING
        )

    def _stop(self, reason: str, terminal_state: FollowupState) -> None:
        # 已进入播报提交阶段或已经终态：只推进代次，使任何残留结果失效，
        # 不再改写生命周期，也不二次播报。
        if self._committed or self._state not in (
            FollowupState.IDLE,
            FollowupState.RUNNING,
        ):
            self._generation += 1
            return

        if self._stop_reason is None:
            self._stop_reason = reason
        self._generation += 1
        self._state = terminal_state
        task = self._request_task
        if task is not None and not task.done():
            task.cancel()

    def _stop_outcome(self, reason: str) -> FollowupOutcome:
        if reason == "skipped":
            return FollowupOutcome(
                status=FollowupStatus.SKIPPED,
                text=None,
                citations=(),
                played=False,
                reason=reason,
            )
        return FollowupOutcome(
            status=FollowupStatus.INVALIDATED,
            text=None,
            citations=(),
            played=False,
            reason=reason,
        )

    def _mark_invalidated(self, reason: str) -> FollowupOutcome:
        if self._stop_reason is None:
            self._stop_reason = reason
        if self._state is FollowupState.RUNNING:
            self._state = FollowupState.INVALIDATED
        self._generation += 1
        return FollowupOutcome(
            status=FollowupStatus.INVALIDATED,
            text=None,
            citations=(),
            played=False,
            reason=reason,
        )

    @staticmethod
    async def _drain_request(task: asyncio.Task) -> None:
        """等待被取消/已完成的请求任务收尾，并吞掉陈旧结果或异常。"""

        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass


async def run_followup(
    token: FollowupToken,
    local_branch: ReviewedBranch,
    allowed_references: Iterable[str],
    request: Callable[[FollowupToken], Awaitable[FollowupAnswer]],
    play: Callable[[str], Union[Awaitable[None], None]],
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> FollowupOutcome:
    """一次性便捷入口；需要跳过/切换失效控制时直接使用控制器。"""

    controller = FollowupController(
        token,
        local_branch,
        allowed_references,
        request,
        play,
        timeout=timeout,
    )
    return await controller.run()
