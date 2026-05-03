"""
本格スクリーニング（Phase 3 / B案）

5ステージパイプライン:
  Stage 1: ユニバース取得（data/universe.py）
  Stage 2: 機械的フィルタ（売買代金/価格/決算/時価総額）
  Stage 3: ファクタースコアリング（committee/scoring.py）
  Stage 4: テクニカル確認（RSI/200MA/出来高）
  Stage 5: 上位 N 銘柄を watchlist として保存

旧 screen() (Phase 2 簡易版) は後方互換のため残す。
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from data.fetcher import fetch_ohlcv
from data.factors import fetch_factor_row
from data.universe import build_universe
from committee.scoring import FactorRow, compute_composite_scores

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


# ---- Phase 2 後方互換 -----------------------------------------------------

@dataclass
class ScreeningResult:
    ticker: str
    name: str
    last_close: Optional[float]
    affordable_kabumini: bool
    affordable_unit: bool
    error: Optional[str] = None


def load_instruments() -> list[dict]:
    path = CONFIG_DIR / "instruments.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    items: list[dict] = []
    for cat in ("stocks_jp", "stocks_us", "etfs_jp"):
        for it in raw.get(cat, []):
            items.append({
                "ticker": it["ticker"], "name": it["name"],
                "category": cat,
                "unit_size": 100 if cat == "stocks_jp" else 1,
            })
    return items


def load_budget() -> int:
    path = CONFIG_DIR / "risk_limits.json"
    return int(json.loads(path.read_text(encoding="utf-8"))["initial_capital_jpy"])


def load_risk_limits() -> dict:
    return json.loads((CONFIG_DIR / "risk_limits.json").read_text(encoding="utf-8"))


def screen(budget_jpy: Optional[int] = None) -> list[ScreeningResult]:
    """Phase 2 簡易版（instruments.json ベース）。後方互換のため残置。"""
    if budget_jpy is None:
        budget_jpy = load_budget()
    items = load_instruments()
    results: list[ScreeningResult] = []
    for it in items:
        r = fetch_ohlcv(it["ticker"], period="1mo")
        if not r.success or r.indicators is None or r.indicators.last_close is None:
            results.append(ScreeningResult(
                ticker=it["ticker"], name=it["name"], last_close=None,
                affordable_kabumini=False, affordable_unit=False,
                error=r.error or "価格取得失敗",
            ))
            continue
        price = r.indicators.last_close
        results.append(ScreeningResult(
            ticker=it["ticker"], name=it["name"], last_close=price,
            affordable_kabumini=(price <= budget_jpy),
            affordable_unit=(price * it["unit_size"] <= budget_jpy),
        ))
    return results


# ---- Phase 3: 本格パイプライン ---------------------------------------------

def _usdjpy() -> Optional[float]:
    try:
        r = fetch_ohlcv("JPY=X", period="5d")
        if r.success and r.indicators and r.indicators.last_close:
            return float(r.indicators.last_close)
    except Exception:
        pass
    return None


def stage2_mechanical_filter(
    rows: list[FactorRow],
    budget_jpy: int,
    min_daily_volume_jpy: int,
    earnings_buffer_days: int,
    min_market_cap_jpy: float = 1e11,
    max_market_cap_jpy: Optional[float] = None,
    max_margin_ratio: Optional[float] = None,
    usdjpy: Optional[float] = None,
) -> tuple[list[FactorRow], list[dict]]:
    passed: list[FactorRow] = []
    rejected: list[dict] = []

    for r in rows:
        reasons: list[str] = []

        adv_jpy = r.avg_dollar_volume
        mcap_jpy = r.market_cap
        if r.market == "US" and usdjpy:
            if adv_jpy is not None:
                adv_jpy = adv_jpy * usdjpy
            if mcap_jpy is not None:
                mcap_jpy = mcap_jpy * usdjpy

        if r.last_close is None:
            reasons.append("価格取得失敗")
        else:
            price_jpy = r.last_close * (usdjpy or 1.0) if r.market == "US" else r.last_close
            if price_jpy > budget_jpy:
                reasons.append(f"1株価格>{budget_jpy:,}円(=¥{price_jpy:,.0f})")

        if adv_jpy is None:
            reasons.append("売買代金取得失敗")
        elif adv_jpy < min_daily_volume_jpy:
            reasons.append(f"売買代金<¥{min_daily_volume_jpy:,}")

        if r.next_earnings_days is not None:
            if 0 <= r.next_earnings_days < earnings_buffer_days:
                reasons.append(f"決算{r.next_earnings_days}日前")

        if mcap_jpy is not None and mcap_jpy < min_market_cap_jpy:
            reasons.append(f"時価総額<¥{min_market_cap_jpy:,.0f}")

        if max_market_cap_jpy is not None and mcap_jpy is not None and mcap_jpy > max_market_cap_jpy:
            reasons.append(f"時価総額>¥{max_market_cap_jpy:,.0f}")

        if max_margin_ratio is not None and r.margin_ratio is not None and r.margin_ratio > max_margin_ratio:
            reasons.append(f"信用倍率{r.margin_ratio:.1f}倍>{max_margin_ratio}倍")

        if reasons:
            rejected.append({"ticker": r.ticker, "name": r.name, "reasons": reasons})
        else:
            passed.append(r)

    return passed, rejected


@dataclass
class TechCheck:
    rsi14: Optional[float]
    above_ma200: Optional[bool]
    volume_ratio: Optional[float]
    pass_tech: bool
    notes: list[str]


def stage4_tech_confirm(ticker: str) -> TechCheck:
    r = fetch_ohlcv(ticker, period="1y")
    if not r.success or r.indicators is None:
        return TechCheck(None, None, None, False, [r.error or "テクニカル取得失敗"])
    ind = r.indicators
    notes: list[str] = []
    above = None
    if ind.last_close is not None and ind.ma200 is not None:
        above = ind.last_close > ind.ma200
    elif ind.ma200 is None:
        notes.append("200MA未計算")

    rsi_ok = ind.rsi14 is None or (25 <= ind.rsi14 <= 65)
    above_ok = above is True or above is None
    vol_ok = ind.volume_ratio is None or ind.volume_ratio >= 0.7

    return TechCheck(
        rsi14=ind.rsi14, above_ma200=above, volume_ratio=ind.volume_ratio,
        pass_tech=bool(rsi_ok and above_ok and vol_ok), notes=notes,
    )


def run_pipeline(
    top_n: int = 30,
    include_jp: bool = True,
    include_us: bool = True,
    include_smallmid: bool = False,
    progress: Optional[Callable[[str], None]] = None,
    skip_tech: bool = False,
    sleep_between: float = 0.0,
    universe_limit: Optional[int] = None,
    market_cap_min: Optional[float] = None,
    market_cap_max: Optional[float] = None,
) -> dict:
    log = progress or (lambda _m: None)
    started = time.time()

    log("[Stage 1] ユニバース取得...")
    universe, errs = build_universe(include_jp=include_jp, include_us=include_us,
                                     include_smallmid=include_smallmid)
    log(f"  → {len(universe)} 銘柄 (errors={errs})")
    if not universe:
        return {"error": "ユニバース取得に失敗", "errors": errs}

    # 時価総額レンジ指定時、大型株ソースをスキップして高速化
    if market_cap_max is not None and market_cap_max <= 5e11 and include_smallmid:
        before = len(universe)
        universe = [u for u in universe if u.source not in ("nikkei225", "topix_core30", "sp500")]
        log(f"  → 大型株ソース除外: {before} → {len(universe)} 銘柄")

    if universe_limit:
        universe = universe[:universe_limit]
        log(f"  → {universe_limit} 銘柄に制限")

    usdjpy = _usdjpy() if include_us else None
    log(f"  USD/JPY={usdjpy}")

    log(f"[Factors] {len(universe)} 銘柄のファクター取得中...")
    rows: list[FactorRow] = []

    # 大量銘柄対応: タイムアウト付き取得 (30秒/銘柄)
    # yfinance は内部でグローバル session/cookie を共有するため max_workers=1 推奨
    # (並列だと "Invalid Crumb" 401 が多発)
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
    FACTOR_TIMEOUT = 30  # 秒

    def _fetch_one(u):
        return fetch_factor_row(u.ticker, u.name, u.market)

    with ThreadPoolExecutor(max_workers=1) as pool:
        for i, u in enumerate(universe, 1):
            if i % 25 == 0 or i == len(universe):
                log(f"  {i}/{len(universe)} {u.ticker}")
            fut = pool.submit(_fetch_one, u)
            try:
                row = fut.result(timeout=FACTOR_TIMEOUT)
                rows.append(row)
            except FuturesTimeout:
                log(f"  ⚠ {u.ticker} タイムアウト ({FACTOR_TIMEOUT}s) - スキップ")
                rows.append(FactorRow(ticker=u.ticker, name=u.name, market=u.market,
                                      error=f"タイムアウト({FACTOR_TIMEOUT}s)"))
            except Exception as e:
                log(f"  ⚠ {u.ticker} エラー: {e}")
                rows.append(FactorRow(ticker=u.ticker, name=u.name, market=u.market,
                                      error=str(e)))
            if sleep_between:
                time.sleep(sleep_between)

    log("[Stage 2] 機械的フィルタ...")
    risk = load_risk_limits()
    budget = int(risk["initial_capital_jpy"])
    mcap_min = market_cap_min if market_cap_min is not None else 1e11
    max_mr = risk.get("max_margin_ratio")
    if max_mr is not None:
        max_mr = float(max_mr)
    passed, rejected = stage2_mechanical_filter(
        rows, budget_jpy=budget,
        min_daily_volume_jpy=int(risk["min_daily_volume_jpy"]),
        earnings_buffer_days=int(risk["earnings_buffer_days"]),
        min_market_cap_jpy=mcap_min,
        max_market_cap_jpy=market_cap_max,
        max_margin_ratio=max_mr,
        usdjpy=usdjpy,
    )
    log(f"  → 通過 {len(passed)} / リジェクト {len(rejected)}")

    log("[Stage 3] ファクタースコアリング...")
    scored = compute_composite_scores(passed)
    scored_valid = [s for s in scored if s["composite"] is not None]
    scored_valid.sort(key=lambda x: x["composite"], reverse=True)
    log(f"  → スコア計算成功 {len(scored_valid)}")

    cand_pool = scored_valid[: max(top_n * 3, top_n)]

    # Stage 3.5: 信用倍率の取得+フィルタ (上位候補のみ、日本株限定)
    jp_cands = [s for s in cand_pool if s.get("market") == "JP"]
    if jp_cands and max_mr is not None:
        log(f"[Stage 3.5] 信用倍率取得 ({len(jp_cands)} 銘柄)...")
        from data.margin_ratio import fetch_margin_ratio
        mr_rejected = []
        for i, s in enumerate(jp_cands, 1):
            if i % 10 == 0 or i == len(jp_cands):
                log(f"  {i}/{len(jp_cands)} {s['ticker']}")
            try:
                md = fetch_margin_ratio(s["ticker"])
                if md.margin_ratio is not None:
                    s["raw"]["margin_ratio"] = md.margin_ratio
                    if md.margin_ratio > max_mr:
                        mr_rejected.append(s["ticker"])
            except Exception:
                pass
            if sleep_between:
                time.sleep(sleep_between)
        if mr_rejected:
            cand_pool = [s for s in cand_pool if s["ticker"] not in set(mr_rejected)]
            log(f"  → 信用倍率フィルタで {len(mr_rejected)} 銘柄除外: {mr_rejected[:5]}")
        else:
            log(f"  → 信用倍率フィルタ: 全銘柄パス")

    if not skip_tech:
        log(f"[Stage 4] テクニカル確認 (上位{len(cand_pool)})...")
        for s in cand_pool:
            tc = stage4_tech_confirm(s["ticker"])
            s["tech"] = asdict(tc)
            if sleep_between:
                time.sleep(sleep_between)
        survivors = [s for s in cand_pool if s["tech"]["pass_tech"]]
    else:
        for s in cand_pool:
            s["tech"] = None
        survivors = cand_pool

    final = survivors[:top_n]
    log(f"[Stage 5] 最終 watchlist: {len(final)} 銘柄")

    # Hidden Gem スコア付与 (期待値高 × 市場未反応の度合い)
    try:
        from data.hidden_gem import calculate_hidden_gem_score
        for w in final:
            raw = w.get("raw") or {}
            # screening 段階では indicators 未取得 (Stage4 skipped 等) なので
            # tech 結果があれば dict に変換して渡す
            tech = w.get("tech")
            if isinstance(tech, dict):
                ind = tech
            else:
                ind = None
            # raw に target_mean_price 等が無い場合 None で問題なし (スコア部分がスキップされる)
            score = calculate_hidden_gem_score(raw, ind)
            w["hidden_gem"] = {
                "score": score.total,
                "label": score.label,
                "components": [
                    {"label": c.label, "score": c.score, "reason": c.reason}
                    for c in score.components
                ],
            }
        # スコア降順で並び替え (機関期待×未反応 を上位に)
        final.sort(key=lambda x: -(x.get("hidden_gem", {}).get("score") or 0))
        log(f"[Stage 5b] Hidden Gem スコア付与+並び替え 完了")
    except Exception as e:
        log(f"[Stage 5b] Hidden Gem 計算失敗: {e}")

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "elapsed_sec": round(time.time() - started, 1),
        "universe_size": len(universe),
        "universe_errors": errs,
        "usdjpy": usdjpy,
        "filters": {
            "budget_jpy": budget,
            "min_daily_volume_jpy": risk["min_daily_volume_jpy"],
            "earnings_buffer_days": risk["earnings_buffer_days"],
            "min_market_cap_jpy": mcap_min,
            "max_market_cap_jpy": market_cap_max,
        },
        "stage2": {"passed": len(passed), "rejected": len(rejected)},
        "stage3": {"scored": len(scored_valid)},
        "stage4_skipped": skip_tech,
        "watchlist": final,
        "rejected_sample": rejected[:30],
    }


def save_watchlist(result: dict, path: Optional[Path] = None) -> Path:
    if path is None:
        path = CONFIG_DIR / "watchlist.json"
    path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return path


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


if __name__ == "__main__":
    budget = load_budget()
    results = screen(budget)
    print_report(results, budget)
