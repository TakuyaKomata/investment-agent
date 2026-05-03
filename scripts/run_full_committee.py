"""
Full committee CLI: 複数銘柄を完全自動で合議 → Comparator → Portfolio Manager。

5アナリスト + Chief Officer + Risk Guardian まで全 LLM で自動実行。
複数銘柄を順次合議し、結果を Comparator がランク付け、Portfolio Manager が配分案。

例:
    # watchlist 上位 5 を full 合議
    python -m scripts.run_full_committee --from-watchlist 5

    # 指定銘柄リストで
    python -m scripts.run_full_committee --tickers 9432.T,8306.T,7203.T

    # モデル指定 (デフォルトは config/llm.json)
    python -m scripts.run_full_committee --from-watchlist 3 --model gpt-4o-mini

出力:
    reports/<日時>_<ticker>.md         ← 各銘柄の議事録 (Chief/Risk 含む完全版)
    reports/<日時>_<N>stocks_final.md  ← Comparator + PM の最終配分案
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from committee.meeting import (  # noqa: E402
    run_meeting,
    write_meeting_minutes,
    run_comparator,
    run_portfolio_manager,
    REPORT_DIR,
)


def main() -> int:
    p = argparse.ArgumentParser(
        description="完全自動合議 (5アナリスト + Chief + Risk) → Comparator → PM"
    )
    p.add_argument("--ticker", type=str, default=None)
    p.add_argument("--tickers", type=str, default=None, help="カンマ区切り")
    p.add_argument("--from-watchlist", type=int, default=None)
    p.add_argument("--horizon", type=int, default=90)
    p.add_argument("--model", type=str, default=None, help="全エージェント共通のモデル上書き")
    p.add_argument("--sleep", type=float, default=0.0, help="銘柄間 sleep (秒)")
    p.add_argument("--dialog", action="store_true", help="Bull↔Bear 対話ラウンドを有効化")
    p.add_argument("--no-news", action="store_true")
    p.add_argument("--no-yfinance-news", action="store_true", help="yfinance ニュースのみスキップ (TDNet は使う)")
    p.add_argument("--no-tdnet", action="store_true", help="TDNet 公式開示をスキップ")
    p.add_argument("--no-jp-news", action="store_true", help="日本語ニュース (Google News RSS) をスキップ")
    p.add_argument("--news-no-cache", action="store_true")
    p.add_argument("--no-regime", action="store_true")
    p.add_argument("--regime-no-cache", action="store_true")
    p.add_argument("--no-edinet", action="store_true")
    p.add_argument("--no-comparator", action="store_true",
                   help="単一銘柄でも Comparator/PM をスキップ")
    p.add_argument("--current-positions", type=str, default=None,
                   help="PM に渡す現状ポジション説明 (例: '9432.T 200株')")
    args = p.parse_args()

    # 銘柄リスト解決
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

    print(f"対象銘柄 ({len(tickers)}件): {tickers}")
    print(f"horizon : {args.horizon}日")
    print(f"model   : {args.model or '(default)'}")
    print(f"dialog  : {args.dialog}")
    print(f"sleep   : {args.sleep}s\n")

    started = time.time()
    meetings = []
    minute_paths = []
    for i, t in enumerate(tickers, 1):
        print(f"\n========== [{i}/{len(tickers)}] {t} ==========")
        m = run_meeting(
            ticker=t,
            horizon_days=args.horizon,
            model=args.model,
            include_dialog_round=args.dialog,
            progress=print,
            use_news_cache=not args.news_no_cache,
            skip_news=args.no_news,
            skip_yfinance_news=args.no_yfinance_news,
            skip_tdnet=args.no_tdnet,
            skip_jp_news=args.no_jp_news,
            use_regime_cache=not args.regime_no_cache,
            skip_regime=args.no_regime,
            skip_edinet=args.no_edinet,
        )
        path = write_meeting_minutes(m)
        print(f"  → 議事録: {path}")
        print(f"  → 最終判断: {m.final_decision}")
        meetings.append(m)
        minute_paths.append(path)
        if args.sleep and i < len(tickers):
            print(f"  sleep {args.sleep}s ...")
            time.sleep(args.sleep)

    # 単一銘柄 or --no-comparator なら Comparator スキップ
    if len(meetings) < 2 or args.no_comparator:
        elapsed = time.time() - started
        print(f"\n=== 完了 {len(meetings)}件 (elapsed={elapsed:.1f}s) ===")
        for p in minute_paths:
            print(f"  - {p}")
        return 0

    # Comparator
    print(f"\n========== Comparator ==========")
    cmp_report = run_comparator(meetings, model=args.model, progress=print)

    # Portfolio Manager
    print(f"\n========== Portfolio Manager ==========")
    pm_report = run_portfolio_manager(
        meetings, cmp_report,
        model=args.model,
        current_positions=args.current_positions,
        progress=print,
    )

    # 統合 final レポート出力
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M")
    final_path = REPORT_DIR / f"{ts}_{len(meetings)}stocks_final.md"
    lines = [
        f"# ポートフォリオ合議結果 ({len(meetings)}銘柄)",
        "",
        f"- 日時: {datetime.now().isoformat(timespec='seconds')}",
        f"- 想定保有期間: {args.horizon}日",
        f"- モデル: {args.model or '(default)'}",
        "",
        "## 各銘柄の最終判断",
        "",
        "| Ticker | 判断 | VETO/条件理由 |",
        "|---|---|---|",
    ]
    for m in meetings:
        reasons = "; ".join(m.veto_reasons) if m.veto_reasons else "-"
        lines.append(f"| {m.ticker} | {m.final_decision} | {reasons} |")
    lines.extend([
        "",
        "## 各銘柄の議事録",
        "",
    ])
    for p in minute_paths:
        # 相対パス表示
        try:
            rel = p.relative_to(ROOT)
        except ValueError:
            rel = p
        lines.append(f"- [{p.name}]({rel.as_posix()})")
    lines.extend([
        "",
        "---",
        "",
        f"## Comparator _(model={cmp_report.model_used or '-'}, tok={cmp_report.completion_tokens or '-'})_",
        "",
        cmp_report.content if not cmp_report.error else f"⚠️ エラー: {cmp_report.error}",
        "",
        "---",
        "",
        f"## Portfolio Manager _(model={pm_report.model_used or '-'}, tok={pm_report.completion_tokens or '-'})_",
        "",
        pm_report.content if not pm_report.error else f"⚠️ エラー: {pm_report.error}",
        "",
    ])
    final_path.write_text("\n".join(lines), encoding="utf-8")

    elapsed = time.time() - started
    print(f"\n=== 完了 {len(meetings)}銘柄 + Comparator + PM (elapsed={elapsed:.1f}s) ===")
    print(f"  最終レポート: {final_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
