"""DEV-03 设备侧主动问答轮次编排测试（纯标准库）。"""

from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from device.reader.dialogue.followup import (  # noqa: E402
    FollowupAnswer,
    FollowupStatus,
    FollowupToken,
    ReviewedBranch,
)
from device.reader.dialogue.interactive_round import (  # noqa: E402
    CitationOutOfScopeError,
    CrossEditionReferenceError,
    InteractiveRound,
    InteractiveRoundState,
    InteractiveRoundStateError,
    InvalidMainQuestionError,
    build_round_token,
    edition_scope,
    run_interactive_round,
)
from device.reader.dialogue.scheduled_questions import (  # noqa: E402
    PUBLISHED_STATUS,
    ScheduledQuestion,
)


def make_question(
    *,
    book_id: str = "book-1",
    edition_id: str = "ed-1",
    version: str = "v1",
    draft_id: str = "draft-1",
    paragraph_id: str = "p-3",
    text: str = "小兔子为什么跳得高？",
) -> ScheduledQuestion:
    return ScheduledQuestion(
        book_id=book_id,
        edition_id=edition_id,
        version=version,
        draft_id=draft_id,
        insertion_paragraph_id=paragraph_id,
        question=text,
        status=PUBLISHED_STATUS,
    )


class InteractiveRoundTests(unittest.IsolatedAsyncioTestCase):
    async def test_normal_online_playback_then_restore(self) -> None:
        events = []
        request_calls = []

        async def request(token, recognized_text):
            request_calls.append((token, recognized_text))
            return FollowupAnswer(
                "在线分支：因为它后腿很有力。",
                ("ref-1", "ref-2"),
                token=token,
            )

        async def play(text):
            events.append(("play_start", text))
            await asyncio.sleep(0)
            events.append(("play_end", text))

        def restore_body():
            events.append(("restore",))

        round_ = InteractiveRound(
            make_question(),
            "因为它腿长",
            request,
            ReviewedBranch("本地分支：再读一读第三段。", ("ref-1",)),
            ("ref-1", "ref-2"),
            play,
            restore_body,
            session_id="session-a",
        )

        result = await round_.run()

        self.assertEqual(result.state, InteractiveRoundState.COMPLETED)
        self.assertEqual(result.status, FollowupStatus.ONLINE)
        self.assertEqual(result.text, "在线分支：因为它后腿很有力。")
        self.assertEqual(result.citations, ("ref-1", "ref-2"))
        self.assertTrue(result.played)
        self.assertTrue(result.restored)
        self.assertEqual(result.reason, "online")
        self.assertEqual(len(request_calls), 1)
        token, recognized_text = request_calls[0]
        self.assertEqual(recognized_text, "因为它腿长")
        self.assertEqual(token.book_version, "book-1::ed-1::v1")
        self.assertEqual(token.session_id, "session-a")
        self.assertEqual(token.question_token, "draft-1")
        self.assertEqual(result.token, token)
        self.assertEqual(
            events,
            [
                ("play_start", "在线分支：因为它后腿很有力。"),
                ("play_end", "在线分支：因为它后腿很有力。"),
                ("restore",),
            ],
        )

    async def test_one_argument_request_and_async_play_supported(self) -> None:
        seen = []

        async def request(token):
            seen.append(token)
            return FollowupAnswer("one-arg online", ("ref-1",), token=token)

        async def play(text):
            await asyncio.sleep(0)
            played.append(text)

        played = []
        restored = []

        round_ = InteractiveRound(
            make_question(),
            "回答",
            request,
            ReviewedBranch("local", ("ref-1",)),
            ("ref-1",),
            play,
            lambda: restored.append(True),
        )
        result = await round_.run()
        self.assertEqual(result.status, FollowupStatus.ONLINE)
        self.assertEqual(seen, [result.token])
        self.assertEqual(played, ["one-arg online"])
        self.assertEqual(restored, [True])

    async def test_timeout_falls_back_to_local_branch_then_restores(self) -> None:
        events = []
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def request(token, recognized_text):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        def play(text):
            events.append(("play", text))

        def restore_body():
            events.append(("restore",))

        round_ = InteractiveRound(
            make_question(),
            "不知道",
            request,
            ReviewedBranch("本地回退分支", ("ref-1",)),
            ("ref-1",),
            play,
            restore_body,
            timeout=0.02,
        )
        result = await asyncio.wait_for(round_.run(), timeout=1.0)

        self.assertTrue(started.is_set())
        self.assertTrue(cancelled.is_set())
        self.assertEqual(result.state, InteractiveRoundState.COMPLETED)
        self.assertEqual(result.status, FollowupStatus.LOCAL_FALLBACK)
        self.assertEqual(result.text, "本地回退分支")
        self.assertEqual(result.citations, ("ref-1",))
        self.assertTrue(result.played)
        self.assertTrue(result.restored)
        self.assertEqual(result.reason, "timeout")
        self.assertEqual(events, [("play", "本地回退分支"), ("restore",)])

    async def test_skip_cancels_immediately_does_not_play_and_restores(self) -> None:
        events = []
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def request(token, recognized_text):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        round_ = InteractiveRound(
            make_question(),
            "回答",
            request,
            ReviewedBranch("本地分支", ("ref-1",)),
            ("ref-1",),
            lambda text: events.append(("play", text)),
            lambda: events.append(("restore",)),
        )
        run_task = asyncio.create_task(round_.run())
        await started.wait()

        handled = round_.skip()
        self.assertTrue(handled)
        # 跳过立即恢复正文，不等待在途请求清理完成。
        self.assertEqual(events, [("restore",)])

        result = await asyncio.wait_for(run_task, timeout=1.0)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(result.state, InteractiveRoundState.SKIPPED)
        self.assertEqual(result.status, FollowupStatus.SKIPPED)
        self.assertFalse(result.played)
        self.assertTrue(result.restored)
        self.assertEqual(result.text, None)
        self.assertEqual(round_.state, InteractiveRoundState.SKIPPED)
        self.assertTrue(round_.restored)
        self.assertEqual(events, [("restore",)])

    async def test_external_cancel_propagates_without_play_and_restores(self) -> None:
        events = []
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def request(token, recognized_text):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        round_ = InteractiveRound(
            make_question(),
            "回答",
            request,
            ReviewedBranch("本地分支", ("ref-1",)),
            ("ref-1",),
            lambda text: events.append(("play", text)),
            lambda: events.append(("restore",)),
        )
        run_task = asyncio.create_task(round_.run())
        await started.wait()
        run_task.cancel()

        with self.assertRaises(asyncio.CancelledError):
            await run_task

        self.assertTrue(cancelled.is_set())
        self.assertEqual(round_.state, InteractiveRoundState.CANCELLED)
        self.assertEqual(events, [("restore",)])
        self.assertEqual(round_.played_text, None)

    async def test_cancel_method_invalidates_without_play_and_restores(self) -> None:
        events = []
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def request(token, recognized_text):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        round_ = InteractiveRound(
            make_question(),
            "回答",
            request,
            ReviewedBranch("本地分支", ("ref-1",)),
            ("ref-1",),
            lambda text: events.append(("play", text)),
            lambda: events.append(("restore",)),
        )
        run_task = asyncio.create_task(round_.run())
        await started.wait()

        self.assertTrue(round_.cancel())
        self.assertEqual(events, [("restore",)])

        result = await asyncio.wait_for(run_task, timeout=1.0)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(result.state, InteractiveRoundState.INVALIDATED)
        self.assertEqual(result.status, FollowupStatus.INVALIDATED)
        self.assertFalse(result.played)
        self.assertTrue(result.restored)
        self.assertEqual(result.reason, "cancelled")
        self.assertEqual(events, [("restore",)])

    async def test_switch_book_person_and_exit_invalidate_without_restore(self) -> None:
        cases = (
            ("switch_book", "book_switched"),
            ("switch_person", "person_switched"),
            ("exit", "exited"),
        )
        for method_name, expected_reason in cases:
            with self.subTest(method=method_name):
                events = []
                started = asyncio.Event()
                cancelled = asyncio.Event()

                async def request(token, recognized_text):
                    started.set()
                    try:
                        await asyncio.Event().wait()
                    except asyncio.CancelledError:
                        cancelled.set()
                        raise

                round_ = InteractiveRound(
                    make_question(),
                    "回答",
                    request,
                    ReviewedBranch("本地分支", ("ref-1",)),
                    ("ref-1",),
                    lambda text: events.append(("play", text)),
                    lambda: events.append(("restore",)),
                )
                run_task = asyncio.create_task(round_.run())
                await started.wait()
                self.assertTrue(getattr(round_, method_name)())

                result = await asyncio.wait_for(run_task, timeout=1.0)
                self.assertTrue(cancelled.is_set())
                self.assertEqual(result.state, InteractiveRoundState.INVALIDATED)
                self.assertEqual(result.status, FollowupStatus.INVALIDATED)
                self.assertFalse(result.played)
                self.assertFalse(result.restored)
                self.assertEqual(result.reason, expected_reason)
                self.assertEqual(events, [])
                self.assertFalse(round_.restored)

    async def test_late_response_after_timeout_is_discarded(self) -> None:
        events = []
        late_returned = asyncio.Event()

        async def request(token, recognized_text):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                # 忽略取消，迟到返回在线结果。
                late_returned.set()
                return FollowupAnswer("迟到的在线结果", ("ref-1",), token=token)

        round_ = InteractiveRound(
            make_question(),
            "回答",
            request,
            ReviewedBranch("本地回退", ("ref-1",)),
            ("ref-1",),
            lambda text: events.append(("play", text)),
            lambda: events.append(("restore",)),
            timeout=0.02,
        )
        result = await asyncio.wait_for(round_.run(), timeout=1.0)

        self.assertTrue(late_returned.is_set())
        self.assertEqual(result.status, FollowupStatus.LOCAL_FALLBACK)
        self.assertEqual(result.text, "本地回退")
        self.assertTrue(result.played)
        self.assertTrue(result.restored)
        self.assertEqual(events, [("play", "本地回退"), ("restore",)])

    async def test_late_response_after_skip_is_discarded(self) -> None:
        events = []
        started = asyncio.Event()
        late_returned = asyncio.Event()

        async def request(token, recognized_text):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                late_returned.set()
                return FollowupAnswer("迟到的在线结果", ("ref-1",), token=token)

        round_ = InteractiveRound(
            make_question(),
            "回答",
            request,
            ReviewedBranch("本地回退", ("ref-1",)),
            ("ref-1",),
            lambda text: events.append(("play", text)),
            lambda: events.append(("restore",)),
        )
        run_task = asyncio.create_task(round_.run())
        await started.wait()
        self.assertTrue(round_.skip())
        result = await asyncio.wait_for(run_task, timeout=1.0)

        self.assertTrue(late_returned.is_set())
        self.assertEqual(result.status, FollowupStatus.SKIPPED)
        self.assertFalse(result.played)
        self.assertEqual(events, [("restore",)])

    async def test_duplicate_run_and_repeated_terminal_calls_do_not_replay(self) -> None:
        play_calls = []
        restore_calls = []
        request_calls = []

        async def request(token, recognized_text):
            request_calls.append(recognized_text)
            return FollowupAnswer("正常结果", ("ref-1",), token=token)

        round_ = InteractiveRound(
            make_question(),
            "回答",
            request,
            ReviewedBranch("本地回退", ("ref-1",)),
            ("ref-1",),
            lambda text: play_calls.append(text),
            lambda: restore_calls.append(True),
        )
        result = await round_.run()
        self.assertEqual(result.status, FollowupStatus.ONLINE)
        self.assertEqual(play_calls, ["正常结果"])
        self.assertEqual(restore_calls, [True])

        with self.assertRaises(InteractiveRoundStateError):
            await round_.run()
        self.assertEqual(request_calls, ["回答"])
        self.assertEqual(play_calls, ["正常结果"])
        self.assertEqual(restore_calls, [True])
        self.assertFalse(round_.skip())
        self.assertFalse(round_.cancel())
        self.assertFalse(round_.switch_book())
        self.assertFalse(round_.switch_person())
        self.assertFalse(round_.exit())
        self.assertEqual(play_calls, ["正常结果"])
        self.assertEqual(restore_calls, [True])

    async def test_play_callback_failure_propagates_and_restores_once(self) -> None:
        play_calls = []
        restore_calls = []

        async def request(token, recognized_text):
            return FollowupAnswer("要播报的结果", ("ref-1",), token=token)

        def play(text):
            play_calls.append(text)
            raise RuntimeError("play failed")

        round_ = InteractiveRound(
            make_question(),
            "回答",
            request,
            ReviewedBranch("本地回退", ("ref-1",)),
            ("ref-1",),
            play,
            lambda: restore_calls.append(True),
        )
        with self.assertRaisesRegex(RuntimeError, "play failed"):
            await round_.run()

        self.assertEqual(round_.state, InteractiveRoundState.FAILED)
        self.assertEqual(play_calls, ["要播报的结果"])
        self.assertEqual(restore_calls, [True])
        with self.assertRaises(InteractiveRoundStateError):
            await round_.run()
        self.assertEqual(len(play_calls), 1)
        self.assertEqual(len(restore_calls), 1)

    async def test_restore_callback_failure_propagates(self) -> None:
        play_calls = []
        restore_calls = []

        async def request(token, recognized_text):
            return FollowupAnswer("要播报的结果", ("ref-1",), token=token)

        def restore_body():
            restore_calls.append(True)
            raise ValueError("restore failed")

        round_ = InteractiveRound(
            make_question(),
            "回答",
            request,
            ReviewedBranch("本地回退", ("ref-1",)),
            ("ref-1",),
            lambda text: play_calls.append(text),
            restore_body,
        )
        with self.assertRaisesRegex(ValueError, "restore failed"):
            await round_.run()

        self.assertEqual(round_.state, InteractiveRoundState.FAILED)
        self.assertEqual(play_calls, ["要播报的结果"])
        self.assertEqual(restore_calls, [True])
        with self.assertRaises(InteractiveRoundStateError):
            await round_.run()
        self.assertEqual(len(play_calls), 1)
        self.assertEqual(len(restore_calls), 1)

    async def test_request_error_falls_back_to_local_branch(self) -> None:
        played = []
        restored = []

        async def request(token, recognized_text):
            raise RuntimeError("service unavailable")

        round_ = InteractiveRound(
            make_question(),
            "回答",
            request,
            ReviewedBranch("本地回退", ("ref-1",)),
            ("ref-1",),
            lambda text: played.append(text),
            lambda: restored.append(True),
        )
        result = await round_.run()

        self.assertEqual(result.status, FollowupStatus.LOCAL_FALLBACK)
        self.assertEqual(result.text, "本地回退")
        self.assertEqual(result.reason, "service_error")
        self.assertEqual(played, ["本地回退"])
        self.assertEqual(restored, [True])

    async def test_cross_edition_references_are_rejected_or_fall_back(self) -> None:
        async def request_ok(token, recognized_text):
            return FollowupAnswer(
                "在线结果", ("ed-1::ref-1",), token=token
            )

        # 允许引用本身带其他版本，构造即拒绝。
        with self.assertRaises(CrossEditionReferenceError):
            InteractiveRound(
                make_question(),
                "回答",
                request_ok,
                ReviewedBranch("本地回退", ()),
                ("other-edition::ref-1",),
                lambda text: None,
                lambda: None,
            )

        # 本地分支引用必须在允许集合内。
        with self.assertRaises(CitationOutOfScopeError):
            InteractiveRound(
                make_question(),
                "回答",
                request_ok,
                ReviewedBranch("本地回退", ("ed-1::ref-2",)),
                ("ed-1::ref-1",),
                lambda text: None,
                lambda: None,
            )

        # 同版本限定引用允许通过，并在线播报。
        played = []
        restored = []
        round_ok = InteractiveRound(
            make_question(),
            "回答",
            request_ok,
            ReviewedBranch("本地回退", ("ed-1::ref-1",)),
            ("ed-1::ref-1",),
            lambda text: played.append(text),
            lambda: restored.append(True),
        )
        result_ok = await round_ok.run()
        self.assertEqual(result_ok.status, FollowupStatus.ONLINE)
        self.assertEqual(played, ["在线结果"])
        self.assertEqual(restored, [True])

        # 在线响应引用跨版引用 -> FollowupController 拒绝并回退本地分支。
        async def request_cross(token, recognized_text):
            return FollowupAnswer(
                "跨版在线结果", ("ed-2::ref-1",), token=token
            )

        played.clear()
        restored.clear()
        round_cross = InteractiveRound(
            make_question(),
            "回答",
            request_cross,
            ReviewedBranch("本地回退", ("ed-1::ref-1",)),
            ("ed-1::ref-1",),
            lambda text: played.append(text),
            lambda: restored.append(True),
        )
        result_cross = await round_cross.run()
        self.assertEqual(result_cross.status, FollowupStatus.LOCAL_FALLBACK)
        self.assertEqual(result_cross.reason, "citation_out_of_bounds")
        self.assertEqual(result_cross.text, "本地回退")
        self.assertEqual(played, ["本地回退"])
        self.assertEqual(restored, [True])

        # 响应 token 属于旧版本 -> 回退本地分支。
        async def request_old_token(token, recognized_text):
            return FollowupAnswer(
                "旧版在线结果",
                ("ed-1::ref-1",),
                token=FollowupToken(
                    "book-1::ed-1::v0", "default", "draft-1"
                ),
            )

        played.clear()
        restored.clear()
        round_old = InteractiveRound(
            make_question(),
            "回答",
            request_old_token,
            ReviewedBranch("本地回退", ("ed-1::ref-1",)),
            ("ed-1::ref-1",),
            lambda text: played.append(text),
            lambda: restored.append(True),
        )
        result_old = await round_old.run()
        self.assertEqual(result_old.status, FollowupStatus.LOCAL_FALLBACK)
        self.assertEqual(result_old.reason, "token_mismatch")
        self.assertEqual(played, ["本地回退"])
        self.assertEqual(restored, [True])

    async def test_question_and_constructor_validation(self) -> None:
        async def request(token, recognized_text):
            return FollowupAnswer("ok", (), token=token)

        def play(text):
            return None

        def restore():
            return None

        with self.assertRaises(InvalidMainQuestionError):
            InteractiveRound(
                {
                    "book_id": "book-1",
                    "edition_id": "ed-1",
                    "version": "v1",
                    "draft_id": "draft-1",
                    "insertion_paragraph_id": "p-3",
                    "question": "未发布",
                    "status": "draft",
                },
                "回答",
                request,
                ReviewedBranch("本地", ("ref-1",)),
                ("ref-1",),
                play,
                restore,
            )

        with self.assertRaises(InvalidMainQuestionError):
            InteractiveRound(
                {
                    "book_id": "book-1",
                    "edition_id": "ed-1",
                    "version": "v1",
                    "draft_id": "draft-1",
                    "insertion_paragraph_id": "p-3",
                    "question": "缺少发布状态",
                },
                "回答",
                request,
                ReviewedBranch("本地", ("ref-1",)),
                ("ref-1",),
                play,
                restore,
            )

        with self.assertRaises(TypeError):
            InteractiveRound(
                make_question(),
                123,
                request,
                ReviewedBranch("本地", ("ref-1",)),
                ("ref-1",),
                play,
                restore,
            )

        with self.assertRaises(TypeError):
            InteractiveRound(
                make_question(),
                "回答",
                "not-callable",
                ReviewedBranch("本地", ()),
                (),
                play,
                restore,
            )

        with self.assertRaises(TypeError):
            InteractiveRound(
                make_question(),
                "回答",
                request,
                ReviewedBranch("本地", ()),
                (),
                play,
                "not-callable",
            )

        # 等价的已发布映射记录可被接受。
        mapping_question = {
            "book_id": "book-1",
            "edition_id": "ed-1",
            "version": "v1",
            "draft_id": "draft-1",
            "insertion_paragraph_id": "p-3",
            "question": "主问题",
            "published": True,
        }
        self.assertEqual(edition_scope(mapping_question), "book-1::ed-1::v1")
        token = build_round_token(mapping_question, session_id="s1")
        self.assertEqual(token.book_version, "book-1::ed-1::v1")
        self.assertEqual(token.question_token, "draft-1")
        self.assertEqual(token.session_id, "s1")

        played = []
        restored = []
        result = await run_interactive_round(
            mapping_question,
            "回答",
            lambda token, text: FollowupAnswer("便捷入口结果", (), token=token),
            ReviewedBranch("本地", ()),
            (),
            lambda text: played.append(text),
            lambda: restored.append(True),
        )
        self.assertEqual(result.status, FollowupStatus.ONLINE)
        self.assertEqual(played, ["便捷入口结果"])
        self.assertEqual(restored, [True])

        with self.assertRaises(TypeError):
            build_round_token(mapping_question, session_id=123)


if __name__ == "__main__":
    unittest.main()
