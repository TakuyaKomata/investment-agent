"""
品質検証スクリプト: 失敗ケース投入 + トヨタ・アブレーション。

実行: python -m scripts.quality_test
出力: reports/quality_<日時>.md (要約)
     + 各実行の reports/<日時>_<ticker>.md
"""
from __future__ import annotations

import sys
import time
from datetime import datetime
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from committee.meeting import run_meeting, write_meeting_minutes, REPORT_DIR  # noqa: E402


# --- 失敗ケース投入 (盲点発見) -----------------------------------------
FAILURE_CASES = [
    ("6920.T", "レーザーテック", "高 PER グロース・高ボラ"),
    ("3382.T", "セブン&アイ", "買収騒動の特殊事象"),
    ("9501.T", "東京電力", "万年低 PER のバリュートラップ候補"),
    ("6501.T", "日立", "健全な大型株 (コントロール群)"),
]

# --- アブレーション (要素分解) -----------------------------------------
ABLATION_TARGET = "7203.T"
ABLATIONS = [
    ("full",          {}),
    ("no_edinet",     {"skip_edinet": True}),
    ("no_news_all",   {"skip_news": True}),
    ("no_tdnet",      {"skip_tdnet": True}),
    ("no_regime",     {"skip_regime": True}),
]


def run_one(label: str, ticker: str, **kwargs) -> tuple:
    print(f"\n========== {label}: {ticker} ==========")
    t0 = time.time()
    try:
        # 検証は gpt-4o-mini で統一 (gpt-5 のレート制限を避け、横比較を公平に)
        m = run_meeting(
            ticker=ticker, horizon_days=90,
            model="gpt-4o-mini",
            progress=print, **kwargs,
        )
        path = write_meeting_minutes(m, suffix=f"_{label}")
        elapsed = time.time() - t0
        print(f"  → {path.name}  decision={m.final_decision}  ({elapsed:.1f}s)")
        return (label, ticker, m.final_decision, m.veto_reasons, path.name, elapsed, None)
    except Exception as e:
        elapsed = time.time() - t0
        print(f"  ❌ ERROR: {e} ({elapsed:.1f}s)")
        return (label, ticker, "ERROR", [str(e)], None, elapsed, str(e))


def main() -> int:
    started = time.time()
    results: list[tuple] = []

    print("\n#################### Failure Cases ####################")
    for ticker, name, why in FAILURE_CASES:
        print(f"\n>> {ticker} ({name}): {why}")
        r = run_one("fail", ticker)
        results.append(r)

    print("\n#################### Ablation: 7203.T ####################")
    for label, kwargs in ABLATIONS:
        r = run_one(f"abl_{label}", ABLATION_TARGET, **kwargs)
        results.append(r)

    elapsed = time.time() - started
    ts = datetime.now().strftime("%Y%m%d-%H%M")
    summary_path = REPORT_DIR / f"quality_{ts}.md"
    lines = [
        f"# 品質検証レポート ({ts})",
        "",
        f"- 総所要時間: {elapsed:.1f}s",
        "",
        "## 失敗ケース投入結果",
        "",
        "| Ticker | 性質 | 判定 | 理由 |",
        "|---|---|---|---|",
    ]
    desc_map = {t: (n, w) for t, n, w in FAILURE_CASES}
    for label, ticker, decision, reasons, fname, sec, err in results:
        if label != "fail":
            continue
        name, why = desc_map.get(ticker, ("?", "?"))
        rs = "; ".join(reasons[:3]) if reasons else "-"
        lines.append(f"| {ticker} ({name}) | {why} | {decision} | {rs} |")

    lines += [
        "",
        "## アブレーション結果 (7203.T)",
        "",
        "| パターン | 判定 | 理由(冒頭3) | ファイル |",
        "|---|---|---|---|",
    ]
    for label, ticker, decision, reasons, fname, sec, err in results:
        if not label.startswith("abl_"):
            continue
        rs = "; ".join(reasons[:3]) if reasons else "-"
        f = fname or "-"
        lines.append(f"| {label[4:]} | {decision} | {rs} | {f} |")

    lines += [
        "",
        "## 各実行の詳細議事録",
        "",
    ]
    for label, ticker, decision, reasons, fname, sec, err in results:
        if fname:
            lines.append(f"- {label}: {ticker} → {fname} ({sec:.0f}s)")
        else:
            lines.append(f"- {label}: {ticker} → ERROR: {err}")

    summary_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n=== 完了 (elapsed={elapsed:.1f}s) ===")
    print(f"summary: {summary_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
