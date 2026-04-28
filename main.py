"""
investment-agent CLI エントリポイント（スケルトン）

使い方（Phase 2 以降で本実装）:
    python main.py --ticker 7203.T --horizon 30

現時点では:
- プロンプトがロードできるか確認
- データ取得が動くか確認
"""
from __future__ import annotations

import argparse
import sys

from committee.meeting import list_available_agents, load_prompt
from data.fetcher import fetch_ohlcv


def main() -> int:
    parser = argparse.ArgumentParser(description="investment-agent: 1万円を死ぬ気で守って増やす合議制AI")
    parser.add_argument("--ticker", type=str, default=None, help="例: 7203.T, AAPL, 1326.T")
    parser.add_argument("--horizon", type=int, default=30, help="保有期間（日）")
    parser.add_argument("--check", action="store_true", help="セットアップ確認のみ")
    args = parser.parse_args()

    if args.check or not args.ticker:
        print("=== セットアップ確認 ===")
        print("\n[1] エージェント一覧")
        for name in list_available_agents():
            prompt = load_prompt(name)
            print(f"  ✓ {name}: {len(prompt):,} chars")

        if args.ticker:
            print(f"\n[2] データ取得テスト: {args.ticker}")
            r = fetch_ohlcv(args.ticker, period="1mo")
            if r.success:
                print(f"  ✓ {len(r.data)} rows 取得")  # type: ignore
            else:
                print(f"  ✗ 失敗: {r.error}")

        print("\n→ Phase 2 以降で合議実行ロジックを実装します。")
        return 0

    print(f"[INFO] 合議実行はまだ未実装です。Phase 3 で実装予定。")
    print(f"  ticker  = {args.ticker}")
    print(f"  horizon = {args.horizon} days")
    return 0


if __name__ == "__main__":
    sys.exit(main())
