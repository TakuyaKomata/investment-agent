"""改善検証: 3382 (日本語ニュース効果) + 6920 (異常データ検知)"""
from __future__ import annotations
import sys, time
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

CASES = [
    ("3382.T", "セブン&アイ (日本語ニュース効果検証)"),
    ("6920.T", "レーザーテック (異常データ検知 + アナリスト変動)"),
]


def main() -> int:
    started = time.time()
    results = []
    for ticker, why in CASES:
        print(f"\n========== {ticker}: {why} ==========")
        t0 = time.time()
        m = run_meeting(
            ticker=ticker, horizon_days=90,
            model="gpt-4o-mini",
            progress=print,
        )
        path = write_meeting_minutes(m, suffix="_v2")
        elapsed = time.time() - t0
        print(f"  → {path.name}  decision={m.final_decision}  ({elapsed:.1f}s)")
        results.append((ticker, m.final_decision, m.chief_decision,
                        m.chief_confidence, m.risk_decision, m.risk_confidence,
                        m.warnings, path.name))
    elapsed = time.time() - started

    ts = datetime.now().strftime("%Y%m%d-%H%M")
    sp = REPORT_DIR / f"quality_v2_{ts}.md"
    lines = [f"# 改善後検証 ({ts})", "",
             f"- 総時間: {elapsed:.1f}s", "",
             "## 結果", "",
             "| Ticker | final | chief(conf) | risk(conf) | 警告数 | ファイル |",
             "|---|---|---|---|---|---|"]
    for tk, fd, cd, cc, rd, rc, ws, fn in results:
        cc_s = f"({cc})" if cc else ""
        rc_s = f"({rc})" if rc else ""
        lines.append(f"| {tk} | {fd} | {cd or '?'}{cc_s} | {rd or '?'}{rc_s} | {len(ws)} | {fn} |")
    lines += ["", "## 各銘柄の警告リスト", ""]
    for tk, fd, cd, cc, rd, rc, ws, fn in results:
        lines.append(f"### {tk}")
        for w in ws:
            lines.append(f"- {w}")
        lines.append("")
    sp.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n=== DONE ({elapsed:.1f}s) ===\nsummary: {sp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
