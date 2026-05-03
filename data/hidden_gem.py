"""
Hidden Gem スコア: 「期待値高 × 市場未反応」の銘柄を 0-100 で定量化。

設計思想:
- 数値計算のみ (LLM 不要) → コスト 0、決定論的
- スコア + 構成要素 + 解釈ラベル を返す
- factor_summary に注入して全エージェントが議論材料にする
- 単独銘柄判定だけでなく、watchlist スクリーニング/Comparator にも流用可能

スコア構成:
  +30  アナリスト目標株価まで +20% 以上 (機関期待大)
  +20  RSI < 40 (まだ買われていない)
  +25  業績 beat 3回以上 かつ 3ヶ月リターン < 0% (好業績未反映)
  +15  終値 < 50日MA (短期トレンド未転換)
  +10  出来高比 < 1.0x (個人投資家まだ気づいてない)
  -30  次回決算 14日以内 (イベントリスク = 純粋なバリュー機会ではない)
  -10  PER < 0 or > 200 or 0 < PER < 1 (データ異常 or 一時的損失)
  -10  ROE < 0 (本質的な収益性問題)
  -15  信用倍率 > 50 (戻り売り圧力甚大)
  -10  信用倍率 > 20 (買残過多)
  -5   信用倍率 > 10 (やや高め)

ラベル基準:
   80+  💎 強いバーゲン候補
   60-79 ✨ 注目バーゲン候補
   40-59 📊 評価妥当
   20-39 🔄 調整中
   0-19  ⛔ 既に織り込み済み or リスク優位

注意:
- 業績下振れ × 株価下落 は「バリュートラップ」になりうる → 業績 beat 条件を必須化
- 高ボラ銘柄は別の警戒が必要 (factor_summary 内の警告で対応)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class HiddenGemComponent:
    label: str
    score: float        # 加点 (マイナスもあり)
    reason: str         # 1行説明


@dataclass
class HiddenGemScore:
    total: int          # 0-100 (clamp)
    label: str          # "💎 強いバーゲン候補" 等
    components: list[HiddenGemComponent] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # 計算上の注意事項


def _label_from_score(s: int) -> str:
    if s >= 80:
        return "💎 強いバーゲン候補"
    if s >= 60:
        return "✨ 注目バーゲン候補"
    if s >= 40:
        return "📊 評価妥当"
    if s >= 20:
        return "🔄 調整中"
    return "⛔ 織り込み済み or リスク優位"


def _add(comps: list[HiddenGemComponent], label: str, score: float, reason: str) -> None:
    comps.append(HiddenGemComponent(label=label, score=score, reason=reason))


def calculate_hidden_gem_score(
    factors: dict[str, Any],
    indicators: Optional[Any] = None,
) -> HiddenGemScore:
    """factors (fetch_ticker_factors の出力) と indicators (TechnicalIndicators dataclass or dict) からスコア計算。

    indicators が None の場合、factors 内の momentum_3m や volatility_60d は使えるが、
    RSI/MA25/出来高比は無効化される。
    """
    # indicators を dict 風に統一アクセス可能にする
    def _ind(key: str) -> Any:
        if indicators is None:
            return None
        if isinstance(indicators, dict):
            return indicators.get(key)
        return getattr(indicators, key, None)

    comps: list[HiddenGemComponent] = []
    notes: list[str] = []
    total = 0.0

    # 1. アナリスト目標株価ギャップ
    tmp = factors.get("target_mean_price")
    last = factors.get("last_close")
    if isinstance(tmp, (int, float)) and isinstance(last, (int, float)) and last > 0:
        upside = (tmp / last - 1) * 100
        if upside >= 20:
            _add(comps, "目標株価ギャップ", 30, f"+{upside:.1f}% (機関期待大)")
            total += 30
        elif upside > 0:
            pts = 30 * (upside / 20)
            _add(comps, "目標株価ギャップ", pts, f"+{upside:.1f}% (やや期待)")
            total += pts
        else:
            _add(comps, "目標株価ギャップ", 0, f"{upside:+.1f}% (織り込み済 or 過大評価)")
    else:
        notes.append("アナリスト目標株価データなし")

    # 2. RSI < 40 → まだ買われてない
    rsi = _ind("rsi14")
    if isinstance(rsi, (int, float)):
        if rsi < 40:
            _add(comps, "RSI", 20, f"{rsi:.1f} (まだ買われてない)")
            total += 20
        elif rsi < 50:
            _add(comps, "RSI", 10, f"{rsi:.1f} (中立)")
            total += 10
        else:
            _add(comps, "RSI", 0, f"{rsi:.1f} (既に強い)")
    else:
        notes.append("RSIデータなし")

    # 3. 業績堅調 × 株価未反応 (王道)
    beat_count = factors.get("surprise_beat_count")
    avg_sup = factors.get("avg_surprise_pct")
    mom3m = factors.get("momentum_3m")
    if (isinstance(beat_count, int) and beat_count >= 3 and
            isinstance(mom3m, (int, float)) and mom3m < 0):
        _add(comps, "好業績未反映", 25,
             f"4Qで{beat_count}回beat (平均{avg_sup:+.1f}%) なのに3ヶ月リターン {mom3m:.1f}%")
        total += 25
    elif isinstance(beat_count, int) and beat_count >= 3:
        _add(comps, "好業績未反映", 10, f"4Qで{beat_count}回beat (株価既に反応)")
        total += 10
    elif isinstance(mom3m, (int, float)) and mom3m < -10 and isinstance(beat_count, int) and beat_count <= 1:
        _add(comps, "好業績未反映", -5,
             f"3ヶ月{mom3m:.1f}% かつ beat わずか{beat_count}回 → バリュートラップ警戒")
        total -= 5

    # 4. 終値 < 25MA (短期トレンド未転換)
    ma25 = _ind("ma25")
    close = _ind("close") or last
    if isinstance(ma25, (int, float)) and isinstance(close, (int, float)) and close < ma25:
        ratio_pct = (close / ma25 - 1) * 100
        _add(comps, "短期MA", 15, f"終値が25日MA を {ratio_pct:.1f}% 下回る (転換前)")
        total += 15

    # 5. 出来高比 < 1.0 (まだ気づかれてない)
    vr = _ind("volume_ratio")
    if isinstance(vr, (int, float)):
        if vr < 1.0:
            _add(comps, "出来高", 10, f"出来高比 {vr:.2f}x (低位)")
            total += 10
        elif vr > 2.0:
            _add(comps, "出来高", -5, f"出来高比 {vr:.2f}x (急騰中、既に気づかれてる)")
            total -= 5

    # ペナルティ
    eday = factors.get("next_earnings_days")
    if isinstance(eday, (int, float)):
        try:
            d = int(eday)
            if 0 <= d < 14:
                _add(comps, "決算ペナルティ", -30,
                     f"次回決算 {d}日後 (純粋なバリュー機会ではない)")
                total -= 30
        except Exception:
            pass

    per = factors.get("per")
    if isinstance(per, (int, float)) and (per < 0 or per > 200 or (0 < per < 1)):
        _add(comps, "PERペナルティ", -10, f"PER {per:.2f}倍 (異常値)")
        total -= 10

    roe = factors.get("roe")
    if isinstance(roe, (int, float)) and -100 < roe < 0:
        _add(comps, "ROEペナルティ", -10, f"ROE {roe:.1f}% (本質的収益性問題)")
        total -= 10

    # 信用倍率ペナルティ (高い = 戻り売り圧力)
    mr = factors.get("margin_ratio")
    if isinstance(mr, (int, float)):
        if mr > 50:
            _add(comps, "信用倍率ペナルティ", -15, f"信用倍率 {mr:.1f}倍 (戻り売り圧力甚大)")
            total -= 15
        elif mr > 20:
            _add(comps, "信用倍率ペナルティ", -10, f"信用倍率 {mr:.1f}倍 (買残過多)")
            total -= 10
        elif mr > 10:
            _add(comps, "信用倍率ペナルティ", -5, f"信用倍率 {mr:.1f}倍 (やや高め)")
            total -= 5

    # 0-100 にクランプ
    total_int = max(0, min(100, int(round(total))))

    return HiddenGemScore(
        total=total_int,
        label=_label_from_score(total_int),
        components=comps,
        notes=notes,
    )


def format_hidden_gem(score: HiddenGemScore) -> str:
    """factor_summary に組み込む Markdown を返す"""
    lines = [
        "",
        f"### 💎 Hidden Gem スコア: **{score.total}/100** — {score.label}",
        "",
        "「期待値高 × 市場未反応」の度合いを定量化。スコアが高いほど"
        "**「いい会社なのにまだ買われてない」可能性が高い** (バリュー機会候補)。",
        "",
        "| 構成要素 | 加点 | 根拠 |",
        "|---|---|---|",
    ]
    for c in score.components:
        sign = "+" if c.score > 0 else ""
        lines.append(f"| {c.label} | {sign}{c.score:.0f} | {c.reason} |")
    if score.notes:
        lines.append("")
        for n in score.notes:
            lines.append(f"_注: {n}_")
    lines.append("")
    return "\n".join(lines)
