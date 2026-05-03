"""夜間バッチ: 全量 watchlist 構築 → 上位10銘柄 full_committee"""
import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

LOG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "reports", "nightbatch.log")

def log(msg):
    ts = time.strftime("%H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")

# 初期化
with open(LOG, "w", encoding="utf-8") as f:
    f.write("=== Night Batch Start ===\n")

# ---- Phase 1: 全量 watchlist 構築 ----
log("Phase 1: 全量 watchlist 構築 (中小型株 200-3000億円)")

from committee.screening import run_pipeline, save_watchlist

result = run_pipeline(
    top_n=30,
    include_jp=True, include_us=False,
    include_smallmid=True,
    progress=log,
    skip_tech=False,  # 今回はテクニカル確認あり (Hidden Gem スコア改善)
    market_cap_min=200e8,
    market_cap_max=3000e8,
)

if "error" in result:
    log(f"[ERROR] watchlist 構築失敗: {result['error']}")
    sys.exit(1)

saved = save_watchlist(result)
log(f"watchlist 保存: {saved}")
log(f"elapsed: {result['elapsed_sec']}s, universe: {result['universe_size']}, watchlist: {len(result['watchlist'])}")

# Top 10 表示
log("\n=== Watchlist Top 10 ===")
for i, w in enumerate(result["watchlist"][:10], 1):
    raw = w["raw"]
    gem = w.get("hidden_gem", {}).get("score", "?")
    anl = raw.get("num_analysts", "?")
    mr = raw.get("margin_ratio")
    fpe = raw.get("forward_pe")
    mr_s = f"{mr:.1f}" if mr else "N/A"
    fpe_s = f"{fpe:.1f}" if fpe else "N/A"
    log(f"  {i}. {w['ticker']} {w['name'][:20]} Gem={gem} Comp={w['composite']:.2f} Anl={anl} MR={mr_s} fPE={fpe_s}")

# ---- Phase 2: 上位10銘柄で full_committee ----
log("\n" + "=" * 60)
log("Phase 2: 上位10銘柄 full_committee")
log("=" * 60)

import json
from pathlib import Path
from datetime import datetime
from committee.meeting import run_meeting, write_meeting_minutes, run_comparator, run_portfolio_manager, REPORT_DIR

wl = json.loads(Path(saved).read_text(encoding="utf-8"))
tickers = [w["ticker"] for w in wl.get("watchlist", [])[:20]]
log(f"対象: {tickers}")

meetings = []
minute_paths = []
ts_prefix = datetime.now().strftime("%Y%m%d-%H%M")

for i, ticker in enumerate(tickers, 1):
    log(f"\n{'='*40} [{i}/{len(tickers)}] {ticker} {'='*40}")
    try:
        mr = run_meeting(ticker, horizon_days=90, progress=log)
        meetings.append(mr)
        path = write_meeting_minutes(mr)
        minute_paths.append(path)
        log(f"  → 最終判断: {mr.final_decision}")
        log(f"  → 議事録: {path}")
    except Exception as e:
        log(f"  → [ERROR] {ticker}: {e}")
    time.sleep(5)  # レート制限ケア（grok-3/llama-4-maverick 間のクールダウン）

# Comparator + PM
if len(meetings) >= 2:
    log(f"\n{'='*40} Comparator {'='*40}")
    try:
        cmp_report = run_comparator(meetings, progress=log)
        log(f"  → Comparator: {cmp_report.completion_tokens}tok")
    except Exception as e:
        log(f"  → [ERROR] Comparator: {e}")
        cmp_report = None

    log(f"\n{'='*40} Portfolio Manager {'='*40}")
    try:
        pm_report = run_portfolio_manager(meetings, comparator_report=cmp_report, progress=log)
        log(f"  → PM: {pm_report.completion_tokens}tok")
    except Exception as e:
        log(f"  → [ERROR] PM: {e}")
        pm_report = None

    # 最終レポート
    final_path = REPORT_DIR / f"{ts_prefix}_{len(meetings)}stocks_final.md"
    lines = [
        f"# 夜間バッチ ポートフォリオ合議結果 ({len(meetings)}銘柄)",
        f"- 日時: {datetime.now().isoformat()}",
        f"- ユニバース: {result['universe_size']}銘柄 → watchlist {len(result['watchlist'])}",
        "",
        "## 各銘柄の最終判断",
        "| Ticker | 判断 | Chief | Risk |",
        "|---|---|---|---|",
    ]
    for m in meetings:
        lines.append(f"| {m.ticker} | {m.final_decision} | {m.chief_decision or '-'} | {m.risk_decision or '-'} |")
    lines.append("")
    for p in minute_paths:
        lines.append(f"- [{p.name}](reports/{p.name})")
    if cmp_report and not cmp_report.error:
        lines.extend(["", "---", f"## Comparator\n\n{cmp_report.content}"])
    if pm_report and not pm_report.error:
        lines.extend(["", "---", f"## Portfolio Manager\n\n{pm_report.content}"])

    final_path.write_text("\n".join(lines), encoding="utf-8")
    log(f"\n最終レポート: {final_path}")

# サマリ
log("\n" + "=" * 60)
log("=== Night Batch Complete ===")
decisions = {}
for m in meetings:
    d = m.final_decision or "UNKNOWN"
    decisions[d] = decisions.get(d, 0) + 1
log(f"判定分布: {decisions}")
approve = [m for m in meetings if m.final_decision in ("APPROVE", "BUY", "CONDITIONAL")]
log(f"買い候補: {len(approve)}銘柄")
for m in approve:
    log(f"  → {m.ticker} ({m.final_decision})")
log("=== DONE ===")
