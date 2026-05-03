"""
watchlist 構築スクリプト（B案本格版・月1回オフライン実行想定）

使い方:
    python -m scripts.build_watchlist                  # 全部入り（時間かかる）
    python -m scripts.build_watchlist --jp-only        # 東証のみ
    python -m scripts.build_watchlist --skip-tech      # 高速モード
    python -m scripts.build_watchlist --top 50         # 上位50
    python -m scripts.build_watchlist --limit 30       # ユニバース30銘柄に制限（テスト用）

    # ニッチ特化 (夜間バッチ推奨)
    python -m scripts.build_watchlist --jp-only --include-smallmid --market-cap 200-3000
    # ニッチ特化 (即席、700銘柄制限)
    python -m scripts.build_watchlist --jp-only --include-smallmid --market-cap 200-3000 --limit 700

出力: config/watchlist.json
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# このスクリプトを `python scripts/build_watchlist.py` でも動くようにする
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from committee.screening import run_pipeline, save_watchlist  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser(description="本格スクリーニングで watchlist.json を生成")
    p.add_argument("--top", type=int, default=30, help="watchlist 銘柄数（デフォルト30）")
    p.add_argument("--jp-only", action="store_true", help="東証銘柄のみ")
    p.add_argument("--us-only", action="store_true", help="S&P500のみ")
    p.add_argument("--skip-tech", action="store_true", help="Stage4テクニカル確認をスキップ")
    p.add_argument("--sleep", type=float, default=0.0, help="銘柄ごとの sleep 秒（レート制限対策）")
    p.add_argument("--limit", type=int, default=None, help="ユニバース取得上限（テスト用）")
    p.add_argument("--include-smallmid", action="store_true",
                   help="JPX公式 中小型株 (TOPIX Mid400/Small + スタンダード) をユニバースに追加")
    p.add_argument("--market-cap", type=str, default=None,
                   help="時価総額レンジ (億円)。例: 200-3000 → 200億〜3000億に限定")
    p.add_argument("--out", type=str, default=None, help="出力ファイルパス")
    args = p.parse_args()

    include_jp = not args.us_only
    include_us = not args.jp_only

    # 時価総額レンジのパース
    market_cap_min = None
    market_cap_max = None
    if args.market_cap:
        parts = args.market_cap.split("-")
        if len(parts) == 2:
            market_cap_min = float(parts[0]) * 1e8  # 億円 → 円
            market_cap_max = float(parts[1]) * 1e8
        elif len(parts) == 1:
            market_cap_min = float(parts[0]) * 1e8

    print("=" * 70)
    print(" investment-agent: watchlist 構築")
    print("=" * 70)
    print(f"  top_n        = {args.top}")
    print(f"  include_jp   = {include_jp}")
    print(f"  include_us   = {include_us}")
    print(f"  smallmid     = {args.include_smallmid}")
    print(f"  market_cap   = {args.market_cap or '(default)'}")
    print(f"  skip_tech    = {args.skip_tech}")
    print(f"  limit        = {args.limit}")
    print(f"  sleep        = {args.sleep}s")
    print()

    result = run_pipeline(
        top_n=args.top,
        include_jp=include_jp, include_us=include_us,
        include_smallmid=args.include_smallmid,
        progress=print,
        skip_tech=args.skip_tech,
        sleep_between=args.sleep,
        universe_limit=args.limit,
        market_cap_min=market_cap_min,
        market_cap_max=market_cap_max,
    )

    if "error" in result:
        print(f"\n[ERROR] {result['error']}")
        return 1

    out_path = Path(args.out) if args.out else None
    saved = save_watchlist(result, out_path)
    print(f"\n[OK] 保存しました: {saved}")
    print(f"     elapsed: {result['elapsed_sec']}s")
    print(f"\n=== Top {min(10, len(result['watchlist']))} (Hidden Gem 順) ===")
    print(f"{'Rank':<5}{'Ticker':<10}{'Name':<28}{'Gem':>4}  {'Comp':>5}  Mom%   PER   ROE%  Anl")
    print("-" * 92)
    for i, w in enumerate(result["watchlist"][:10], 1):
        raw = w["raw"]
        def fmt(v, w=6, p=2):
            return f"{v:>{w}.{p}f}" if isinstance(v, (int, float)) else f"{'N/A':>{w}}"
        gem = w.get("hidden_gem", {}).get("score", "?")
        anl = raw.get("num_analysts")
        anl_s = f"{anl:>4}" if anl is not None else " N/A"
        print(
            f"{i:<5}{w['ticker']:<10}{w['name'][:26]:<28}"
            f"{gem!s:>4}  "
            f"{w['composite']:>5.2f}  "
            f"{fmt(raw.get('momentum_3m'))} "
            f"{fmt(raw.get('per'))} "
            f"{fmt(raw.get('roe'))}"
            f"{anl_s}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
