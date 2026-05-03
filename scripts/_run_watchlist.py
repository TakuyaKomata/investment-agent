"""ファイルログ付き watchlist 構築ラッパー"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

LOG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "reports", "watchlist_build.log")

from committee.screening import run_pipeline, save_watchlist

def log(msg):
    print(msg, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(msg + "\n")

# 初期化
with open(LOG, "w", encoding="utf-8") as f:
    f.write("=== watchlist build start ===\n")

result = run_pipeline(
    top_n=30,
    include_jp=True, include_us=False,
    include_smallmid=True,
    progress=log,
    skip_tech=True,
    universe_limit=200,
    market_cap_min=200e8,
    market_cap_max=3000e8,
)

if "error" in result:
    log(f"ERROR: {result['error']}")
    sys.exit(1)

saved = save_watchlist(result)
log(f"OK: saved to {saved}")
log(f"elapsed: {result['elapsed_sec']}s")
log(f"watchlist: {len(result['watchlist'])} stocks")

# Top 10
for i, w in enumerate(result["watchlist"][:10], 1):
    raw = w["raw"]
    gem = w.get("hidden_gem", {}).get("score", "?")
    anl = raw.get("num_analysts", "?")
    mr = raw.get("margin_ratio")
    mr_s = f"{mr:.1f}" if mr else "N/A"
    log(f"  {i}. {w['ticker']} {w['name'][:20]} Gem={gem} Comp={w['composite']:.2f} Anl={anl} MR={mr_s}")

log("=== DONE ===")
