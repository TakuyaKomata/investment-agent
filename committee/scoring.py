"""
ファクタースコアリング（Phase 3）

責務:
- 各銘柄について複数ファクター（モメンタム/バリュー/クオリティ/配当/低ボラ）を計算
- 横断的に z-score 化して合成スコアを算出
- 取得失敗 / 計算不能なファクターは None のまま伝搬（推測で埋めない）

ウェイト:
  momentum 0.30 / value 0.20 / quality 0.20 / yield 0.15 / low_vol 0.15

注意:
- バリュー/クオリティ/配当は yfinance の Ticker.info に依存。取得不安定なため None 許容
- N が小さいユニバースでも z-score は計算可能だが、信頼性は落ちる
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional


WEIGHTS = {
    "momentum": 0.30,
    "value": 0.20,
    "quality": 0.20,
    "yield": 0.15,
    "low_vol": 0.15,
}


@dataclass
class FactorRow:
    ticker: str
    name: str
    market: str
    last_close: Optional[float] = None
    avg_dollar_volume: Optional[float] = None  # 1日平均売買代金（円 or USD）
    momentum_3m: Optional[float] = None        # 直近3ヶ月リターン(%)
    volatility_60d: Optional[float] = None     # 直近60日 日次リターンstd（年率化%）
    per: Optional[float] = None
    forward_pe: Optional[float] = None         # 予想PER (来期)
    roe: Optional[float] = None                # %
    div_yield: Optional[float] = None          # %
    market_cap: Optional[float] = None         # 円 or USD
    next_earnings_days: Optional[int] = None   # 次回決算までの日数（負なら過去）
    # アナリストコンセンサス
    target_mean_price: Optional[float] = None
    target_high_price: Optional[float] = None
    target_low_price: Optional[float] = None
    num_analysts: Optional[int] = None
    recommendation_mean: Optional[float] = None  # 1=Strong Buy ... 5=Strong Sell
    recommendation_key: Optional[str] = None     # "buy" / "hold" / "sell" 等
    # 過去決算サプライズ (直近4Q)
    earnings_surprise_history: list[dict] = field(default_factory=list)  # [{quarter, eps_actual, eps_estimate, surprise_pct}]
    avg_surprise_pct: Optional[float] = None
    surprise_beat_count: Optional[int] = None  # 過去4Qで+のサプライズ数
    # 信用倍率
    margin_ratio: Optional[float] = None  # 買残/売残 (高い→戻り売り圧力大)
    error: Optional[str] = None
    notes: list[str] = field(default_factory=list)


def _zscore(values: list[Optional[float]]) -> list[Optional[float]]:
    nums = [v for v in values if v is not None and not math.isnan(v)]
    if len(nums) < 2:
        return [None] * len(values)
    mean = sum(nums) / len(nums)
    var = sum((v - mean) ** 2 for v in nums) / len(nums)
    std = math.sqrt(var) if var > 0 else 0.0
    if std == 0:
        return [0.0 if v is not None else None for v in values]
    return [
        (v - mean) / std if (v is not None and not math.isnan(v)) else None
        for v in values
    ]


def compute_composite_scores(rows: list[FactorRow]) -> list[dict]:
    """
    各 FactorRow に対し、ユニバース横断の z-score と合成スコアを返す。

    Returns:
        list of dict: { ticker, name, composite, components, missing }
    """
    momentum = [r.momentum_3m for r in rows]
    # value: 1/PER（PER>0 のみ）
    value = [(1.0 / r.per) if (r.per is not None and r.per > 0) else None for r in rows]
    quality = [r.roe for r in rows]
    yields = [r.div_yield for r in rows]
    # low_vol: ボラの逆数を z 化（高い方が良い）
    low_vol = [(-v) if v is not None else None for v in [r.volatility_60d for r in rows]]

    z_mom = _zscore(momentum)
    z_val = _zscore(value)
    z_qua = _zscore(quality)
    z_yld = _zscore(yields)
    z_vol = _zscore(low_vol)

    out = []
    for i, r in enumerate(rows):
        comps = {
            "momentum": z_mom[i],
            "value": z_val[i],
            "quality": z_qua[i],
            "yield": z_yld[i],
            "low_vol": z_vol[i],
        }
        # 欠損ファクターは合成スコア計算から除外しウェイトを再正規化
        present = {k: v for k, v in comps.items() if v is not None}
        missing = [k for k, v in comps.items() if v is None]
        # 低カバレッジボーナス: アナリスト 0-5人 → 機関が見落としている可能性
        low_coverage_bonus = 0.0
        if r.num_analysts is not None and r.num_analysts <= 5:
            low_coverage_bonus = 0.3
        elif r.num_analysts is None:
            # カバレッジ情報なし（≒ゼロカバレッジ）→ 控えめにボーナス
            low_coverage_bonus = 0.15

        if not present:
            composite = None
        else:
            w_total = sum(WEIGHTS[k] for k in present.keys())
            composite = sum(WEIGHTS[k] * v for k, v in present.items()) / w_total + low_coverage_bonus
        out.append({
            "ticker": r.ticker,
            "name": r.name,
            "market": r.market,
            "composite": composite,
            "components": comps,
            "missing": missing,
            "low_coverage_bonus": low_coverage_bonus,
            "raw": {
                "last_close": r.last_close,
                "momentum_3m": r.momentum_3m,
                "per": r.per,
                "forward_pe": r.forward_pe,
                "roe": r.roe,
                "div_yield": r.div_yield,
                "volatility_60d": r.volatility_60d,
                "avg_dollar_volume": r.avg_dollar_volume,
                "market_cap": r.market_cap,
                "next_earnings_days": r.next_earnings_days,
                "num_analysts": r.num_analysts,
                "margin_ratio": r.margin_ratio,
            },
            "error": r.error,
            "notes": r.notes,
        })
    return out
