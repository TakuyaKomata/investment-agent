"""
Brief 生成 CLI (案F: ハイブリッド方式)

5アナリスト (Bull/Bear/Tech/Fund/Macro) を並列で動かし、
Chief Officer / Risk Guardian は Copilot Chat の Opus に任せる運用。

例:
    # 単一銘柄
    python -m scripts.run_briefs --ticker 9432.T

    # 複数銘柄を順次（各銘柄の中では並列）
    python -m scripts.run_briefs --tickers 9432.T,8306.T,7203.T

    # watchlist 上位 N
    python -m scripts.run_briefs --from-watchlist 10

    # モデル指定
    python -m scripts.run_briefs --ticker 9432.T --model gpt-4o-mini

    # 銘柄間 sleep (レート制限対策)
    python -m scripts.run_briefs --from-watchlist 30 --sleep 5

実行後の運用:
    1. reports/<日時>_<ticker>_brief.md を確認
    2. Copilot Chat で「この brief を読んで Chief/Risk として最終判断して」と指示
    3. Opus 4.7 が議事録の続きを書き、reports/ に最終版を保存
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

# UTF-8 自動化
try:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from committee.meeting import run_briefs_only, write_brief_minutes  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser(description="Brief 生成 (5アナリスト並列、Chief/Risk は人間)")
    p.add_argument("--ticker", type=str, default=None)
    p.add_argument("--tickers", type=str, default=None, help="カンマ区切り")
    p.add_argument("--from-watchlist", type=int, default=None)
    p.add_argument("--horizon", type=int, default=90)
    p.add_argument("--model", type=str, default=None)
    p.add_argument("--sleep", type=float, default=0.0, help="銘柄間の sleep (秒)")
    p.add_argument("--no-news", action="store_true", help="News Collector をスキップ")
    p.add_argument("--news-no-cache", action="store_true", help="ニュースキャッシュを使わず再取得")
    p.add_argument("--no-regime", action="store_true", help="市場レジーム判定をスキップ")
    p.add_argument("--regime-no-cache", action="store_true", help="レジームキャッシュを使わず再取得")
    p.add_argument("--no-edinet", action="store_true", help="EDINET 有報/半期報取得をスキップ")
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
    print(f"sleep   : {args.sleep}s")

    started = time.time()
    outputs = []
    for i, t in enumerate(tickers, 1):
        print(f"\n[{i}/{len(tickers)}] {t}")
        m = run_briefs_only(
            ticker=t, horizon_days=args.horizon,
            model=args.model, progress=print,
            use_news_cache=not args.news_no_cache,
            skip_news=args.no_news,
            use_regime_cache=not args.regime_no_cache,
            skip_regime=args.no_regime,
            skip_edinet=args.no_edinet,
        )
        out = write_brief_minutes(m)
        print(f"  → {out}")
        outputs.append(out)
        if args.sleep and i < len(tickers):
            print(f"  sleep {args.sleep}s ...")
            time.sleep(args.sleep)

    elapsed = time.time() - started
    print(f"\n=== 完了 {len(outputs)}件 (elapsed={elapsed:.1f}s) ===")
    for o in outputs:
        print(f"  - {o}")
    print("\n次のステップ:")
    print("  Copilot Chat で『この brief を読んで Chief/Risk 判断して』と上記ファイルを指定してください")
    return 0


if __name__ == "__main__":
    sys.exit(main())
