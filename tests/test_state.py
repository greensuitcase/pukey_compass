"""_state.py 的纯函数单测（不依赖 OCR / 游戏窗口）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import _state  # noqa: E402


class ParseStateTest(unittest.TestCase):
    def test_pause_menu_regions(self):
        texts = {
            "coin": "649",
            "level": "等 级 12 / 20",
            "drunk": "6 / 80",
            "candles": "剩 余 生 命 （ 蜡 烛 数 ）\n3",
            "hand": "初 始 手 牌 数\n手 牌 上 限\n1\n7 （ + 2 ）",
            "round": "等 级 2 轮 4",
        }
        state = _state.parse_state(texts)
        self.assertEqual(state["coin"], 649)
        self.assertEqual(state["level"], 12)
        self.assertEqual(state["level_max"], 20)
        self.assertEqual(state["drunk"], 6)
        self.assertEqual(state["drunk_max"], 80)
        self.assertEqual(state["candles"], 3)
        self.assertEqual(state["hand"], 1)
        self.assertEqual(state["hand_max"], 7)
        self.assertEqual(state["round"], 4)

    def test_fullwidth_and_spaces(self):
        state = _state.parse_state(
            {
                "level": "等级 ３ ／ ２０",
                "drunk": "１２/８０",
                "candles": "剩余生命（蜡烛数） ２",
                "hand": "初始手牌数\n手牌上限\n２\n５（＋３）",
                "round": "等级 2 轮 ３",
            }
        )
        # 全角数字不是半角，不要求一定能读；这里只要求不崩溃且类型正确
        for key in _state.STATE_KEYS:
            self.assertIn(key, state)
            self.assertTrue(state[key] is None or isinstance(state[key], int))

    def test_parenthesis_noise(self):
        self.assertEqual(_state.parse_state({"candles": "31 (+5)"})["candles"], 31)
        hand = _state.parse_state({"hand": "手牌上限\n7 ( + 2 )"})
        self.assertEqual(hand["hand_max"], 7)
        self.assertIsNone(hand["hand"])

    def test_slash_pairs(self):
        state = _state.parse_state({"level": "等级12/20", "drunk": "6/80"})
        self.assertEqual((state["level"], state["level_max"]), (12, 20))
        self.assertEqual((state["drunk"], state["drunk_max"]), (6, 80))

    def test_whole_page_text_list(self):
        texts = [
            "菜单",
            "849",
            "酒诡",
            "设置",
            "标题画面",
            "退出游戏",
            "等级 12 / 20",
            "6 / 80",
            "醉 酒 度 上 限",
            "31 （ + 5 ）",
            "剩 余 生 命 （ 蜡 烛 数 ）",
            "3",
            "等 级 2 轮 4",
        ]
        state = _state.parse_state(texts)
        self.assertEqual(state["coin"], 849)
        self.assertEqual((state["level"], state["level_max"]), (12, 20))
        self.assertEqual((state["drunk"], state["drunk_max"]), (6, 80))
        self.assertEqual(state["candles"], 3)
        self.assertEqual(state["round"], 4)

    def test_garbage_returns_none(self):
        for texts in ([], "", "跳 过", ["MUSiQ & Arrangement"], {"coin": "", "level": "菜单"}):
            state = _state.parse_state(texts)
            self.assertEqual(set(state.keys()), set(_state.STATE_KEYS))
            for value in state.values():
                self.assertIsNone(value)

    def test_empty_state_keys(self):
        state = _state.empty_state()
        self.assertEqual(set(state.keys()), set(_state.STATE_KEYS))
        self.assertTrue(all(value is None for value in state.values()))

    def test_hand_single_number(self):
        state = _state.parse_state({"hand": "手牌上限\n7"})
        self.assertEqual(state["hand_max"], 7)
        self.assertIsNone(state["hand"])


class DetectPhaseTest(unittest.TestCase):
    def test_pause_menu(self):
        self.assertEqual(_state.detect_phase(["菜单", "酒诡", "设置", "标题画面", "返回"]), "pause")

    def test_exit_confirm(self):
        self.assertEqual(
            _state.detect_phase(["等级 2 轮 4", "是否退出游戏？", "当前轮进度将无法保存。"]),
            "pause",
        )

    def test_main_menu(self):
        self.assertEqual(
            _state.detect_phase(["新游戏", "继续游戏", "制作人员", "删除存档"]), "menu"
        )

    def test_playing(self):
        self.assertEqual(_state.detect_phase(["60 FPS", "（ 1 ）"]), "playing")
        self.assertEqual(_state.detect_phase(["硬币", "等级 12 / 20"]), "playing")

    def test_credits_unknown(self):
        self.assertEqual(
            _state.detect_phase(["跳 过", "MUSiQ & Arrangement", "Lyrics"]), "unknown"
        )

    def test_empty(self):
        self.assertEqual(_state.detect_phase([]), "unknown")
        self.assertEqual(_state.detect_phase([""]), "unknown")


class SummarizeTest(unittest.TestCase):
    def test_full_state(self):
        text = _state.summarize(
            {
                "coin": 649,
                "level": 12,
                "level_max": 20,
                "drunk": 6,
                "drunk_max": 80,
                "candles": 3,
                "hand": 1,
                "hand_max": 7,
                "round": 4,
            }
        )
        self.assertIn("第4轮", text)
        self.assertIn("等级12/20", text)
        self.assertIn("醉意6/80", text)
        self.assertIn("蜡烛3", text)
        self.assertIn("手牌1/7", text)
        self.assertIn("硬币649", text)

    def test_empty(self):
        self.assertTrue(_state.summarize(_state.empty_state()))


if __name__ == "__main__":
    unittest.main()
