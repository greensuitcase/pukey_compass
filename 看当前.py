"""双击/命令行都能用：截一张游戏图，告诉她你现在该选哪瓶。

用法：
    .venv\\Scripts\\python.exe 看当前.py

游戏要先开着（窗口标题含「酒鬼女神」）。只读，不点鼠标键盘。
"""

import json
import sys
import time

sys.path.insert(0, ".")

from _board import read_board_sync  # noqa: E402


def _line(board: dict) -> str:
    strengths = board.get("strengths") or []
    parts = [board.get("summary") or "（没读出总结）"]
    if strengths:
        parts.append("酒劲 " + "/".join(str(x) for x in strengths))
    if board.get("reward") is not None:
        parts.append(f"加成 +{board['reward']}")
    return " | ".join(parts)


def watch(interval: float = 2.5) -> int:
    print("盯盘中…… 换瓶/进下一轮会自动打一行（Ctrl+C 退出）")
    last = ""
    while True:
        try:
            board = read_board_sync()
        except Exception as exc:
            print(f"[×] {exc}")
            time.sleep(interval)
            continue
        line = _line(board)
        if line != last:
            print(f"[{time.strftime('%H:%M:%S')}] {line}")
            for tip in board.get("advice") or []:
                print(f"           · {tip}")
            last = line
        time.sleep(interval)


def main() -> int:
    if "--watch" in sys.argv[1:]:
        try:
            return watch()
        except KeyboardInterrupt:
            print("\n停了。")
            return 0
    try:
        board = read_board_sync()
    except Exception as exc:
        print(f"[×] 没读到：{exc}")
        print("    确认游戏开着、没有最小化，再试一次。")
        return 1

    strengths = board.get("strengths") or []
    print("═" * 46)
    print(f" {board.get('summary') or '（没读出总结）'}")
    print("─" * 46)
    if strengths:
        print(f" 三瓶酒劲：{' / '.join(str(x) for x in strengths)}")
    if board.get("reward") is not None:
        print(f" 这一手加成：+{board['reward']}")
    card = board.get("card") or {}
    if card.get("name"):
        req = card.get("require")
        line = f" 酒诡查验：{card['name']} Lv.{card.get('level') or '?'} — {card.get('desc') or ''}"
        if req:
            line += f"（醉酒度要求 {req}）"
        print(line)
    if board.get("dialogue"):
        print(f" 她刚才说：{board['dialogue']}")
    print("─" * 46)
    advice = board.get("advice") or []
    if advice:
        for line in advice:
            print(f"  · {line}")
    else:
        print("  · （这一手暂时没有特别建议）")
    print("═" * 46)
    print(json.dumps(board, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
