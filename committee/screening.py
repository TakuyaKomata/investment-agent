"""
予算内スクリーニング（Phase 2）

責務:
- instruments.json の銘柄候補リストから、現在の株価で予算内に収まるものを抽出
- 単元未満株（S株）対応 / 単元株のみ で切り替え可能
- 取得失敗銘柄は『取得失敗』として明示
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from data.fetcher import fetch_ohlcv

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


@dataclass
class ScreeningResult:
    ticker: str
    name: str
    last_close: Optional[float]
    affordable_kabumini: bool   # 1株（S株）で予算内か
    affordable_unit: bool       # 1単元（100株）で予算内か
    error: Optional[str] = None


def load_instruments() -> list[dict]:
    path = CONFIG_DIR / "instruments.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    items: list[dict] = []
    for cat in ("stocks_jp", "stocks_us", "etfs_jp"):
        for it in raw.get(cat, []):
            items.append({
                "ticker": it["ticker"],
                "name": it["name"],
                "category": cat,
                "unit_size": 100 if cat == "stocks_jp" else 1,
            })
    return items


def load_budget() -> int:
    path = CONFIG_DIR / "risk_limits.json"
    return int(json.loads(path.read_text(encoding="utf-8"))["initial_capital_jpy"])


def screen(budget_jpy: Optional[int] = None) -> list[ScreeningResult]:
    if budget_jpy is None:
        budget_jpy = load_budget()
    items = load_instruments()
    results: list[ScreeningResult] = []
    for it in items:
        r = fetch_ohlcv(it["ticker"], period="1mo")
        if not r.success or r.indicators is None or r.indicators.last_close is None:
            results.append(ScreeningResult(
                ticker=it["ticker"], name=it["name"],
                last_close=None,
                affordable_kabumini=False, affordable_unit=False,
                error=r.error or "価格取得失敗",
            ))
            continue
        price = r.indicators.last_close
        results.append(ScreeningResult(
            ticker=it["ticker"], name=it["name"],
            last_close=price,
            affordable_kabumini=(price <= budget_jpy),
            affordable_unit=(price * it["unit_size"] <= budget_jpy),
        ))
    return results


def print_report(results: list[ScreeningResult], budget: int) -> None:
    print(f"\n=== 予算 ¥{budget:,} スクリーニング結果 ===\n")
    print(f"{'Ticker':<10} {'名称':<32} {'株価':>10} {'S株':>5} {'単元':>5}")
    print("-" * 70)
    for r in sorted(results, key=lambda x: (x.last_close or 0)):
        if r.error:
            print(f"{r.ticker:<10} {r.name:<32} {'ERR':>10} {'-':>5} {'-':>5}  ← {r.error[:40]}")
            continue
        s = "✓" if r.affordable_kabumini else "✗"
        u = "✓" if r.affordable_unit else "✗"
        print(f"{r.ticker:<10} {r.name:<32} {r.last_close:>10,.0f} {s:>5} {u:>5}")

    affordable_s = [r for r in results if r.affordable_kabumini]
    affordable_u = [r for r in results if r.affordable_unit]
    print(f"\n  → S株（単元未満）で買える: {len(affordable_s)}/{len(results)}銘柄")
    print(f"  → 1単元で買える          : {len(affordable_u)}/{len(results)}銘柄")


if __name__ == "__main__":
    budget = load_budget()
    results = screen(budget)
    print_report(results, budget)
