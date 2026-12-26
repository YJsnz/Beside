"""FAM-10 ChildSelection 单元测试（仅标准库 unittest）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from device.reader.session.child_selection import ChildSelection


class ButtonEvent:
    """最小 ButtonEvent 兼容对象：只暴露 key / kind 属性。"""

    def __init__(self, key, kind):
        self.key = key
        self.kind = kind


class RecordingSpeak:
    """记录播报文本，并可按调用序号注入失败。"""

    def __init__(self, fail_on_calls=()):
        self.calls = []
        self.attempts = 0
        self.fail_on_calls = set(fail_on_calls)

    def __call__(self, text):
        self.attempts += 1
        if self.attempts in self.fail_on_calls:
            raise RuntimeError(f"speaker failure #{self.attempts}")
        self.calls.append(text)


def short(key):
    return ButtonEvent(key, "short")


def long_press(key):
    return ButtonEvent(key, "long")


class SingleChildTests(unittest.TestCase):
    def test_single_child_is_default_prompted_and_selected(self):
        speak = RecordingSpeak()
        selection = ChildSelection(["child-1"], ["小明"], speak)

        self.assertEqual(selection.selected_child_id, "child-1")
        self.assertEqual(selection.state, "selected")
        self.assertEqual(len(speak.calls), 1)
        self.assertIn("小明", speak.calls[0])

    def test_single_child_cancel_and_restart(self):
        speak = RecordingSpeak()
        selection = ChildSelection(["child-1"], ["小明"], speak)

        selection.handle_event(short("finish"))
        self.assertIsNone(selection.selected_child_id)
        self.assertEqual(selection.state, "cancelled")
        self.assertIn("取消", speak.calls[-1])

        selection.restart()
        self.assertEqual(selection.selected_child_id, "child-1")
        self.assertIn("小明", speak.calls[-1])


class MultiChildTests(unittest.TestCase):
    def setUp(self):
        self.speak = RecordingSpeak()
        self.ids = ["c1", "c2", "c3"]
        self.names = ["小明", "小红", "小刚"]
        self.selection = ChildSelection(self.ids, self.names, self.speak)

    def test_initial_state_is_unconfirmed_with_first_candidate(self):
        self.assertIsNone(self.selection.selected_child_id)
        self.assertEqual(self.selection.state, "selecting")
        self.assertEqual(self.selection.current_child_id, "c1")
        self.assertEqual(len(self.speak.calls), 1)
        self.assertIn("小明", self.speak.calls[0])
        self.assertIn("请选择", self.speak.calls[0])

    def test_listen_confirms_current_candidate(self):
        self.selection.handle_event(short("listen"))

        self.assertEqual(self.selection.selected_child_id, "c1")
        self.assertEqual(self.selection.state, "selected")
        self.assertIn("已选择", self.speak.calls[-1])
        self.assertIn("小明", self.speak.calls[-1])

    def test_next_and_previous_cycle_with_wraparound(self):
        self.selection.handle_event(short("next"))
        self.assertEqual(self.selection.current_child_id, "c2")
        self.assertIn("小红", self.speak.calls[-1])
        self.assertIsNone(self.selection.selected_child_id)

        self.selection.handle_event(short("next"))
        self.assertEqual(self.selection.current_child_id, "c3")
        self.assertIn("小刚", self.speak.calls[-1])

        self.selection.handle_event(short("next"))
        self.assertEqual(self.selection.current_child_id, "c1")
        self.assertIn("小明", self.speak.calls[-1])

        self.selection.handle_event(short("previous"))
        self.assertEqual(self.selection.current_child_id, "c3")
        self.assertIn("小刚", self.speak.calls[-1])

        self.selection.handle_event(short("previous"))
        self.assertEqual(self.selection.current_child_id, "c2")

        self.selection.handle_event(short("previous"))
        self.assertEqual(self.selection.current_child_id, "c1")

    def test_confirm_after_cycling_selects_highlighted_child(self):
        self.selection.handle_event(short("next"))
        self.selection.handle_event(short("next"))
        self.selection.handle_event(short("listen"))
        self.assertEqual(self.selection.selected_child_id, "c3")
        self.assertIn("小刚", self.speak.calls[-1])

    def test_finish_cancels_without_confirmation(self):
        self.selection.handle_event(short("next"))
        self.selection.handle_event(short("finish"))

        self.assertIsNone(self.selection.selected_child_id)
        self.assertEqual(self.selection.state, "cancelled")
        self.assertIn("取消", self.speak.calls[-1])

        # 取消后按键不再确认，必须 restart()。
        call_count = len(self.speak.calls)
        self.selection.handle_event(short("listen"))
        self.selection.handle_event(short("next"))
        self.assertIsNone(self.selection.selected_child_id)
        self.assertEqual(len(self.speak.calls), call_count)

    def test_finish_after_confirmation_clears_selection(self):
        self.selection.handle_event(short("listen"))
        self.assertEqual(self.selection.selected_child_id, "c1")

        self.selection.handle_event(short("finish"))
        self.assertIsNone(self.selection.selected_child_id)
        self.assertEqual(self.selection.state, "cancelled")
        self.assertIn("取消", self.speak.calls[-1])

    def test_restart_clears_selection_and_returns_to_first_candidate(self):
        self.selection.handle_event(short("next"))
        self.selection.handle_event(short("listen"))
        self.assertEqual(self.selection.selected_child_id, "c2")

        self.selection.restart()
        self.assertIsNone(self.selection.selected_child_id)
        self.assertEqual(self.selection.current_child_id, "c1")
        self.assertEqual(self.selection.state, "selecting")
        self.assertIn("小明", self.speak.calls[-1])

        # 重选另一个儿童。
        self.selection.handle_event(short("next"))
        self.selection.handle_event(short("next"))
        self.selection.handle_event(short("listen"))
        self.assertEqual(self.selection.selected_child_id, "c3")

    def test_restart_after_cancel_allows_new_selection(self):
        self.selection.handle_event(short("finish"))
        self.assertIsNone(self.selection.selected_child_id)

        self.selection.restart()
        self.selection.handle_event(short("next"))
        self.selection.handle_event(short("listen"))
        self.assertEqual(self.selection.selected_child_id, "c2")

    def test_selected_state_ignores_navigation_and_repeat_listen(self):
        self.selection.handle_event(short("listen"))
        calls_after_confirm = len(self.speak.calls)

        self.selection.handle_event(short("next"))
        self.selection.handle_event(short("previous"))
        self.selection.handle_event(short("listen"))

        self.assertEqual(self.selection.selected_child_id, "c1")
        self.assertEqual(len(self.speak.calls), calls_after_confirm)


class EmptyListTests(unittest.TestCase):
    def test_empty_list_prompts_clearly_and_cannot_confirm(self):
        speak = RecordingSpeak()
        selection = ChildSelection([], [], speak)

        self.assertIsNone(selection.selected_child_id)
        self.assertTrue(selection.is_empty)
        self.assertEqual(selection.state, "empty")
        self.assertEqual(len(speak.calls), 1)
        self.assertIn("没有", speak.calls[0])
        self.assertIn("无法确认", speak.calls[0])

        selection.handle_event(short("listen"))
        self.assertIsNone(selection.selected_child_id)
        self.assertEqual(selection.state, "empty")
        self.assertIn("没有", speak.calls[-1])

        selection.handle_event(short("previous"))
        selection.handle_event(short("next"))
        self.assertIsNone(selection.selected_child_id)
        self.assertEqual(selection.state, "empty")

        selection.restart()
        self.assertIsNone(selection.selected_child_id)
        self.assertIn("没有", speak.calls[-1])

    def test_empty_list_finish_does_not_select(self):
        speak = RecordingSpeak()
        selection = ChildSelection([], [], speak)
        selection.handle_event(short("finish"))
        self.assertIsNone(selection.selected_child_id)
        self.assertEqual(selection.state, "empty")


class InvalidInputTests(unittest.TestCase):
    def test_invalid_ids_and_names_are_rejected_without_speech(self):
        speak = RecordingSpeak()
        cases = [
            ([""], ["小明"]),
            (["   "], ["小明"]),
            (["c1", "c1"], ["小明", "小红"]),
            ([" c1 ", "c1"], ["小明", "小红"]),
            (["c1"], [""]),
            (["c1"], ["   "]),
            (["c1", "c2"], ["小明"]),
            (["c1"], ["小明", "小红"]),
            ([None], ["小明"]),
            (["c1"], [None]),
            ([123], ["小明"]),
            (["c1"], [123]),
            ("c1", ["小明"]),
        ]
        for ids, names in cases:
            with self.subTest(ids=ids, names=names):
                with self.assertRaises(ValueError):
                    ChildSelection(ids, names, speak)
        self.assertEqual(speak.calls, [])

    def test_missing_or_invalid_containers_and_speak(self):
        speak = RecordingSpeak()
        with self.assertRaises(ValueError):
            ChildSelection(None, ["小明"], speak)
        with self.assertRaises(ValueError):
            ChildSelection(["c1"], None, speak)
        with self.assertRaises(ValueError):
            ChildSelection(["c1"], "小明", speak)
        with self.assertRaises(ValueError):
            ChildSelection(["c1", "c2"], ["小明"], speak)
        with self.assertRaises(TypeError):
            ChildSelection(["c1", "c2"], ["小明", "小红"], None)
        with self.assertRaises(TypeError):
            ChildSelection(["c1"], ["小明"], "not-callable")
        with self.assertRaises(ValueError):
            ChildSelection(["c1"], ["小明"], speak, children=[("c1", "小明")])

    def test_empty_pairs_and_pair_forms(self):
        speak = RecordingSpeak()
        selection = ChildSelection([], speak=speak)
        self.assertTrue(selection.is_empty)

        speak2 = RecordingSpeak()
        selection2 = ChildSelection([("c1", "小明"), ("c2", "小红")], speak=speak2)
        self.assertIsNone(selection2.selected_child_id)
        selection2.handle_event(short("next"))
        selection2.handle_event(short("listen"))
        self.assertEqual(selection2.selected_child_id, "c2")

        speak3 = RecordingSpeak()
        selection3 = ChildSelection(children=[("c1", "小明")], speak=speak3)
        self.assertEqual(selection3.selected_child_id, "c1")

        # 两参数 (children_pairs, speak) 写法。
        speak4 = RecordingSpeak()
        selection4 = ChildSelection([("c1", "小明")], speak4)
        self.assertEqual(selection4.selected_child_id, "c1")


class EventCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.speak = RecordingSpeak()
        self.selection = ChildSelection(["c1", "c2"], ["小明", "小红"], self.speak)

    def test_long_press_is_ignored_for_all_keys(self):
        calls_before = len(self.speak.calls)
        for key in ("previous", "next", "listen", "finish"):
            with self.subTest(key=key):
                self.selection.handle_event(long_press(key))
        self.assertIsNone(self.selection.selected_child_id)
        self.assertEqual(self.selection.current_child_id, "c1")
        self.assertEqual(self.selection.state, "selecting")
        self.assertEqual(len(self.speak.calls), calls_before)

    def test_unknown_key_kind_and_malformed_events_are_ignored(self):
        calls_before = len(self.speak.calls)
        for event in (
            short("menu"),
            ButtonEvent("previous", "double"),
            ButtonEvent("listen", "unknown"),
            ButtonEvent(None, "short"),
            ButtonEvent("next", None),
            object(),
            None,
            "not-an-event",
        ):
            with self.subTest(event=event):
                self.selection.handle_event(event)
        self.assertIsNone(self.selection.selected_child_id)
        self.assertEqual(self.selection.current_child_id, "c1")
        self.assertEqual(len(self.speak.calls), calls_before)

    def test_key_and_kind_are_case_insensitive_and_enum_value_aware(self):
        class EnumLike:
            def __init__(self, value):
                self.value = value

        self.selection.handle_event(ButtonEvent("NEXT", "SHORT"))
        self.assertEqual(self.selection.current_child_id, "c2")

        self.selection.handle_event(
            ButtonEvent(EnumLike("listen"), EnumLike("short_press"))
        )
        self.assertEqual(self.selection.selected_child_id, "c2")

    def test_event_only_needs_key_and_kind_attributes(self):
        class MinimalEvent:
            key = "previous"
            kind = "tap"

        self.selection.handle_event(MinimalEvent())
        self.assertEqual(self.selection.current_child_id, "c2")


class SpeechFailureTests(unittest.TestCase):
    def test_initial_prompt_failure_propagates(self):
        speak = RecordingSpeak(fail_on_calls=[1])
        with self.assertRaises(RuntimeError):
            ChildSelection(["c1", "c2"], ["小明", "小红"], speak)

    def test_navigation_failure_propagates_and_keeps_index(self):
        speak = RecordingSpeak(fail_on_calls=[2])
        selection = ChildSelection(["c1", "c2", "c3"], ["小明", "小红", "小刚"], speak)

        with self.assertRaises(RuntimeError):
            selection.handle_event(short("next"))

        self.assertEqual(selection.current_child_id, "c1")
        self.assertIsNone(selection.selected_child_id)
        self.assertEqual(selection.state, "selecting")
        self.assertEqual(len(speak.calls), 1)

        # 故障消失后重试成功，状态从原候选继续推进。
        selection.handle_event(short("next"))
        self.assertEqual(selection.current_child_id, "c2")
        self.assertEqual(len(speak.calls), 2)

    def test_confirm_failure_propagates_and_does_not_select(self):
        speak = RecordingSpeak(fail_on_calls=[3])
        selection = ChildSelection(["c1", "c2"], ["小明", "小红"], speak)
        selection.handle_event(short("next"))

        with self.assertRaises(RuntimeError):
            selection.handle_event(short("listen"))

        self.assertIsNone(selection.selected_child_id)
        self.assertEqual(selection.state, "selecting")
        self.assertEqual(selection.current_child_id, "c2")

        # 重试确认成功且选中当前候选。
        selection.handle_event(short("listen"))
        self.assertEqual(selection.selected_child_id, "c2")
        self.assertEqual(selection.state, "selected")

    def test_finish_failure_propagates_and_keeps_selection(self):
        speak = RecordingSpeak(fail_on_calls=[3])
        selection = ChildSelection(["c1", "c2"], ["小明", "小红"], speak)
        selection.handle_event(short("listen"))
        self.assertEqual(selection.selected_child_id, "c1")

        with self.assertRaises(RuntimeError):
            selection.handle_event(short("finish"))

        self.assertEqual(selection.selected_child_id, "c1")
        self.assertEqual(selection.state, "selected")

        selection.handle_event(short("finish"))
        self.assertIsNone(selection.selected_child_id)
        self.assertEqual(selection.state, "cancelled")

    def test_restart_failure_propagates_and_keeps_previous_state(self):
        speak = RecordingSpeak(fail_on_calls=[3])
        selection = ChildSelection(["c1", "c2"], ["小明", "小红"], speak)
        selection.handle_event(short("listen"))
        self.assertEqual(selection.selected_child_id, "c1")
        self.assertEqual(selection.state, "selected")

        with self.assertRaises(RuntimeError):
            selection.restart()

        self.assertEqual(selection.selected_child_id, "c1")
        self.assertEqual(selection.state, "selected")
        self.assertEqual(selection.current_child_id, "c1")

        selection.restart()
        self.assertIsNone(selection.selected_child_id)
        self.assertEqual(selection.state, "selecting")
        self.assertEqual(selection.current_child_id, "c1")

    def test_empty_prompt_failure_on_listen_propagates(self):
        speak = RecordingSpeak(fail_on_calls=[2])
        selection = ChildSelection([], [], speak)

        with self.assertRaises(RuntimeError):
            selection.handle_event(short("listen"))

        self.assertIsNone(selection.selected_child_id)
        self.assertEqual(selection.state, "empty")


if __name__ == "__main__":
    unittest.main()
