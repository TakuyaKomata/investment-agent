"""
Mispricing Diagnostic: 「なぜ市場が未反応か?」を診断する。

目的:
- Hidden Gem スコアが高いとき、その理由 (上がらない理由) を構造化して提示
- 「上がらない理由がはっきりあるのに買い判定」を防ぐ
- 妥当な未反応理由 / ネガティブ材料 / 説明不可 の3カテゴリに分類

入力:
- factors: fetch_ticker_factors の出力
- indicators: TechnicalIndicators dataclass (or None)
- regime_label: "RISK_ON" / "NEUTRAL" / "RISK_OFF" / None
- news_summary_text: News Collector の出力 (str or None)
- aa_warnings: アナリスト格付け警告リスト (list[str])

出力:
- MispricingReport(
    valid_reasons: list[str],     # 妥当な未反応理由 (説明可能)
    negative_signals: list[str],  # ネガティブ材料 (上値重い理由)
    unexplained_factors: list[str], # 説明不可 (純粋な機会候補)
    score_adjustment: int,        # Hidden Gem スコアへの加減点 (-30〜+10)
    summary: str,                 # 1行総合判断
)

設計思想:
- LLM 不要、決定論的
- valid_reasons が多い = 「なるほど、だから動いてないのか」と納得できる
- negative_signals が多い = 「触らない方が良い」サイン → スコア大幅減点
- unexplained_factors が多い = 「謎の好機」候補 → スコア小幅加点
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class MispricingReport:
    valid_reasons: list[str] = field(default_factory=list)
    negative_signals: list[str] = field(default_factory=list)
    unexplained_factors: list[str] = field(default_factory=list)
    score_adjustment: int = 0
    summary: str = ""


# News Collector 出力から弱気度を判定する正規表現
_NEWS_BEARISH_PATTERNS = [
    re.compile(r"全体センチメント[:：\s]*\*?\*?\s*(弱気|ネガティブ|bearish|negative)", re.I),
    re.compile(r"Bull が見るべき材料[\s\S]{0,100}該当なし", re.I),
]
_NEWS_BULLISH_PATTERNS = [
    re.compile(r"全体センチメント[:：\s]*\*?\*?\s*(強気|ポジティブ|bullish|positive)", re.I),
]


def _ind(indicators: Optional[Any], key: str) -> Any:
    if indicators is None:
        return None
    if isinstance(indicators, dict):
        return indicators.get(key)
    return getattr(indicators, key, None)


def diagnose_mispricing(
    factors: dict[str, Any],
    indicators: Optional[Any] = None,
    regime_label: Optional[str] = None,
    news_summary_text: Optional[str] = None,
    aa_warnings: Optional[list[str]] = None,
) -> MispricingReport:
    """「なぜ未反応か」を診断。Hidden Gem スコア前提 (高スコア銘柄に意味がある)。"""
    rep = MispricingReport()
    aa_warnings = aa_warnings or []

    # === 1. 妥当な未反応理由 (valid_reasons) ===
    # A. 決算待ち
    eday = factors.get("next_earnings_days")
    if isinstance(eday, (int, float)):
        try:
            d = int(eday)
            if 0 <= d < 30:
                rep.valid_reasons.append(
                    f"決算待ち ({d}日後): 機関は決算結果を見てから動く慣性"
                )
        except Exception:
            pass

    # B. ボラ過大で機関が買えない
    vol60 = factors.get("volatility_60d")
    if isinstance(vol60, (int, float)) and vol60 > 30:
        rep.valid_reasons.append(
            f"ボラ過大 (60日年率 {vol60:.1f}%): 機関のリスク管理上ポジション取りにくい"
        )

    # C. 出来高低下 = 市場の関心薄い
    vr = _ind(indicators, "volume_ratio")
    if isinstance(vr, (int, float)) and vr < 0.7:
        rep.valid_reasons.append(
            f"出来高低位 ({vr:.2f}x): 市場の関心が薄れている (流動性リスク)"
        )

    # D. マクロ逆風 (RISK_OFF)
    if regime_label == "RISK_OFF":
        rep.valid_reasons.append(
            "市場レジームが RISK_OFF: 全般的にリスク資産が買われにくい環境"
        )

    # === 2. ネガティブ材料 (negative_signals) ===
    # E. ニュースセンチメントが弱気
    if news_summary_text:
        for pat in _NEWS_BEARISH_PATTERNS:
            if pat.search(news_summary_text):
                rep.negative_signals.append(
                    "News Collector: ネガティブニュース優勢 ← 内容を要確認"
                )
                break

    # F. アナリスト格下げトレンド
    for w in aa_warnings:
        if "格下げ" in w or "下方修正" in w:
            rep.negative_signals.append(
                f"アナリスト動向: {w[:100]}"
            )

    # G. ROE マイナス (本質的問題)
    roe = factors.get("roe")
    if isinstance(roe, (int, float)) and -100 < roe < 0:
        rep.negative_signals.append(
            f"ROE マイナス ({roe:.1f}%): 本質的な収益性の問題"
        )

    # H. 過去 4Q で beat 1回以下 (業績モメンタム弱)
    beat_count = factors.get("surprise_beat_count")
    avg_sup = factors.get("avg_surprise_pct")
    if (isinstance(beat_count, int) and beat_count <= 1 and
            isinstance(avg_sup, (int, float)) and avg_sup < 0):
        rep.negative_signals.append(
            f"業績モメンタム弱: 4Qで beat わずか{beat_count}回 (平均サプライズ {avg_sup:+.1f}%)"
        )

    # I. アナリスト目標株価より既に上 (プロは『割高』判定)
    tmp = factors.get("target_mean_price")
    last = factors.get("last_close")
    if (isinstance(tmp, (int, float)) and isinstance(last, (int, float))
            and last > 0 and tmp < last):
        gap = (tmp / last - 1) * 100
        rep.negative_signals.append(
            f"アナリスト目標株価より上 ({gap:+.1f}%): プロは『割高』と評価"
        )

    # === 3. 説明不可な要素 (unexplained_factors) ===
    # J. RSI 低い + マクロ良い + 業績良い + ニュース中立 → 説明不可
    rsi = _ind(indicators, "rsi14")
    has_rsi_low = isinstance(rsi, (int, float)) and rsi < 40
    has_good_regime = regime_label in ("RISK_ON", "NEUTRAL")
    has_good_earnings = (isinstance(beat_count, int) and beat_count >= 3 and
                        isinstance(avg_sup, (int, float)) and avg_sup > 0)
    has_neutral_news = (news_summary_text is None or
                       not any(p.search(news_summary_text) for p in _NEWS_BEARISH_PATTERNS))
    if has_rsi_low and has_good_regime and has_good_earnings and has_neutral_news:
        rep.unexplained_factors.append(
            "RSI 低 + レジーム良 + 業績堅調 + ニュース中立 → 純粋なバリュー機会の可能性"
        )

    # K. 短期下落 + 業績堅調 + ニュース無風
    mom3m = factors.get("momentum_3m")
    if (isinstance(mom3m, (int, float)) and mom3m < -10 and
            has_good_earnings and has_neutral_news):
        rep.unexplained_factors.append(
            f"3ヶ月-{abs(mom3m):.1f}% かつ業績堅調・ニュース無風 → 過剰反応の可能性"
        )

    # === 4. スコア調整 ===
    # ネガティブ多い → 大幅減点 (購入リスク高)
    rep.score_adjustment -= len(rep.negative_signals) * 10
    # 説明不可 → 加点 (純粋な機会の可能性)
    rep.score_adjustment += len(rep.unexplained_factors) * 5
    # クランプ
    rep.score_adjustment = max(-30, min(15, rep.score_adjustment))

    # === 5. 総合判断テキスト ===
    n_v = len(rep.valid_reasons)
    n_n = len(rep.negative_signals)
    n_u = len(rep.unexplained_factors)

    if n_n >= 2:
        rep.summary = (
            f"⛔ 上がらない理由が明確 (ネガ{n_n}件): "
            "「いい銘柄なのに未反応」ではなく『触ってはいけない理由』が複数ある可能性大"
        )
    elif n_n == 1 and n_u == 0:
        rep.summary = (
            f"⚠ ネガティブ材料あり ({rep.negative_signals[0][:50]}): 慎重判断"
        )
    elif n_u >= 1 and n_n == 0:
        rep.summary = (
            f"💎 説明不可な未反応 ({n_u}件): 純粋なバリュー機会の可能性が高い"
        )
    elif n_v >= 2:
        rep.summary = (
            f"🔄 妥当な未反応理由が{n_v}件 (決算待ち/ボラ過大等): イベント通過まで様子見"
        )
    else:
        rep.summary = "📊 中立: 強い理由なし"

    return rep


def format_mispricing_report(rep: MispricingReport) -> str:
    """factor_summary に組み込む Markdown を返す"""
    lines = [
        "",
        "### 🔍 「なぜ未反応?」診断レポート",
        "",
        f"**総合判断**: {rep.summary}",
        "",
    ]
    if rep.score_adjustment != 0:
        sign = "+" if rep.score_adjustment > 0 else ""
        lines.append(f"_Hidden Gem スコア調整: **{sign}{rep.score_adjustment}** 点_")
        lines.append("")

    if rep.valid_reasons:
        lines.append("**✓ 妥当な未反応理由 (説明可能、納得できる):**")
        for r in rep.valid_reasons:
            lines.append(f"- {r}")
        lines.append("")
    if rep.negative_signals:
        lines.append("**⚠ ネガティブ材料 (上値重い理由):**")
        for r in rep.negative_signals:
            lines.append(f"- {r}")
        lines.append("")
    if rep.unexplained_factors:
        lines.append("**❓ 説明できない要素 (純粋な機会の可能性):**")
        for r in rep.unexplained_factors:
            lines.append(f"- {r}")
        lines.append("")
    if not (rep.valid_reasons or rep.negative_signals or rep.unexplained_factors):
        lines.append("_該当なし: 強い未反応理由は見つからない_")
        lines.append("")
    return "\n".join(lines)
