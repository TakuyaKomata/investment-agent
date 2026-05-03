"""
合議実行 CLI

例:
    # 単一銘柄
    python -m scripts.run_meeting --ticker 9432.T --horizon 90

    # モデル指定
    python -m scripts.run_meeting --ticker 9432.T --model claude-opus-4.7

    # 複数銘柄 → 比較 → ポートフォリオ
    python -m scripts.run_meeting --tickers 9432.T,7203.T,8306.T

    # watchlist の上位 N から自動選択
    python -m scripts.run_meeting --from-watchlist 3
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Windows コンソールでの日本語文字化け防止 (cp932 -> utf-8)
try:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from committee.meeting import (  # noqa: E402
    run_meeting, write_meeting_minutes,
    run_comparator, run_portfolio_manager, write_portfolio_minutes,
)


def main() -> int:
    p = argparse.ArgumentParser(description="AI 合議制 投資判断")
    p.add_argument("--ticker", type=str, default=None)
    p.add_argument("--tickers", type=str, default=None, help="カンマ区切り")
    p.add_argument("--from-watchlist", type=int, default=None,
                   help="config/watchlist.json の上位 N 銘柄を使う")
    p.add_argument("--horizon", type=int, default=90)
    p.add_argument("--model", type=str, default=None,
                   help="config/llm.json の models キー")
    p.add_argument("--dialog", action="store_true",
                   help="Bull↔Bear 対話ラウンドを含める")
    p.add_argument("--positions", type=str, default=None,
                   help="現状ポジション説明（任意）")
    args = p.parse_args()

    tickers: list[str] = []
    if args.ticker:
        tickers = [args.ticker]
    elif args.tickers:
        tickers = [t.strip() for t in args.tickers.split(",") if t.strip()]
    elif args.from_watchlist:
        wl_path = ROOT / "config" / "watchlist.json"
        if not wl_path.exists():
            print("[ERROR] config/watchlist.json が無い。先に build_watchlist を実行してください。")
            return 1
        wl = json.loads(wl_path.read_text(encoding="utf-8"))
        tickers = [w["ticker"] for w in wl.get("watchlist", [])[: args.from_watchlist]]

    if not tickers:
        print("[ERROR] --ticker / --tickers / --from-watchlist のいずれかを指定してください")
        return 2

    print(f"対象銘柄: {tickers}")
    print(f"horizon : {args.horizon}日")
    print(f"model   : {args.model or '(default)'}")

    meetings = []
    for t in tickers:
        m = run_meeting(
            ticker=t, horizon_days=args.horizon,
            model=args.model, include_dialog_round=args.dialog,
            progress=print,
        )
        out = write_meeting_minutes(m)
        print(f"  → 議事録: {out}")
        meetings.append(m)

    if len(meetings) >= 2:
        comp = run_comparator(meetings, model=args.model, progress=print)
        pm = run_portfolio_manager(
            meetings, comp, model=args.model,
            current_positions=args.positions, progress=print,
        )
        out = write_portfolio_minutes(meetings, comp, pm)
        print(f"\n→ ポートフォリオ議事録: {out}")

    print("\n=== サマリ ===")
    for m in meetings:
        print(f"  {m.ticker}: {m.final_decision}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
