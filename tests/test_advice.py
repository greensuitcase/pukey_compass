"""_advice.py 的纯规则单测（不依赖 OCR / 游戏窗口）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import _advice  # noqa: E402


def _state(**overrides):
    values = {
        "coin": None,
        "level": None,
        "level_max": None,
        "drunk": None,
        "drunk_max": None,
        "candles": None,
        "hand": None,
        "hand_max": None,
        "round": None,
    }
    values.update(overrides)
    return values


class MakeAdviceTest(unittest.TestCase):
    def test_survival_first(self):
        advice = _advice.make_advice(
            _state(coin=900, drunk=75, drunk_max=100, candles=1, round=6)
        )
        self.assertTrue(advice)
        self.assertIn("保命", advice[0])
        self.assertLessEqual(len(advice), 3)

    def test_last_candle(self):
        advice = _advice.make_advice(_state(candles=1))
        self.assertTrue(advice)
        self.assertIn("蜡烛", advice[0])

    def test_low_drunk_gamble(self):
        advice = _advice.make_advice(_state(drunk=10, drunk_max=80, candles=3))
        self.assertTrue(any("酒诡" in line for line in advice))

    def test_coin_rule(self):
        advice = _advice.make_advice(_state(coin=600))
        self.assertTrue(any("硬币" in line for line in advice))
        self.assertTrue(any("买牌" in line or "升级" in line for line in advice))

    def test_coin_below_threshold(self):
        advice = _advice.make_advice(_state(coin=599))
        self.assertFalse(any("买牌" in line for line in advice))

    def test_hand_near_max(self):
        advice = _advice.make_advice(_state(hand=6, hand_max=7))
        self.assertTrue(any("手牌" in line for line in advice))

    def test_late_round(self):
        advice = _advice.make_advice(_state(round=5))
        self.assertTrue(any("轮次" in line for line in advice))

    def test_fallback(self):
        advice = _advice.make_advice(_state())
        self.assertEqual(len(advice), 1)
        self.assertTrue(advice[0])

    def test_never_more_than_three(self):
        overrides = dict(
            coin=900, level=12, level_max=20, drunk=10, drunk_max=80,
            candles=1, hand=6, hand_max=7, round=6,
        )
        advice = _advice.make_advice(_state(**overrides))
        self.assertLessEqual(len(advice), _advice.MAX_ADVICE)
        for line in advice:
            self.assertIsInstance(line, str)
            self.assertTrue(line.strip())

    def test_total_drunk_ratio_guard(self):
        # 分母缺失/为 0 时不能除零
        advice = _advice.make_advice(_state(drunk=5, drunk_max=0, candles=2))
        self.assertTrue(advice)


if __name__ == "__main__":
    unittest.main()
