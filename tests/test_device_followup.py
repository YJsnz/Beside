import asyncio
import unittest

from device.reader.dialogue.followup import (
    FollowupAnswer,
    FollowupController,
    FollowupState,
    FollowupStateError,
    FollowupStatus,
    FollowupToken,
    ReviewedBranch,
    run_followup,
)

TOKEN = FollowupToken(
    book_version="book-v3",
    session_id="session-7",
    question_token="question-42",
)
LOCAL = ReviewedBranch("本地已审核回答", ("local-ref",))
ALLOWED = ("ref-a", "ref-b")


class DeviceFollowupTests(unittest.IsolatedAsyncioTestCase):
    async def _assert_no_pending_tasks(self) -> None:
        await asyncio.sleep(0)
        current = asyncio.current_task()
        pending = [
            task
            for task in asyncio.all_tasks()
            if task is not current and not task.done()
        ]
        self.assertEqual(pending, [], f"存在泄漏的后台任务: {pending!r}")

    async def test_online_response_plays_within_timeout_when_current_and_allowed(self):
        plays = []
        observed_tokens = []

        async def request(token):
            observed_tokens.append(token)
            return FollowupAnswer(
                "在线回答",
                ("ref-a", "ref-b"),
                token=token,
            )

        controller = FollowupController(
            TOKEN,
            LOCAL,
            ALLOWED,
            request,
            plays.append,
            timeout=0.2,
        )
        outcome = await asyncio.wait_for(controller.run(), 1.0)

        self.assertEqual(observed_tokens, [TOKEN])
        self.assertEqual(outcome.status, FollowupStatus.ONLINE)
        self.assertEqual(outcome.text, "在线回答")
        self.assertEqual(outcome.citations, ("ref-a", "ref-b"))
        self.assertTrue(outcome.played)
        self.assertEqual(outcome.reason, "online")
        self.assertEqual(plays, ["在线回答"])
        self.assertEqual(controller.state, FollowupState.COMPLETED)
        await self._assert_no_pending_tasks()

    async def test_timeout_plays_local_branch_and_cancels_request(self):
        started = asyncio.Event()
        cancelled = asyncio.Event()
        plays = []

        async def request(token):
            started.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return FollowupAnswer("不应播放", (), token=token)

        async def play(text):
            plays.append(text)
            await asyncio.sleep(0)

        controller = FollowupController(
            TOKEN,
            LOCAL,
            ALLOWED,
            request,
            play,
            timeout=0.02,
        )
        outcome = await asyncio.wait_for(controller.run(), 1.0)

        self.assertTrue(started.is_set())
        self.assertTrue(cancelled.is_set())
        self.assertEqual(outcome.status, FollowupStatus.LOCAL_FALLBACK)
        self.assertEqual(outcome.text, LOCAL.text)
        self.assertEqual(outcome.citations, LOCAL.citations)
        self.assertTrue(outcome.played)
        self.assertEqual(outcome.reason, "timeout")
        self.assertEqual(plays, [LOCAL.text])
        self.assertEqual(controller.state, FollowupState.COMPLETED)
        await self._assert_no_pending_tasks()

    async def test_service_error_plays_local_branch(self):
        calls = 0
        plays = []

        async def request(token):
            nonlocal calls
            calls += 1
            raise RuntimeError("service unavailable")

        outcome = await asyncio.wait_for(
            run_followup(
                TOKEN,
                LOCAL,
                ALLOWED,
                request,
                plays.append,
                timeout=0.2,
            ),
            1.0,
        )

        self.assertEqual(calls, 1)
        self.assertEqual(outcome.status, FollowupStatus.LOCAL_FALLBACK)
        self.assertEqual(outcome.text, LOCAL.text)
        self.assertEqual(outcome.citations, LOCAL.citations)
        self.assertTrue(outcome.played)
        self.assertEqual(outcome.reason, "service_error")
        self.assertEqual(plays, [LOCAL.text])
        await self._assert_no_pending_tasks()

    async def test_skip_ends_immediately_cancels_request_and_never_plays(self):
        started = asyncio.Event()
        cancelled = asyncio.Event()
        plays = []

        async def request(token):
            started.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return FollowupAnswer("不应播放", ("ref-a",), token=token)

        controller = FollowupController(
            TOKEN,
            LOCAL,
            ALLOWED,
            request,
            plays.append,
            timeout=5.0,
        )
        run_task = asyncio.create_task(controller.run())
        await asyncio.wait_for(started.wait(), 1.0)

        controller.skip()
        outcome = await asyncio.wait_for(run_task, 1.0)

        self.assertTrue(cancelled.is_set())
        self.assertEqual(outcome.status, FollowupStatus.SKIPPED)
        self.assertIsNone(outcome.text)
        self.assertEqual(outcome.citations, ())
        self.assertFalse(outcome.played)
        self.assertEqual(outcome.reason, "skipped")
        self.assertEqual(plays, [])
        self.assertEqual(controller.state, FollowupState.SKIPPED)

        with self.assertRaises(FollowupStateError):
            await controller.run()
        self.assertEqual(plays, [])
        await self._assert_no_pending_tasks()

    async def test_cancel_book_switch_person_switch_and_exit_invalidate_old_result(self):
        scenarios = (
            ("cancel", "cancelled"),
            ("switch_book", "book_switched"),
            ("switch_person", "person_switched"),
            ("exit", "exited"),
        )

        for method_name, expected_reason in scenarios:
            with self.subTest(operation=method_name):
                started = asyncio.Event()
                cancelled = asyncio.Event()
                plays = []

                async def request(token):
                    started.set()
                    try:
                        await asyncio.sleep(10)
                    except asyncio.CancelledError:
                        cancelled.set()
                        raise
                    return FollowupAnswer("迟到在线回答", ("ref-a",), token=token)

                controller = FollowupController(
                    TOKEN,
                    LOCAL,
                    ALLOWED,
                    request,
                    plays.append,
                    timeout=5.0,
                )
                run_task = asyncio.create_task(controller.run())
                await asyncio.wait_for(started.wait(), 1.0)

                getattr(controller, method_name)()
                outcome = await asyncio.wait_for(run_task, 1.0)

                self.assertTrue(cancelled.is_set())
                self.assertEqual(outcome.status, FollowupStatus.INVALIDATED)
                self.assertIsNone(outcome.text)
                self.assertEqual(outcome.citations, ())
                self.assertFalse(outcome.played)
                self.assertEqual(outcome.reason, expected_reason)
                self.assertEqual(plays, [])
                self.assertEqual(controller.state, FollowupState.INVALIDATED)
                await self._assert_no_pending_tasks()

    async def test_cancelling_run_propagates_and_cancels_request(self):
        started = asyncio.Event()
        cancelled = asyncio.Event()
        plays = []

        async def request(token):
            started.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return FollowupAnswer("不应播放", ("ref-a",), token=token)

        controller = FollowupController(
            TOKEN,
            LOCAL,
            ALLOWED,
            request,
            plays.append,
            timeout=5.0,
        )
        run_task = asyncio.create_task(controller.run())
        await asyncio.wait_for(started.wait(), 1.0)

        run_task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await run_task

        self.assertTrue(cancelled.is_set())
        self.assertEqual(plays, [])
        self.assertEqual(controller.state, FollowupState.CANCELLED)
        await self._assert_no_pending_tasks()

    async def test_citation_out_of_bounds_falls_back_to_local_branch(self):
        plays = []

        async def request(token):
            return FollowupAnswer(
                "含越界引用的在线回答",
                ("ref-a", "ref-forbidden"),
                token=token,
            )

        controller = FollowupController(
            TOKEN,
            LOCAL,
            ALLOWED,
            request,
            plays.append,
            timeout=0.2,
        )
        outcome = await asyncio.wait_for(controller.run(), 1.0)

        self.assertEqual(outcome.status, FollowupStatus.LOCAL_FALLBACK)
        self.assertEqual(outcome.text, LOCAL.text)
        self.assertEqual(outcome.citations, LOCAL.citations)
        self.assertTrue(outcome.played)
        self.assertEqual(outcome.reason, "citation_out_of_bounds")
        self.assertEqual(plays, [LOCAL.text])
        self.assertEqual(controller.state, FollowupState.COMPLETED)
        await self._assert_no_pending_tasks()

    async def test_response_with_mismatched_token_falls_back_to_local_branch(self):
        plays = []
        old_token = FollowupToken(
            book_version="book-v2",
            session_id="session-7",
            question_token="question-42",
        )

        async def request(token):
            return FollowupAnswer("旧 token 回答", ("ref-a",), token=old_token)

        controller = FollowupController(
            TOKEN,
            LOCAL,
            ALLOWED,
            request,
            plays.append,
            timeout=0.2,
        )
        outcome = await asyncio.wait_for(controller.run(), 1.0)

        self.assertEqual(outcome.status, FollowupStatus.LOCAL_FALLBACK)
        self.assertEqual(outcome.text, LOCAL.text)
        self.assertTrue(outcome.played)
        self.assertEqual(outcome.reason, "token_mismatch")
        self.assertEqual(plays, [LOCAL.text])
        await self._assert_no_pending_tasks()

    async def test_late_result_after_timeout_is_ignored_and_does_not_replace_local(self):
        late_returned = asyncio.Event()
        plays = []

        async def request(token):
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                # 模拟不配合取消、迟到返回在线结果的请求。
                await asyncio.sleep(0.01)
                late_returned.set()
                return FollowupAnswer(
                    "超时后才返回的在线回答",
                    ("ref-a",),
                    token=token,
                )
            return FollowupAnswer("不应播放", (), token=token)

        controller = FollowupController(
            TOKEN,
            LOCAL,
            ALLOWED,
            request,
            plays.append,
            timeout=0.01,
        )
        outcome = await asyncio.wait_for(controller.run(), 1.0)

        self.assertTrue(late_returned.is_set())
        self.assertEqual(outcome.status, FollowupStatus.LOCAL_FALLBACK)
        self.assertEqual(outcome.text, LOCAL.text)
        self.assertEqual(outcome.reason, "timeout")
        self.assertEqual(plays, [LOCAL.text])

        await asyncio.sleep(0.02)
        self.assertEqual(plays, [LOCAL.text])
        self.assertEqual(controller.state, FollowupState.COMPLETED)
        await self._assert_no_pending_tasks()

    async def test_late_result_after_switch_neither_plays_nor_restores_old_text(self):
        started = asyncio.Event()
        late_returned = asyncio.Event()
        plays = []

        async def request(token):
            started.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                # 切书后旧请求仍延迟返回，必须被丢弃。
                await asyncio.sleep(0.01)
                late_returned.set()
                return FollowupAnswer(
                    "旧书在线回答",
                    ("ref-a",),
                    token=token,
                )
            return FollowupAnswer("不应播放", (), token=token)

        controller = FollowupController(
            TOKEN,
            LOCAL,
            ALLOWED,
            request,
            plays.append,
            timeout=5.0,
        )
        run_task = asyncio.create_task(controller.run())
        await asyncio.wait_for(started.wait(), 1.0)

        controller.switch_book()
        outcome = await asyncio.wait_for(run_task, 1.0)

        self.assertTrue(late_returned.is_set())
        self.assertEqual(outcome.status, FollowupStatus.INVALIDATED)
        self.assertIsNone(outcome.text)
        self.assertFalse(outcome.played)
        self.assertEqual(outcome.reason, "book_switched")
        self.assertEqual(plays, [])

        await asyncio.sleep(0.02)
        self.assertEqual(plays, [])
        self.assertEqual(controller.state, FollowupState.INVALIDATED)
        await self._assert_no_pending_tasks()

    async def test_duplicate_run_is_rejected_without_second_request_or_playback(self):
        calls = 0
        plays = []

        async def request(token):
            nonlocal calls
            calls += 1
            return FollowupAnswer("在线回答", ("ref-a",), token=token)

        controller = FollowupController(
            TOKEN,
            LOCAL,
            ALLOWED,
            request,
            plays.append,
            timeout=0.2,
        )
        first = await asyncio.wait_for(controller.run(), 1.0)

        with self.assertRaises(FollowupStateError):
            await controller.run()

        self.assertEqual(first.status, FollowupStatus.ONLINE)
        self.assertEqual(calls, 1)
        self.assertEqual(plays, ["在线回答"])
        self.assertEqual(controller.state, FollowupState.COMPLETED)
        await self._assert_no_pending_tasks()


if __name__ == "__main__":
    unittest.main()
