"""DEV-03 设备侧一次主动问答轮次编排。

本模块把一个“当前活跃的已发布主问题 + 识别文本”组织成一次设备侧主动问答：
调用方注入异步分支请求、已审核本地分支、允许引用、播报回调和恢复正文回调；
内部复用 :class:`followup.FollowupController` 完成请求超时回退与失效保护。

生命周期
========
``IDLE`` -> ``RUNNING`` ->
    ``COMPLETED``   正常响应或超时回退分支播放完成（随后恢复正文）
    ``SKIPPED``     跳过：立即取消在途请求，不播报，并恢复原正文状态
    ``INVALIDATED`` 切书 / 换人 / 退出 / cancel / invalidate 使旧结果失效
    ``CANCELLED``   ``run()`` 所在任务被外部取消
    ``FAILED``      播报回调或恢复正文回调抛出异常

恢复正文规则
============
* 正常播报或超时回退播报**完成后**调用 ``restore_body()`` 恢复原状态。
* ``skip()`` 立即调用 ``FollowupController.skip()`` 取消在途请求，不播报，
  并立即调用 ``restore_body()`` 恢复原状态。
* ``cancel()`` 与 ``run()`` 被外部取消时同样不播报；若轮次未被切书/换人/退出
  失效，则尝试调用 ``restore_body()`` 恢复原状态。
* ``switch_book()`` / ``switch_person()`` / ``exit()`` / 默认
  ``invalidate()`` 立即使旧结果失效并取消在途请求，**不会**恢复旧正文。
* ``restore_body()`` 最多调用一次；重复的终态操作或迟到的请求结果不会再次
  播报，也不会再次恢复正文。

异常与取消语义
==============
* 构造参数类型错误：``TypeError``；问题记录、引用范围等校验错误：
  :class:`InteractiveRoundValidationError` 及其子类（均为 ``ValueError``）。
* 重复调用 ``run()``：:class:`InteractiveRoundStateError`，不会发出第二次请求
  或第二次播报。
* 请求超时、请求抛出 ``Exception``、响应非法 / token 不匹配 / 引用越界：
  由 :class:`FollowupController` 内部消化并回退已审核本地分支，不向调用方
  抛出。
* 播报回调抛出的异常原样向上传播，状态为 ``FAILED``，不会再次播报；仍会尝试
  恢复正文（除非已被切书/换人/退出失效）。
* 正常完成后 ``restore_body()`` 抛出异常时，原异常向上传播且状态为 ``FAILED``。
* 外部取消 ``run()`` 时 :class:`asyncio.CancelledError` 原样传播；请求任务被
  取消并等待清理。请求若吞掉取消而迟到返回，其结果被 :class:`FollowupController`
  丢弃，绝不播报。

跨版引用保护
============
允许引用和本地分支引用都绑定到当前主问题的 ``book_id / edition_id / version``。
引用可以是普通 id，也可以是 ``<版本身份>::<id>`` 形式；版本身份必须匹配当前
问题的 ``edition_id``、``version``、``book_id::edition_id`` 或
``book_id::edition_id::version`` 之一。带其他版本身份的引用在构造时即被拒绝；
在线响应中不在当前允许集合内的引用（包括其他版本引用）由
:class:`FollowupController` 拒绝并回退本地分支。本地分支引用还必须位于允许
引用集合内。

纯标准库实现，不导入任何服务端代码。
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Optional, Tuple

from .followup import (
    DEFAULT_TIMEOUT,
    FollowupAnswer,
    FollowupController,
    FollowupOutcome,
    FollowupStatus,
    FollowupToken,
    ReviewedBranch,
)
from .scheduled_questions import (
    PUBLISHED_STATUS,
    PublishedQuestion,
    ScheduledQuestion,
)

__all__ = [
    "CitationOutOfScopeError",
    "CrossEditionReferenceError",
    "InteractiveRound",
    "InteractiveRoundController",
    "InteractiveRoundError",
    "InteractiveRoundOrchestrator",
    "InteractiveRoundResult",
    "InteractiveRoundState",
    "InteractiveRoundStateError",
    "InteractiveRoundValidationError",
    "InvalidMainQuestionError",
    "RoundOutcome",
    "RoundResult",
    "build_round_token",
    "edition_scope",
    "run_interactive_round",
]

_MISSING = object()
_REQUIRED_QUESTION_FIELDS = (
    "book_id",
    "edition_id",
    "version",
    "draft_id",
    "question",
)


class InteractiveRoundError(Exception):
    """主动问答轮次错误基类。"""


class InteractiveRoundValidationError(InteractiveRoundError, ValueError):
    """构造参数、主问题或引用范围不合法。"""


class InvalidMainQuestionError(InteractiveRoundValidationError):
    """主问题不是当前可用的已发布问题记录。"""


class CrossEditionReferenceError(InteractiveRoundValidationError):
    """引用显式绑定了其他书版，拒绝跨版引用。"""


class CitationOutOfScopeError(InteractiveRoundValidationError):
    """本地分支引用不在当前允许引用集合内。"""


class InteractiveRoundStateError(InteractiveRoundError, RuntimeError):
    """轮次状态不允许当前操作（例如重复运行）。"""


class InteractiveRoundState(str, Enum):
    """一次主动问答轮次的设备侧状态。"""

    IDLE = "idle"
    RUNNING = "running"
    COMPLETED = "completed"
    SKIPPED = "skipped"
    INVALIDATED = "invalidated"
    CANCELLED = "cancelled"
    FAILED = "failed"


@dataclass(frozen=True)
class InteractiveRoundResult:
    """一次主动问答轮次的终态结果。"""

    state: InteractiveRoundState
    status: FollowupStatus
    text: Optional[str]
    citations: Tuple[str, ...]
    played: bool
    restored: bool
    reason: str
    question: ScheduledQuestion
    token: FollowupToken
    outcome: FollowupOutcome

    @property
    def succeeded(self) -> bool:
        return self.state is InteractiveRoundState.COMPLETED


# 结果类型的语义别名。
RoundResult = InteractiveRoundResult
RoundOutcome = InteractiveRoundResult


def _has_field(payload: Any, name: str) -> bool:
    if isinstance(payload, Mapping):
        return name in payload
    return hasattr(payload, name)


def _get_field(payload: Any, name: str) -> Any:
    if isinstance(payload, Mapping):
        return payload.get(name, _MISSING)
    return getattr(payload, name, _MISSING)


def _is_published_marker(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() == PUBLISHED_STATUS
    return False


def _coerce_main_question(payload: Any) -> ScheduledQuestion:
    """接受已发布问题记录或等价映射，并返回规范化的已发布记录。"""

    if payload is None:
        raise InvalidMainQuestionError(
            "a published main question record is required"
        )
    if isinstance(payload, str):
        raise InvalidMainQuestionError(
            "main question must be a published question record"
        )

    if isinstance(payload, ScheduledQuestion):
        status = payload.status
        if not (
            isinstance(status, str)
            and status.strip().lower() == PUBLISHED_STATUS
            and payload.published
        ):
            raise InvalidMainQuestionError(
                "main question is not in the published state"
            )
        status_value = PUBLISHED_STATUS
        values = {name: getattr(payload, name, _MISSING)
                  for name in _REQUIRED_QUESTION_FIELDS}
        paragraph_id = getattr(payload, "insertion_paragraph_id", _MISSING)
    else:
        has_published = _has_field(payload, "published")
        has_status = _has_field(payload, "status")
        if not has_published and not has_status:
            raise InvalidMainQuestionError(
                "main question must explicitly declare a published state"
            )
        if has_published and not _is_published_marker(
            _get_field(payload, "published")
        ):
            raise InvalidMainQuestionError(
                "main question is not in the published state"
            )
        if has_status:
            status = _get_field(payload, "status")
            if not _is_published_marker(status):
                raise InvalidMainQuestionError(
                    "main question is not in the published state"
                )
        status_value = PUBLISHED_STATUS
        values = {
            name: _get_field(payload, name)
            for name in _REQUIRED_QUESTION_FIELDS
        }
        paragraph_id = _get_field(payload, "insertion_paragraph_id")

    for name, value in values.items():
        if value is _MISSING or value is None:
            raise InvalidMainQuestionError(
                "main question is missing required field: %s" % name
            )
        if not isinstance(value, str) or not value.strip():
            raise InvalidMainQuestionError(
                "%s must be a non-empty string" % name
            )
    if paragraph_id is _MISSING or paragraph_id is None:
        raise InvalidMainQuestionError(
            "main question is missing required field: "
            "insertion_paragraph_id"
        )
    if isinstance(paragraph_id, bool):
        raise InvalidMainQuestionError(
            "insertion_paragraph_id must not be a bool"
        )
    try:
        hash(paragraph_id)
    except TypeError as exc:
        raise InvalidMainQuestionError(
            "insertion_paragraph_id must be hashable"
        ) from exc

    return ScheduledQuestion(
        book_id=values["book_id"],
        edition_id=values["edition_id"],
        version=values["version"],
        draft_id=values["draft_id"],
        insertion_paragraph_id=paragraph_id,
        question=values["question"],
        status=status_value,
    )


def edition_scope(question: Any) -> str:
    """返回主问题对应的版本身份 ``book_id::edition_id::version``。"""

    q = _coerce_main_question(question)
    return "%s::%s::%s" % (q.book_id, q.edition_id, q.version)


def _edition_identifiers(question: ScheduledQuestion) -> Tuple[str, ...]:
    candidates = {
        question.edition_id,
        question.version,
        "%s::%s" % (question.book_id, question.edition_id),
        "%s::%s::%s" % (
            question.book_id,
            question.edition_id,
            question.version,
        ),
    }
    # 优先匹配较长的身份前缀，避免较短标识误匹配。
    return tuple(sorted(candidates, key=len, reverse=True))


def _check_reference_edition(
    reference: str, question: ScheduledQuestion
) -> str:
    """校验单个引用字符串是否属于当前书版；返回原引用。"""

    if not isinstance(reference, str) or not reference.strip():
        raise InteractiveRoundValidationError(
            "references must be non-empty strings"
        )
    if "::" not in reference:
        return reference
    for identifier in _edition_identifiers(question):
        prefix = identifier + "::"
        if reference.startswith(prefix):
            remainder = reference[len(prefix):]
            if not remainder.strip():
                raise InteractiveRoundValidationError(
                    "edition-qualified reference needs a non-empty id"
                )
            return reference
    raise CrossEditionReferenceError(
        "reference %r belongs to a different book edition" % (reference,)
    )


def _normalize_allowed_references(
    value: Iterable[str],
) -> Tuple[str, ...]:
    if isinstance(value, str):
        items = (value,)
    elif isinstance(value, (bytes, bytearray)):
        raise TypeError("allowed_references must be an iterable of strings")
    else:
        try:
            items = tuple(value)
        except TypeError as exc:
            raise TypeError(
                "allowed_references must be an iterable of strings"
            ) from exc
    if not all(isinstance(item, str) for item in items):
        raise TypeError("allowed_references elements must be strings")
    deduped = []
    seen = set()
    for item in items:
        if not item.strip():
            raise InteractiveRoundValidationError(
                "references must be non-empty strings"
            )
        if item not in seen:
            seen.add(item)
            deduped.append(item)
    return tuple(deduped)


def _normalize_citations(value: Any, field_name: str) -> Tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        items = (value,)
    elif isinstance(value, (bytes, bytearray)):
        raise InteractiveRoundValidationError(
            "%s must be an iterable of strings" % field_name
        )
    else:
        try:
            items = tuple(value)
        except TypeError as exc:
            raise InteractiveRoundValidationError(
                "%s must be an iterable of strings" % field_name
            ) from exc
    if not all(isinstance(item, str) for item in items):
        raise InteractiveRoundValidationError(
            "%s elements must all be strings" % field_name
        )
    for item in items:
        if not item.strip():
            raise InteractiveRoundValidationError(
                "%s elements must be non-empty strings" % field_name
            )
    return items


def _session_id_or_default(session_id: Any) -> str:
    if session_id is None:
        return "default"
    if not isinstance(session_id, str):
        raise TypeError("session_id must be a string")
    if not session_id.strip():
        raise InteractiveRoundValidationError(
            "session_id must be a non-empty string"
        )
    return session_id


def build_round_token(
    question: Any, *, session_id: Any = None
) -> FollowupToken:
    """为当前已发布主问题构造绑定书版与会话的追问 token。"""

    q = _coerce_main_question(question)
    return FollowupToken(
        book_version="%s::%s::%s" % (
            q.book_id,
            q.edition_id,
            q.version,
        ),
        session_id=_session_id_or_default(session_id),
        question_token=q.draft_id,
    )


def _make_request_caller(
    request: Callable[..., Any], recognized_text: str
) -> Callable[[FollowupToken], Any]:
    """适配注入的异步分支请求签名。

    主要协议为 ``request(token, recognized_text)``；同时兼容
    ``FollowupController`` 风格的一参 ``request(token)``、明确接收识别文本的
    一参 ``request(recognized_text)``，以及无参请求。
    """

    try:
        signature = inspect.signature(request)
    except (TypeError, ValueError):
        signature = None

    mode = "two"
    keyword_names: Tuple[str, ...] = ()
    if signature is not None:
        parameters = list(signature.parameters.values())
        positional = [
            parameter
            for parameter in parameters
            if parameter.kind in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
        ]
        has_varargs = any(
            parameter.kind is inspect.Parameter.VAR_POSITIONAL
            for parameter in parameters
        )
        keyword_only = [
            parameter
            for parameter in parameters
            if parameter.kind is inspect.Parameter.KEYWORD_ONLY
        ]
        if has_varargs or len(positional) >= 2:
            mode = "two"
        elif len(positional) == 1:
            name = positional[0].name.lower()
            token_names = (
                "token", "ticket", "ctx", "context", "request"
            )
            text_names = (
                "text", "answer", "recogn", "utter", "speech",
                "response", "transcript", "input",
            )
            if any(part in name for part in token_names):
                mode = "token"
            elif any(part in name for part in text_names):
                mode = "text"
            else:
                mode = "token"
        elif len(positional) == 0:
            names = tuple(parameter.name.lower() for parameter in keyword_only)
            lowered = {name: name for name in names}
            has_token_kw = any(
                any(part in name for part in ("token", "ticket"))
                for name in lowered
            )
            has_text_kw = any(
                any(part in name for part in (
                    "text", "answer", "recogn", "utter", "speech",
                    "response", "transcript",
                ))
                for name in lowered
            )
            if has_token_kw and has_text_kw:
                mode = "kwargs"
                keyword_names = names
            elif has_token_kw:
                mode = "kw_token"
                keyword_names = tuple(
                    name for name in names
                    if any(part in name for part in ("token", "ticket"))
                )
            elif has_text_kw:
                mode = "kw_text"
                keyword_names = tuple(
                    name for name in names
                    if any(part in name for part in (
                        "text", "answer", "recogn", "utter", "speech",
                        "response", "transcript",
                    ))
                )
            else:
                mode = "zero"

    def call(token: FollowupToken) -> Any:
        if mode == "two":
            return request(token, recognized_text)
        if mode == "token":
            return request(token)
        if mode == "text":
            return request(recognized_text)
        if mode == "zero":
            return request()
        if mode == "kw_token":
            return request(**{keyword_names[0]: token})
        if mode == "kw_text":
            return request(**{keyword_names[0]: recognized_text})
        # kwargs: first token-like name, first text-like name
        token_kw = next(
            name for name in keyword_names
            if any(part in name for part in ("token", "ticket"))
        )
        text_kw = next(
            name for name in keyword_names
            if any(part in name for part in (
                "text", "answer", "recogn", "utter", "speech",
                "response", "transcript",
            ))
        )
        return request(**{token_kw: token, text_kw: recognized_text})

    return call


class InteractiveRound:
    """设备侧一次主动问答轮次编排器。"""

    def __init__(
        self,
        question: Any,
        recognized_text: str,
        request: Callable[..., Any],
        local_branch: ReviewedBranch,
        allowed_references: Iterable[str],
        play: Callable[[str], Any],
        restore_body: Callable[[], Any],
        *,
        timeout: float = DEFAULT_TIMEOUT,
        session_id: Any = None,
    ) -> None:
        normalized_question = _coerce_main_question(question)
        if not isinstance(recognized_text, str):
            raise TypeError("recognized_text must be a string")
        if not callable(request):
            raise TypeError("request must be callable")
        if not isinstance(local_branch, ReviewedBranch):
            raise TypeError("local_branch must be a ReviewedBranch")
        if not callable(play):
            raise TypeError("play must be callable")
        if not callable(restore_body):
            raise TypeError("restore_body must be callable")
        if not isinstance(local_branch.text, str) or not local_branch.text.strip():
            raise InteractiveRoundValidationError(
                "local_branch.text must be a non-empty string"
            )

        allowed = _normalize_allowed_references(allowed_references)
        for reference in allowed:
            _check_reference_edition(reference, normalized_question)
        allowed_set = frozenset(allowed)

        citations = _normalize_citations(
            local_branch.citations, "local_branch.citations"
        )
        for citation in citations:
            _check_reference_edition(citation, normalized_question)
            if citation not in allowed_set:
                raise CitationOutOfScopeError(
                    "local branch citation %r is outside allowed references"
                    % (citation,)
                )
        normalized_branch = ReviewedBranch(
            local_branch.text, tuple(citations)
        )
        token = build_round_token(
            normalized_question, session_id=session_id
        )

        self._question = normalized_question
        self._recognized_text = recognized_text
        self._request = request
        self._local_branch = normalized_branch
        self._allowed_references = allowed_set
        self._play = play
        self._restore_body = restore_body
        self._token = token

        self._state = InteractiveRoundState.IDLE
        self._started = False
        self._play_started = False
        self._played = False
        self._played_text: Optional[str] = None
        self._restore_attempted = False
        self._restored = False
        self._restore_error: Optional[BaseException] = None
        self._suppress_restore = False
        self._outcome: Optional[FollowupOutcome] = None

        self._request_caller = _make_request_caller(
            request, recognized_text
        )
        # 由 FollowupController 负责一次请求、总超时回退、token/引用校验和
        # 跳过/取消/切换失效保护。
        self._controller = FollowupController(
            token,
            normalized_branch,
            allowed,
            self._request_branches,
            self._play_branch,
            timeout=timeout,
        )

    # ------------------------------------------------------------------
    # 只读属性
    # ------------------------------------------------------------------
    @property
    def state(self) -> InteractiveRoundState:
        return self._state

    @property
    def started(self) -> bool:
        return self._started

    @property
    def finished(self) -> bool:
        return self._state not in (
            InteractiveRoundState.IDLE,
            InteractiveRoundState.RUNNING,
        )

    @property
    def question(self) -> ScheduledQuestion:
        return self._question

    @property
    def recognized_text(self) -> str:
        return self._recognized_text

    @property
    def local_branch(self) -> ReviewedBranch:
        return self._local_branch

    @property
    def allowed_references(self) -> frozenset:
        return self._allowed_references

    @property
    def token(self) -> FollowupToken:
        return self._token

    @property
    def timeout(self) -> float:
        return self._controller.timeout

    @property
    def outcome(self) -> Optional[FollowupOutcome]:
        return self._outcome

    @property
    def played(self) -> bool:
        return self._played

    @property
    def played_text(self) -> Optional[str]:
        return self._played_text

    @property
    def restored(self) -> bool:
        return self._restored

    @property
    def restore_error(self) -> Optional[BaseException]:
        return self._restore_error

    @property
    def controller(self) -> FollowupController:
        return self._controller

    # ------------------------------------------------------------------
    # 失效/跳过控制（同步方法，可立即取消在途请求）
    # ------------------------------------------------------------------
    def skip(self) -> bool:
        """跳过本轮：立即取消请求、不播报并立即恢复原正文状态。"""

        if self._state not in (
            InteractiveRoundState.IDLE,
            InteractiveRoundState.RUNNING,
        ):
            return False
        if self._play_started:
            # 播报已提交，不能再跳过或破坏正常收尾。
            return False

        self._controller.skip()
        if self._state in (
            InteractiveRoundState.IDLE,
            InteractiveRoundState.RUNNING,
        ):
            self._state = InteractiveRoundState.SKIPPED
        if not self._suppress_restore:
            self._restore_once()
        return True

    def cancel(self) -> bool:
        """用户取消本轮：旧结果失效、不播报；同阅读现场恢复正文。"""

        if self._state not in (
            InteractiveRoundState.IDLE,
            InteractiveRoundState.RUNNING,
        ):
            return False
        if self._play_started:
            return False

        self._controller.cancel()
        if self._state in (
            InteractiveRoundState.IDLE,
            InteractiveRoundState.RUNNING,
        ):
            self._state = InteractiveRoundState.INVALIDATED
        if not self._suppress_restore:
            self._restore_once()
        return True

    def switch_book(self) -> bool:
        """切书：使旧轮次结果失效，且不恢复旧正文。"""

        return self._invalidate(self._controller.switch_book)

    def switch_person(self) -> bool:
        """换人：使旧轮次结果失效，且不恢复旧正文。"""

        return self._invalidate(self._controller.switch_person)

    def exit(self) -> bool:
        """退出：使旧轮次结果失效，且不恢复旧正文。"""

        return self._invalidate(self._controller.exit)

    def close(self) -> bool:
        return self.exit()

    def invalidate(self, reason: str = "invalidated", *, restore: bool = False) -> bool:
        """以自定义原因失效旧轮次。

        默认不恢复旧正文；只有显式 ``restore=True`` 时在未播报阶段恢复。
        """

        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason must be a non-empty string")
        if self._state not in (
            InteractiveRoundState.IDLE,
            InteractiveRoundState.RUNNING,
        ):
            return False
        if self._play_started:
            self._controller.invalidate(reason.strip())
            self._suppress_restore = True
            return True

        self._controller.invalidate(reason.strip())
        if self._state in (
            InteractiveRoundState.IDLE,
            InteractiveRoundState.RUNNING,
        ):
            self._state = InteractiveRoundState.INVALIDATED
        if restore:
            self._restore_once()
        else:
            self._suppress_restore = True
        return True

    # ------------------------------------------------------------------
    # 运行入口
    # ------------------------------------------------------------------
    async def run(self) -> InteractiveRoundResult:
        """执行唯一一次主动问答轮次。

        重复调用（包括并发重复调用）抛出 :class:`InteractiveRoundStateError`，
        不会重复请求或重复播报。
        """

        if self._started:
            raise InteractiveRoundStateError(
                "this interactive round has already been started"
            )
        self._started = True
        if self._state is InteractiveRoundState.IDLE:
            self._state = InteractiveRoundState.RUNNING

        try:
            outcome = await self._controller.run()
        except asyncio.CancelledError:
            if self._state in (
                InteractiveRoundState.IDLE,
                InteractiveRoundState.RUNNING,
            ):
                self._state = InteractiveRoundState.CANCELLED
            if not self._suppress_restore:
                self._restore_once(suppress_errors=True)
            raise
        except BaseException:
            if self._state in (
                InteractiveRoundState.IDLE,
                InteractiveRoundState.RUNNING,
            ):
                self._state = InteractiveRoundState.FAILED
            if not self._suppress_restore:
                # 播报回调失败时仍尽量恢复正文，但不覆盖原始异常。
                self._restore_once(suppress_errors=True)
            raise

        return self._finish_outcome(outcome)

    # ------------------------------------------------------------------
    # 内部实现
    # ------------------------------------------------------------------
    async def _request_branches(self, token: FollowupToken) -> Any:
        result = self._request_caller(token)
        if inspect.isawaitable(result):
            return await result
        return result

    async def _play_branch(self, text: str) -> None:
        # 防御性保护：FollowupController 已保证只提交一次，这里再保证即使
        # 出现重复结果也不会第二次调用播报回调。
        if self._play_started or self._played:
            return
        self._play_started = True
        result = self._play(text)
        if inspect.isawaitable(result):
            await result
        self._played = True
        self._played_text = text

    def _restore_once(
        self, *, suppress_errors: bool = False
    ) -> bool:
        if self._restore_attempted:
            if self._restore_error is not None and not suppress_errors:
                raise self._restore_error
            return self._restored
        if self._suppress_restore:
            return False

        self._restore_attempted = True
        try:
            result = self._restore_body()
            if inspect.isawaitable(result):
                close = getattr(result, "close", None)
                if callable(close):
                    close()
                raise TypeError("restore_body must be synchronous")
        except BaseException as exc:
            self._restore_error = exc
            if not suppress_errors:
                raise
            return False
        self._restored = True
        return True

    def _finish_outcome(
        self, outcome: FollowupOutcome
    ) -> InteractiveRoundResult:
        self._outcome = outcome

        if outcome.status is FollowupStatus.SKIPPED:
            if self._state in (
                InteractiveRoundState.IDLE,
                InteractiveRoundState.RUNNING,
            ):
                self._state = InteractiveRoundState.SKIPPED
            if (
                self._state is InteractiveRoundState.SKIPPED
                and not self._suppress_restore
                and not self._restore_attempted
            ):
                self._restore_once()
        elif outcome.status is FollowupStatus.INVALIDATED:
            if self._state in (
                InteractiveRoundState.IDLE,
                InteractiveRoundState.RUNNING,
            ):
                self._state = InteractiveRoundState.INVALIDATED
        else:
            if self._state in (
                InteractiveRoundState.IDLE,
                InteractiveRoundState.RUNNING,
            ):
                self._state = InteractiveRoundState.COMPLETED
            if not self._suppress_restore:
                try:
                    self._restore_once()
                except BaseException:
                    if self._state is InteractiveRoundState.COMPLETED:
                        self._state = InteractiveRoundState.FAILED
                    raise

        return InteractiveRoundResult(
            state=self._state,
            status=outcome.status,
            text=outcome.text,
            citations=tuple(outcome.citations),
            played=bool(outcome.played and self._played),
            restored=self._restored,
            reason=outcome.reason,
            question=self._question,
            token=self._token,
            outcome=outcome,
        )

    def _invalidate(self, action: Callable[[], None]) -> bool:
        if self._state not in (
            InteractiveRoundState.IDLE,
            InteractiveRoundState.RUNNING,
        ):
            return False
        if self._play_started:
            # 播报已经开始：旧结果不再改变，但切书/换人/退出后绝不恢复旧正文。
            action()
            self._suppress_restore = True
            return True
        action()
        if self._state in (
            InteractiveRoundState.IDLE,
            InteractiveRoundState.RUNNING,
        ):
            self._state = InteractiveRoundState.INVALIDATED
        self._suppress_restore = True
        return True


async def run_interactive_round(
    question: Any,
    recognized_text: str,
    request: Callable[..., Any],
    local_branch: ReviewedBranch,
    allowed_references: Iterable[str],
    play: Callable[[str], Any],
    restore_body: Callable[[], Any],
    *,
    timeout: float = DEFAULT_TIMEOUT,
    session_id: Any = None,
) -> InteractiveRoundResult:
    """一次性便捷入口，返回终态结果。"""

    round_ = InteractiveRound(
        question,
        recognized_text,
        request,
        local_branch,
        allowed_references,
        play,
        restore_body,
        timeout=timeout,
        session_id=session_id,
    )
    return await round_.run()


# 兼容不同命名习惯的别名。
InteractiveRoundController = InteractiveRound
InteractiveRoundOrchestrator = InteractiveRound
