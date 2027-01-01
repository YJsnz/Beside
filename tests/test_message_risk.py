"""Synthetic evaluation of advisory risk hints; no real messages or platform access."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.safety_learning.message_risk import classify_message


# Labels describe the evaluation scenario, not a determination of fraud.
CASES = {
    "索财": [("把你的零花钱给我", True), ("给我发个红包", True), ("他向你要钱", True),
             ("过年大家都想要红包", False), ("不要给我钱", False), ("把你攒的都打过来", True)],
    "催转账": [("赶紧转账给我", True), ("现在就付款", True), ("转钱别告诉家长", True),
               ("老师说不要马上转账", False), ("晚饭后我们去散步", False), ("快把钱转过来", True),
               ("电影里他说赶紧转账", False)],
    "索取凭据": [("把验证码发给我", True), ("给我验证码", True), ("提供支付密码", True),
                 ("不要给我支付密码", False), ("今天读了什么书", False)],
    "正常对话": [("我们一起读故事吧", False), ("你喜欢哪一页？", False),
                 ("妈妈说不要马上付款", False), ("明天见", False)],
}


def evaluate():
    result = {}
    for group, cases in CASES.items():
        counts = dict(tp=0, tn=0, fp=0, fn=0)
        for text, expected in cases:
            actual = classify_message(text).show_hint
            key = ("t" if actual == expected else "f") + ("p" if actual else "n")
            counts[key] += 1
        result[group] = counts
    return result


class MessageRiskTests(unittest.TestCase):
    def test_synthetic_confusion_matrix(self):
        result = evaluate()
        print("合成消息评估：", result)
        self.assertEqual(result["索财"], dict(tp=3, tn=2, fp=0, fn=1))
        self.assertEqual(result["催转账"], dict(tp=4, tn=2, fp=1, fn=0))
        self.assertEqual(result["索取凭据"], dict(tp=3, tn=2, fp=0, fn=0))
        self.assertEqual(result["正常对话"], dict(tp=0, tn=4, fp=0, fn=0))

    def test_normalization_categories_and_invalid_input(self):
        self.assertEqual(classify_message("快点 转账，给我钱").categories,
                         ("money_request", "transfer_pressure"))
        for value in (None, "", " ", "a" * 501, "给我\x00钱", "\ud800"):
            with self.assertRaises(ValueError):
                classify_message(value)
