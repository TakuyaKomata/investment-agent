"""
合議オーケストレータ（Phase 3b 本実装）

責務:
- 各エージェントのプロンプトをロード
- データを各エージェントに配って LLM 経由で意見を取得
- Bull→Bear→Tech→Fund→Macro→Chief→Risk の順で実行
- (オプション) Bull↔Bear の対話ラウンド
- 議事録を reports/ に出力

複数銘柄合議:
- 各候補で run_meeting() を回す
- Comparator にランク付けさせる
- Portfolio Manager に配分案を出させる
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from data.fetcher import fetch_ohlcv, format_indicators
from data.factors import fetch_factor_row
from data.news import fetch_news, format_news_for_collector
from data.tdnet import fetch_disclosures_for_ticker, format_disclosures_for_collector
from data.regime import get_market_regime, format_regime_summary
from data.news_jp import fetch_jp_news, format_jp_news_for_collector
from data.edinet import (
    EdinetAuthError,
    get_latest_financial_report,
    format_report_summary,
)
from llm.client import complete

PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts"
REPORT_DIR = Path(__file__).resolve().parent.parent / "reports"
CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"

AGENT_NAMES = [
    "bull_analyst",
    "bear_analyst",
    "technical",
    "fundamental",
    "macro_sentiment",
    "chief_officer",
    "risk_guardian",
]

# 案F (Hybrid) 用: 自動で動かす5アナリスト。Chief/Risk は Copilot Chat 側で人間 (Opus) が演じる
ANALYSTS = [
    "bull_analyst",
    "bear_analyst",
    "technical",
    "fundamental",
    "macro_sentiment",
]


@dataclass
class AgentReport:
    name: str
    content: str
    model_used: Optional[str] = None
    error: Optional[str] = None
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None


@dataclass
class MeetingResult:
    ticker: str
    timestamp: datetime
    horizon_days: int
    reports: list[AgentReport] = field(default_factory=list)
    final_decision: Optional[str] = None  # "BUY" / "HOLD" / "WAIT" / "VETO" / "CONDITIONAL"
    veto_reasons: list[str] = field(default_factory=list)
    market_data_summary: Optional[str] = None
    factor_summary: Optional[str] = None
    warnings: list[str] = field(default_factory=list)
    news_summary: Optional[str] = None        # News Collector が整理した Markdown
    news_raw_count: int = 0                   # 取得した生ニュース件数
    regime_summary: Optional[str] = None      # 市場レジーム要約 (改善案E)
    regime_label: Optional[str] = None        # RISK_ON / NEUTRAL / RISK_OFF
    edinet_summary: Optional[str] = None      # EDINET 有報/半期報 主要数値
    chief_decision: Optional[str] = None      # Chief Officer の JSON decision
    chief_confidence: Optional[int] = None
    risk_decision: Optional[str] = None       # Risk Guardian の JSON decision
    risk_confidence: Optional[int] = None
    hidden_gem_score: Optional[int] = None    # 0-100 スコア (期待値高×市場未反応)
    hidden_gem_label: Optional[str] = None
    rounds: list[dict] = field(default_factory=list)  # 対話ラウンド結果


# ---- プロンプト/データ ----------------------------------------------------

def load_prompt(agent_name: str) -> str:
    common = (PROMPT_DIR / "_common_preamble.md").read_text(encoding="utf-8")
    individual = (PROMPT_DIR / f"{agent_name}.md").read_text(encoding="utf-8")
    return f"{common}\n\n---\n\n{individual}"


def list_available_agents() -> list[str]:
    return [
        p.stem for p in PROMPT_DIR.glob("*.md")
        if not p.stem.startswith("_")
    ]


def load_risk_limits() -> dict:
    return json.loads((CONFIG_DIR / "risk_limits.json").read_text(encoding="utf-8"))


def build_market_brief(ticker: str) -> str:
    """テクニカル指標サマリを生成（取得失敗時はその旨を明記）"""
    r = fetch_ohlcv(ticker, period="1y")
    if not r.success or r.indicators is None:
        return f"⚠️ 市場データ取得失敗: {r.error}"
    return format_indicators(r.indicators)


def build_market_brief_with_indicators(ticker: str) -> tuple[str, Optional[Any]]:
    """市場ブリーフと指標オブジェクトを同時に返す。指標が無い時は (..., None)。"""
    r = fetch_ohlcv(ticker, period="1y")
    if not r.success or r.indicators is None:
        return (f"⚠️ 市場データ取得失敗: {r.error}", None)
    return (format_indicators(r.indicators), r.indicators)


# ---- ファクター情報の補強 (改善1+3: 決算日 + Watchlist データ注入) -------

def _load_watchlist_index() -> dict[str, dict]:
    """config/watchlist.json から ticker -> raw factor dict のマップを作る"""
    path = CONFIG_DIR / "watchlist.json"
    if not path.exists():
        return {}
    try:
        wl = json.loads(path.read_text(encoding="utf-8"))
        return {w["ticker"]: w for w in wl.get("watchlist", []) if "ticker" in w}
    except Exception:
        return {}


def fetch_edinet_summary(
    ticker: str,
    progress: Optional[Callable[[str], None]] = None,
) -> Optional[str]:
    """EDINET の直近有報/半期報から主要数値サマリを取得。

    取得失敗・APIキー未設定・該当書類なし → None を返す (致命的エラーは起こさない)。
    日本株 (xxxx.T) のみ対象。
    EDINET で取れなかった場合、TDNet の決算関連タイトルをフォールバック表示する。
    """
    log = progress or (lambda _m: None)
    if not ticker.upper().endswith(".T"):
        return None
    try:
        report = get_latest_financial_report(ticker)
    except EdinetAuthError as e:
        log(f"  ⚠️  EDINET スキップ: {e}")
        return _tdnet_earnings_fallback(ticker, log)
    except Exception as e:
        log(f"  ⚠️  EDINET 取得失敗: {e}")
        return _tdnet_earnings_fallback(ticker, log)
    if report is None:
        log("  → EDINET: 直近400日に該当書類なし → TDNet フォールバック試行")
        return _tdnet_earnings_fallback(ticker, log)
    summary = format_report_summary(report)
    log(f"  → EDINET: {report.doc_type_code} / {report.period_end} 取得 ({report.accounting_standard})")
    return summary


# 決算/業績関連を示すキーワード (TDNet 開示タイトル照合用)
_EARNINGS_KEYWORDS = (
    "決算短信", "業績予想", "業績修正", "四半期報告", "通期業績",
    "中間決算", "半期決算", "決算発表", "決算説明",
    "配当予想", "中間配当", "期末配当",
)


def _tdnet_earnings_fallback(
    ticker: str, log: Callable[[str], None]
) -> Optional[str]:
    """EDINET 取れない時、TDNet 過去120日から決算関連の開示タイトルを抽出。"""
    try:
        items = fetch_disclosures_for_ticker(ticker, days_back=120)
    except Exception as e:
        log(f"  ⚠️  TDNet フォールバック失敗: {e}")
        return None
    matched = [
        it for it in items
        if any(kw in it.title for kw in _EARNINGS_KEYWORDS)
    ][:8]
    if not matched:
        log("  → TDNet フォールバック: 決算関連開示なし")
        return None
    log(f"  → TDNet フォールバック: {len(matched)}件の決算関連開示を取得")
    lines = [
        "## EDINET 数値取得失敗 → TDNet 決算関連開示 (タイトルのみ)",
        "",
        "_EDINET から数値抽出できませんでした。代わりに TDNet で決算関連の開示タイトルを表示します。"
        " 数値は不明ですが、最近どのような業績/予想イベントがあったかを参考にしてください。_",
        "",
    ]
    for it in matched:
        lines.append(f"- [{it.date}] {it.title}")
    return "\n".join(lines)


def fetch_analyst_actions_summary(
    ticker: str,
    days: int = 60,
    progress: Optional[Callable[[str], None]] = None,
) -> tuple[str, list[str]]:
    """アナリスト格付け変動サマリと警告リストを返す (米株のみ機能、日本株は空)。"""
    log = progress or (lambda _m: None)
    try:
        from data.analyst_actions import fetch_analyst_actions, format_analyst_actions
        items = fetch_analyst_actions(ticker, days=days)
    except Exception as e:
        log(f"  ⚠️  アナリスト格付け取得失敗: {e}")
        return "", []
    md, warns = format_analyst_actions(items)
    if items:
        log(f"  → アナリスト格付け変動: {len(items)}件 (直近{days}日)")
    return md, warns


def fetch_ticker_factors(ticker: str) -> dict[str, Any]:
    """Watchlist にあれば優先利用、無ければ yfinance で再取得。
    Returns dict with: name, market, per, roe, div_yield, market_cap,
                       avg_dollar_volume, momentum_3m, volatility_60d,
                       next_earnings_days, source ('watchlist'|'yfinance'|'partial'),
                       target_mean_price, target_high_price, target_low_price,
                       num_analysts, recommendation_mean, recommendation_key,
                       avg_surprise_pct, surprise_beat_count, earnings_surprise_history
    """
    idx = _load_watchlist_index()
    out: dict[str, Any] = {"ticker": ticker, "source": "none"}

    # アナリストコンセンサス + サプライズは常に yfinance で取得 (watchlist には含まれない)
    consensus_row = None

    if ticker in idx:
        w = idx[ticker]
        raw = w.get("raw") or {}
        out.update({
            "name": w.get("name"),
            "market": w.get("market"),
            "last_close": raw.get("last_close"),
            "per": raw.get("per"),
            "roe": raw.get("roe"),
            "div_yield": raw.get("div_yield"),
            "market_cap": raw.get("market_cap"),
            "avg_dollar_volume": raw.get("avg_dollar_volume"),
            "momentum_3m": raw.get("momentum_3m"),
            "volatility_60d": raw.get("volatility_60d"),
            "next_earnings_days": raw.get("next_earnings_days"),
            "source": "watchlist",
        })
        # 決算日 + コンセンサス + サプライズを yfinance で補完
        consensus_row = fetch_factor_row(ticker, w.get("name", ticker), w.get("market", "JP"))
        if out.get("next_earnings_days") is None and consensus_row.next_earnings_days is not None:
            out["next_earnings_days"] = consensus_row.next_earnings_days
            out["source"] = "watchlist+earnings"
    else:
        consensus_row = fetch_factor_row(ticker, ticker, "JP" if ticker.endswith(".T") else "US")
        out.update({
            "name": consensus_row.name,
            "market": consensus_row.market,
            "last_close": consensus_row.last_close,
            "per": consensus_row.per,
            "roe": consensus_row.roe,
            "div_yield": consensus_row.div_yield,
            "market_cap": consensus_row.market_cap,
            "avg_dollar_volume": consensus_row.avg_dollar_volume,
            "momentum_3m": consensus_row.momentum_3m,
            "volatility_60d": consensus_row.volatility_60d,
            "next_earnings_days": consensus_row.next_earnings_days,
            "source": "yfinance",
        })

    # コンセンサス + サプライズ を共通で乗せる
    if consensus_row is not None:
        out.update({
            "target_mean_price": consensus_row.target_mean_price,
            "target_high_price": consensus_row.target_high_price,
            "target_low_price": consensus_row.target_low_price,
            "num_analysts": consensus_row.num_analysts,
            "recommendation_mean": consensus_row.recommendation_mean,
            "recommendation_key": consensus_row.recommendation_key,
            "avg_surprise_pct": consensus_row.avg_surprise_pct,
            "surprise_beat_count": consensus_row.surprise_beat_count,
            "earnings_surprise_history": consensus_row.earnings_surprise_history,
            "forward_pe": consensus_row.forward_pe,
        })
        # last_close (アップサイド計算用)
        if out.get("last_close") is None and consensus_row.last_close is not None:
            out["last_close"] = consensus_row.last_close

    # 信用倍率 (日本株のみ、meeting 段階で個別取得)
    if ticker.endswith(".T"):
        try:
            from data.margin_ratio import fetch_margin_ratio
            md = fetch_margin_ratio(ticker)
            if md.margin_ratio is not None:
                out["margin_ratio"] = md.margin_ratio
        except Exception:
            pass

    return out


def _format_jpy(v) -> str:
    if v is None:
        return "N/A"
    try:
        v = float(v)
        if v >= 1e12:
            return f"¥{v/1e12:.2f}兆"
        if v >= 1e8:
            return f"¥{v/1e8:.0f}億"
        return f"¥{v:,.0f}"
    except Exception:
        return "N/A"


def _format_pct(v) -> str:
    if v is None:
        return "N/A"
    try:
        return f"{float(v):.2f}%"
    except Exception:
        return "N/A"


def _fetch_tdnet_forecast(
    ticker: str,
    progress: Optional[Callable[[str], None]] = None,
) -> Optional[str]:
    """TDNet から直近120日の業績予想・修正・決算短信を取得し、来期見通しのヒントを抽出する。
    PDFパースは行わず、タイトルとキーワードで軽量に判定。"""
    log = progress or (lambda _m: None)
    try:
        from data.tdnet import fetch_disclosures_for_ticker
    except ImportError:
        return None

    items = fetch_disclosures_for_ticker(ticker, days_back=120)
    if not items:
        return None

    # 業績予想関連のキーワード
    FORECAST_KW = [
        "業績予想", "通期業績予想", "業績見通し", "連結業績予想",
        "業績予想の修正", "上方修正", "下方修正",
        "配当予想", "増配", "減配", "復配",
        "中期経営計画", "経営計画",
    ]
    # 決算短信（来期予想が含まれる）
    TANSHIN_KW = ["決算短信", "四半期決算短信"]

    forecast_items = []
    tanshin_items = []

    for it in items:
        title = it.title
        if any(kw in title for kw in FORECAST_KW):
            forecast_items.append(it)
        elif any(kw in title for kw in TANSHIN_KW):
            tanshin_items.append(it)

    if not forecast_items and not tanshin_items:
        return None

    lines = ["### TDNet 業績予想・決算短信 (直近120日)"]

    if forecast_items:
        lines.append("\n**業績予想・修正:**")
        for it in forecast_items[:10]:
            lines.append(f"- [{it.date}] {it.title}")

    if tanshin_items:
        lines.append("\n**決算短信 (来期予想含む可能性):**")
        for it in tanshin_items[:5]:
            lines.append(f"- [{it.date}] {it.title}")

    # 簡易判定: タイトルに増益/減益等があるか
    all_titles = " ".join(it.title for it in forecast_items + tanshin_items)
    signals = []
    if "上方修正" in all_titles:
        signals.append("📈 上方修正あり")
    if "下方修正" in all_titles:
        signals.append("📉 下方修正あり")
    if "増配" in all_titles:
        signals.append("💰 増配")
    if "減配" in all_titles:
        signals.append("⚠️ 減配")
    if "増益" in all_titles:
        signals.append("📈 増益")
    if "減益" in all_titles:
        signals.append("📉 減益")
    if "赤字" in all_titles or "損失" in all_titles:
        signals.append("🚫 赤字/損失")

    if signals:
        lines.append(f"\n**シグナル**: {' / '.join(signals)}")

    count = len(forecast_items) + len(tanshin_items)
    log(f"  → TDNet 業績予想: {count}件")
    return "\n".join(lines)


def format_factor_summary(
    factors: dict[str, Any],
    indicators: Optional[Any] = None,
) -> tuple[str, list[str]]:
    """ファクターサマリ Markdown と警告リストを返す"""
    warnings: list[str] = []
    eday = factors.get("next_earnings_days")
    earnings_line = "N/A"
    if eday is not None:
        try:
            d = int(eday)
            if 0 <= d < 14:
                earnings_line = f"⚠️ **{d}日後** ← 14日以内 (VETO 候補)"
                warnings.append(f"次回決算まで {d} 日（14日ルール抵触）")
            elif d < 0:
                earnings_line = f"{abs(d)}日前に発表済み"
            else:
                earnings_line = f"{d}日後"
        except Exception:
            pass

    per = factors.get("per")
    roe = factors.get("roe")
    div = factors.get("div_yield")
    mcap = factors.get("market_cap")
    mom3m = factors.get("momentum_3m")
    vol60 = factors.get("volatility_60d")
    name = factors.get("name") or "(銘柄名不明)"
    last = factors.get("last_close")

    # 異常データ検知 (yfinance のデータエラーを Bull が無批判に引用するのを防ぐ)
    # 配当利回り > 15%: 通常ありえない (REIT/特殊銘柄を除く)、計算エラーの可能性大
    if isinstance(div, (int, float)) and div > 15:
        warnings.append(
            f"⚠️ データ異常疑い: 配当利回り {div:.2f}% は通常ありえない値 "
            f"(yfinanceの計算エラー可能性)。鵜呑みにしないこと"
        )
    # PER < 0: 赤字企業を示すが、極端な負値はデータエラー疑い
    if isinstance(per, (int, float)) and per < 0:
        warnings.append(
            f"⚠️ PER がマイナス ({per:.2f}倍) → 赤字企業。バリュエーション不能"
        )
    # PER 0-1: yfinance のデータエラー（株式分割・特別利益等で異常値）
    if isinstance(per, (int, float)) and 0 < per < 1:
        warnings.append(
            f"⚠️ データ異常疑い: PER {per:.4f}倍 は通常ありえない値 "
            f"(yfinanceの計算エラー可能性大)。バリュエーション指標として使用不可"
        )
    # PER > 200: 計算上ありえるが、ほぼ間違いなく業績一時的悪化等、要確認
    if isinstance(per, (int, float)) and per > 200:
        warnings.append(
            f"⚠️ PER 異常高 ({per:.0f}倍) → 一時的損失/特別損益の可能性。data 信頼性低"
        )
    # ROE > 100% or ROE < -100%: 通常ありえない
    if isinstance(roe, (int, float)) and (roe > 100 or roe < -100):
        warnings.append(
            f"⚠️ データ異常疑い: ROE {roe:.2f}% は異常値 (yfinance計算エラー可能性)"
        )
    # 60日ボラ > 80% (年率): 投機的水準、必ず警戒
    if isinstance(vol60, (int, float)) and vol60 > 80:
        warnings.append(
            f"⚠️ ボラティリティ過大 ({vol60:.1f}% 年率) → 投機的水準、損切り幅大の覚悟"
        )

    # アナリストコンセンサス
    tmp = factors.get("target_mean_price")
    thp = factors.get("target_high_price")
    tlp = factors.get("target_low_price")
    n_an = factors.get("num_analysts")
    rec_mean = factors.get("recommendation_mean")
    rec_key = factors.get("recommendation_key")

    # forwardPE 来期減益警告
    forward_pe = factors.get("forward_pe")
    if isinstance(forward_pe, (int, float)) and isinstance(per, (int, float)) and per > 0:
        if forward_pe > per * 1.3:
            warnings.append(
                f"⚠️ forwardPE ({forward_pe:.1f}) > trailingPE ({per:.1f}) × 1.3 "
                f"→ 来期 約{((forward_pe/per - 1)*100):.0f}%減益予想。会社ガイダンス要確認"
            )

    # サプライズ
    avg_sup = factors.get("avg_surprise_pct")
    beat_count = factors.get("surprise_beat_count")
    hist = factors.get("earnings_surprise_history") or []

    fixed_lines = [
        f"**銘柄**: {name}",
        f"**次回決算まで**: {earnings_line}",
        "",
        "### ファンダメンタル指標",
        "| 指標 | 値 |",
        "|---|---|",
    ]
    # PER: 異常値 (< 0, 0-1, > 200) はデータエラーとして非表示
    if isinstance(per, (int, float)) and not (per < 0 or (0 < per < 1) or per > 200):
        fixed_lines.append(f"| PER | {per:.2f}倍 |")
    elif isinstance(per, (int, float)):
        fixed_lines.append("| PER | ⚠️ データ異常により非表示 (yfinance計算エラー) |")
    else:
        fixed_lines.append("| PER | N/A |")
    if isinstance(forward_pe, (int, float)) and forward_pe > 0:
        fixed_lines.append(f"| forwardPE (来期予想) | {forward_pe:.2f}倍 |")
    fixed_lines.append(f"| ROE | {_format_pct(roe)} |")
    # 配当利回り: 15%超はデータエラーとして非表示 (Bull が引用するのを防ぐ)
    if isinstance(div, (int, float)) and div > 15:
        fixed_lines.append("| 配当利回り | ⚠️ データ異常により非表示 (yfinance計算エラー) |")
    else:
        fixed_lines.append(f"| 配当利回り | {_format_pct(div)} |")
    fixed_lines.extend([
        f"| 時価総額 | {_format_jpy(mcap)} |",
        f"| 3ヶ月リターン | {_format_pct(mom3m)} |",
        f"| 60日ボラ(年率) | {_format_pct(vol60)} |",
    ])

    # アナリストコンセンサスセクション (情報があれば)
    if tmp is not None and last is not None and last > 0:
        upside = (tmp / last - 1) * 100
        fixed_lines.extend([
            "",
            "### アナリストコンセンサス",
            "| 指標 | 値 |",
            "|---|---|",
            f"| 目標株価平均 | {tmp:,.0f} ({upside:+.1f}% アップサイド) |",
        ])
        if thp is not None and tlp is not None:
            fixed_lines.append(f"| 目標株価レンジ | {tlp:,.0f} 〜 {thp:,.0f} |")
        if n_an is not None:
            fixed_lines.append(f"| アナリスト数 | {n_an}名 |")
        if rec_mean is not None:
            label = rec_key.upper() if rec_key else ""
            fixed_lines.append(f"| 推奨度平均 | {rec_mean:.2f} (1=Strong Buy, 5=Strong Sell) {label} |")
        if upside < -5:
            warnings.append(f"アナリスト目標株価より +{upside:.1f}% (上値余地マイナス)")
        elif upside > 30:
            warnings.append(f"アナリスト目標株価まで +{upside:.1f}% (大幅上昇期待)")

    # 過去サプライズ履歴
    if hist:
        fixed_lines.extend([
            "",
            "### 過去決算サプライズ履歴 (直近4Q)",
            "| 四半期 | EPS実績 | EPS予想 | サプライズ% |",
            "|---|---|---|---|",
        ])
        for h in hist:
            q = str(h.get("quarter", ""))[:10]
            ea = h.get("eps_actual")
            ee = h.get("eps_estimate")
            sp = h.get("surprise_pct")
            ea_str = f"{ea:.2f}" if isinstance(ea, (int, float)) else "N/A"
            ee_str = f"{ee:.2f}" if isinstance(ee, (int, float)) else "N/A"
            sp_str = f"{sp:+.1f}%" if isinstance(sp, (int, float)) else "N/A"
            fixed_lines.append(f"| {q} | {ea_str} | {ee_str} | {sp_str} |")
        if avg_sup is not None and beat_count is not None:
            fixed_lines.append(
                f"| **平均** | - | - | **{avg_sup:+.1f}%** (4Qで{beat_count}回 beat) |"
            )
            if beat_count >= 3 and avg_sup > 5:
                warnings.append(f"過去4Qで{beat_count}回 beat (平均 {avg_sup:+.1f}%) → 業績上振れ傾向")
            elif beat_count <= 1 and avg_sup is not None and avg_sup < -3:
                warnings.append(f"過去4Qで beat わずか{beat_count}回 (平均 {avg_sup:+.1f}%) → 業績下振れ傾向")

    # 信用倍率 (日本株のみ)
    mr = factors.get("margin_ratio")
    if mr is not None:
        mr_label = "正常"
        if mr > 50:
            mr_label = "🚫 **極端に高い** (戻り売り圧力甚大)"
            warnings.append(f"信用倍率 {mr:.1f}倍 → 買い残過大、戻り売り圧力に警戒")
        elif mr > 20:
            mr_label = "⚠️ **高い** (戻り売り圧力あり)"
            warnings.append(f"信用倍率 {mr:.1f}倍 → やや買い残多い")
        elif mr > 5:
            mr_label = "やや高め"
        elif mr < 1:
            mr_label = "売り残優位 (踏み上げ材料)"
        fixed_lines.extend([
            "",
            "### 信用倍率",
            f"- 信用倍率: **{mr:.2f}倍** ({mr_label})",
        ])

    fixed_lines.append(f"\n_(データ出所: {factors.get('source','none')})_")

    # Hidden Gem スコア (期待値高 × 市場未反応の度合い)
    try:
        from data.hidden_gem import calculate_hidden_gem_score, format_hidden_gem
        score = calculate_hidden_gem_score(factors, indicators)
        fixed_lines.append(format_hidden_gem(score))
        # スコア >= 60 で注目バーゲン候補として警告(ポジティブ)に追加
        if score.total >= 60:
            warnings.append(
                f"💎 Hidden Gem スコア {score.total}/100 ({score.label}) — "
                f"市場が気づいてない可能性、要精査"
            )
    except Exception as e:
        fixed_lines.append(f"\n_(Hidden Gem スコア計算失敗: {e})_")

    return "\n".join(fixed_lines), warnings


# ---- 改善2: 現在日付 + マクロ事実の注入 -----------------------------------

def _build_risk_summary(reports: list, analyst_names: list[str]) -> str:
    """アナリスト出力を Risk Guardian 用に圧縮。各アナリストの decision/confidence/理由だけ抽出。"""
    lines = ["| アナリスト | 判定 | 自信度 | 主な理由 |", "|---|---|---|---|"]
    for r in reports:
        if r.name not in analyst_names:
            continue
        j = parse_agent_json(r.content)
        if j:
            dec = j.get("decision", "?")
            conf = j.get("confidence", "?")
            reasons = j.get("key_reasons", [])
            reason_str = "; ".join(str(x)[:40] for x in reasons[:2]) if reasons else "-"
            lines.append(f"| {r.name} | {dec} | {conf}% | {reason_str} |")
        else:
            lines.append(f"| {r.name} | (JSON解析失敗) | - | - |")
    return "\n".join(lines)


def _extract_chief_conclusion(chief_text: str) -> str:
    """Chief Officer の出力から結論部分（推奨/投資額/損切り/利確/JSON）だけ抽出。"""
    if not chief_text:
        return "(Chief 出力なし)"
    lines = chief_text.splitlines()
    keep: list[str] = []
    in_json = False
    for line in lines:
        # 結論に関わる行だけ抜く
        if any(kw in line for kw in [
            "最終推奨", "推奨投資額", "損切り", "利確", "期待値", "自信度",
            "一致点", "対立点", "Risk Guardian", "最悪シナリオ",
        ]):
            keep.append(line)
        elif "```json" in line or in_json:
            keep.append(line)
            if "```json" in line:
                in_json = True
            elif "```" in line and in_json:
                in_json = False
    # 最大500文字に制限
    result = "\n".join(keep)
    if len(result) > 500:
        result = result[:500] + "\n... (省略)"
    return result if result.strip() else chief_text[:400]


def build_macro_context() -> str:
    """LLM の学習データが古い場合に備え、現在日付と直近の重要マクロ事実を注入"""
    today = datetime.now().strftime("%Y-%m-%d")
    return f"""## 現在日付・直近マクロ前提（必読）

- **本日: {today}**
- LLM の学習データは古い可能性が高い。**自分の知識で「日銀は緩和的」「FRB はゼロ金利」等を断定しないこと**。
- 不明な場合は「未確認」と書く。
- 直近の重要マクロ事実（参考、確定情報ではないので断定根拠としない）:
  - 日銀: 2024年3月にマイナス金利政策を解除済み（その後の利上げペースは要最新確認）
  - FRB: 2022〜2023年に急速利上げ後、2024年から段階的利下げ局面（最新政策金利は要確認）
  - 為替: USD/JPY は近年 140〜160 レンジで推移
  - 日経平均: 2024年に史上最高値を更新済み

これらの事実を踏まえ、**「現在の」マクロ環境について書いてください**。
"""


# ---- LLM 呼び出し ---------------------------------------------------------

def _build_user_prompt(
    ticker: str,
    horizon_days: int,
    market_brief: str,
    risk_limits: dict,
    factor_summary: str = "",
    warnings: Optional[list[str]] = None,
    news_summary: str = "",
    regime_summary: str = "",
    extra_context: str = "",
    agent_name: Optional[str] = None,
) -> str:
    warn_block = ""
    if warnings:
        bullets = "\n".join(f"- {w}" for w in warnings)
        warn_block = f"\n## ⚠️ 警告（自動検出）\n\n{bullets}\n"

    factor_block = ""
    if factor_summary:
        factor_block = f"\n## 銘柄サマリ・ファンダメンタル参考値\n\n{factor_summary}\n"

    regime_block = ""
    if regime_summary:
        regime_block = f"\n## 市場レジーム（自動取得）\n\n{regime_summary}\n"

    news_block = ""
    if news_summary:
        news_block = f"\n## 直近ニュース（News Collector 整理済み）\n\n{news_summary}\n"

    macro_block = ""
    if agent_name == "macro_sentiment":
        macro_block = "\n" + build_macro_context() + "\n"

    return f"""# 合議対象

- 銘柄: **{ticker}**
- 想定保有期間: **{horizon_days}日**
- 元本: ¥{risk_limits['initial_capital_jpy']:,}
- 絶対防衛ライン: ¥{risk_limits['absolute_floor_jpy']:,}
- 1トレード最大配分: {risk_limits['max_position_per_trade_pct']}%
- 1トレード許容損失: {risk_limits['max_loss_per_trade_pct']}%
{warn_block}{factor_block}{regime_block}
## 市場データ（自動取得・テクニカル）

```
{market_brief}
```
{news_block}{macro_block}
{extra_context}

---

上記を踏まえ、あなたの担当パートのレポートを **指定フォーマット通り Markdown で** 出力してください。
データが無い項目は推測せず「N/A」または「未確認」と書いてください。

## 必須: レポートの最後に、以下の形式の JSON ブロックを必ず1つだけ追加してください

```json
{{
  "decision": "BUY|HOLD|WAIT|APPROVE|CONDITIONAL|VETO",
  "confidence": 0-100の数値,
  "key_reasons": ["理由1", "理由2", "理由3"],
  "veto_reasons": []
}}
```

- 各役職の意味:
  - Bull/Bear/Technical/Fundamental/Macro: BUY/HOLD/WAIT のいずれか
  - Chief Officer: APPROVE/CONDITIONAL/WAIT のいずれか
  - Risk Guardian: APPROVE/CONDITIONAL/VETO のいずれか
- veto_reasons は VETO/CONDITIONAL の場合のみ埋める（最大5項目）
- key_reasons は判断の根拠を簡潔に3〜5項目
"""


def call_agent(
    agent_name: str,
    user_prompt: str,
    model: Optional[str] = None,
    progress: Optional[Callable[[str], None]] = None,
) -> AgentReport:
    log = progress or (lambda _m: None)
    system = load_prompt(agent_name)
    log(f"  → [{agent_name}] LLM呼び出し中...")
    res = complete(
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user_prompt},
        ],
        model=model,
        agent=agent_name,
    )
    if not res.success:
        log(f"    [FAIL] {res.error}")
        return AgentReport(
            name=agent_name, content=f"[ERROR] LLM呼び出し失敗: {res.error}",
            model_used=res.model_used, error=res.error,
        )
    log(f"    [OK]   {res.model_used} ({res.completion_tokens or '?'}tok)")
    # deepseek-r1 等の推論モデルは <think>...</think> を出力する → 議事録から除去
    content = res.text
    if content and "<think>" in content:
        content = re.sub(r"<think>.*?</think>\s*", "", content, flags=re.DOTALL)
    return AgentReport(
        name=agent_name, content=content, model_used=res.model_used,
        prompt_tokens=res.prompt_tokens, completion_tokens=res.completion_tokens,
    )


def call_agents_parallel(
    agent_names: list[str],
    user_prompt: str | dict[str, str],
    model: Optional[str] = None,
    max_workers: int = 5,
    progress: Optional[Callable[[str], None]] = None,
) -> list[AgentReport]:
    """複数エージェントを並列呼び出し。順序は agent_names と一致。
    user_prompt が dict なら agent_name 別の prompt として扱う。
    """
    from concurrent.futures import ThreadPoolExecutor

    log = progress or (lambda _m: None)
    log(f"  → 並列呼び出し: {len(agent_names)}エージェント (max_workers={max_workers})")
    results: list[Optional[AgentReport]] = [None] * len(agent_names)

    def _task(idx_name):
        idx, name = idx_name
        prompt = user_prompt[name] if isinstance(user_prompt, dict) else user_prompt
        results[idx] = call_agent(name, prompt, model=model, progress=log)

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        list(ex.map(_task, list(enumerate(agent_names))))

    return [r for r in results if r is not None]


def _extract_analyst_section(news_summary: str, agent_name: str) -> str:
    """News Collector の出力から、特定 Analyst 向けセクションだけ抜粋して短くする。
    全文より約 60-70% トークン削減。"""
    if not news_summary:
        return ""

    label_map = {
        "bull_analyst": "Bull が見るべき材料",
        "bear_analyst": "Bear が見るべき材料",
        "technical": "Technical (短期需給) が見るべき材料",
        "fundamental": "Fundamental が見るべき材料",
        "macro_sentiment": "Macro が見るべき材料",
    }
    label = label_map.get(agent_name)

    # ヘッダ + 重要ニュース TOP は全員に渡す (ニュース全体把握のため)
    lines = news_summary.splitlines()
    out: list[str] = []
    in_top = False
    in_self_section = False
    in_other_section = False

    for line in lines:
        # ヘッダ部分 (「News Collector レポート」「全体センチメント」など最初の数行)
        if line.startswith("## 📰") or line.startswith("**取得期間") or line.startswith("**全体センチメント"):
            out.append(line)
            continue

        # 重要ニュース TOP セクション (### で始まる「重要ニュース TOP」)
        if line.startswith("### 重要ニュース"):
            in_top = True
            in_self_section = False
            in_other_section = False
            out.append(line)
            continue

        # アナリスト別重要ポイント セクションの開始
        if line.startswith("### アナリスト別の重要ポイント"):
            in_top = False
            in_self_section = False
            in_other_section = False
            out.append(line)
            continue

        # 「Bull が見るべき材料」のような行
        if line.lstrip().startswith("- **") and "見るべき材料" in line:
            if label and label in line:
                in_self_section = True
                in_other_section = False
                out.append(line)
            else:
                in_self_section = False
                in_other_section = True
            continue

        # 除外したノイズ / データ品質メモは含めない (短縮)
        if line.startswith("### 除外したノイズ") or line.startswith("### データ品質"):
            in_top = False
            in_self_section = False
            in_other_section = True
            continue

        # 通常行
        if in_other_section:
            continue
        if in_top or in_self_section:
            out.append(line)
            continue
        # それ以外 (TOP終わり〜分類前) は含める (短い)
        if not in_other_section:
            out.append(line)

    result = "\n".join(out).strip()
    return result if result else news_summary  # 抽出失敗時はフルバック


def build_per_agent_prompts(
    ticker: str,
    horizon_days: int,
    market_brief: str,
    risk_limits: dict,
    factor_summary: str,
    warnings: list[str],
    agent_names: list[str],
    news_summary: str = "",
    regime_summary: str = "",
    split_news_per_agent: bool = True,
) -> dict[str, str]:
    """各エージェント用にカスタマイズされた user_prompt を作る。
    split_news_per_agent=True なら News Collector 出力を Analyst 別に短縮 (案③)。
    Bear には News Collector の全体センチメント判定を太字で注入 (ハルシネーション防止)。
    """
    # News Collector の全体センチメントを抽出
    news_sentiment = _extract_news_sentiment(news_summary)

    out: dict[str, str] = {}
    for a in agent_names:
        if news_summary and split_news_per_agent:
            agent_news = _extract_analyst_section(news_summary, a)
        else:
            agent_news = news_summary

        extra = ""
        if a == "bear_analyst" and news_sentiment:
            extra = (
                f"\n## ⚠️ News Collector のセンチメント判定（変更禁止）\n\n"
                f"News Collector が判定した全体センチメントは **「{news_sentiment}」** です。\n"
                f"この判定を覆して「ネガティブ優勢」「弱気優勢」等と書くことは **禁止** です。\n"
                f"ネガティブ材料がニュースに少ない場合は、正直に「直近ニュースにネガティブ材料は乏しい」と書いてください。\n"
            )

        out[a] = _build_user_prompt(
            ticker, horizon_days, market_brief, risk_limits,
            factor_summary=factor_summary,
            warnings=warnings,
            news_summary=agent_news,
            regime_summary=regime_summary,
            agent_name=a,
            extra_context=extra,
        )
    return out


def _extract_news_sentiment(news_summary: str) -> Optional[str]:
    """News Collector の出力から '全体センチメント: XXX' を抽出"""
    if not news_summary:
        return None
    import re
    m = re.search(r'全体センチメント\**[：:]\s*\**([^\n*]+)', news_summary)
    if m:
        return m.group(1).strip()
    return None


def run_news_collector(
    ticker: str,
    model: Optional[str] = None,
    max_news: int = 10,
    use_cache: bool = True,
    progress: Optional[Callable[[str], None]] = None,
    skip_yfinance_news: bool = False,
    skip_tdnet: bool = False,
    skip_jp_news: bool = False,
    company_name: Optional[str] = None,
) -> tuple[Optional[AgentReport], list]:
    """News Collector エージェントを呼び、整理されたニュースサマリを返す。
    Returns: (AgentReport or None if no news, raw_news_items)
    ソース: yfinance ニュース (英語) + TDNet 公式開示 + Google News RSS (日本語)
    """
    log = progress or (lambda _m: None)
    log(f"  → [news_collector] ニュース取得 (cache={use_cache}, skip_yf={skip_yfinance_news}, skip_tdnet={skip_tdnet}, skip_jp={skip_jp_news})...")
    items = [] if skip_yfinance_news else fetch_news(ticker, max_items=max_news, use_cache=use_cache)
    tdnet_items = [] if skip_tdnet else fetch_disclosures_for_ticker(ticker, days_back=14)
    # 日本語ニュース (.T 銘柄のみ)
    jp_items = []
    if not skip_jp_news and ticker.upper().endswith(".T"):
        jp_items = fetch_jp_news(ticker, company_name=company_name, max_items=max_news, use_cache=use_cache)
    log(f"    yfinance: {len(items)}件 / TDNet: {len(tdnet_items)}件 / 日本語Google News: {len(jp_items)}件")

    # 株探ニュース (中小型株に強い)
    kabutan_items = []
    if not skip_jp_news and ticker.upper().endswith(".T"):
        try:
            from data.news_kabutan import fetch_kabutan_news, format_kabutan_for_collector
            kabutan_items = fetch_kabutan_news(ticker, use_cache=use_cache)
        except Exception:
            pass
    if kabutan_items:
        log(f"    株探: {len(kabutan_items)}件")

    if not items and not tdnet_items and not jp_items and not kabutan_items:
        log("    [SKIP] ニュース・開示 0件")
        return None, []

    raw_news = format_news_for_collector(items)
    raw_tdnet = format_disclosures_for_collector(tdnet_items)
    raw_jp = format_jp_news_for_collector(jp_items)
    raw_kabutan = ""
    if kabutan_items:
        from data.news_kabutan import format_kabutan_for_collector
        raw_kabutan = format_kabutan_for_collector(kabutan_items)
    user_prompt = (
        f"# ニュース整理対象\n\n"
        f"- 銘柄: **{ticker}**\n"
        f"- yfinance ニュース: {len(items)}件\n"
        f"- TDNet 公式開示: {len(tdnet_items)}件\n"
        f"- 日本語ニュース (Google News RSS): {len(jp_items)}件\n"
        f"- 株探ニュース: {len(kabutan_items)}件\n\n"
        f"## TDNet 公式開示 (企業の正式発表、最優先)\n\n{raw_tdnet}\n\n"
        f"## 株探ニュース (個人投資家向け速報、決算・材料・特集に強い)\n\n{raw_kabutan}\n\n"
        f"## 日本語ニュース (日経/Yahoo Finance JP/Reuters JP 等)\n\n{raw_jp}\n\n"
        f"## yfinance ニュース (英語中心)\n\n{raw_news}\n\n"
        f"---\n\n上記を **指定フォーマット通り** に整理してください。\n"
        f"- TDNet 開示は企業の **公式一次情報** なので最優先扱い\n"
        f"- **日本語ニュースは日本株の買収・不祥事・規制・業績見直し等の重要イベントが拾える唯一のソース** — 見逃さずに重要度をチェック\n"
        f"- yfinance ニュースは関連性をよく確認、ノイズは除外\n"
        f"- 重要度 4 以上を優先的に TOP 採用\n"
        f"- **ネガティブとポジティブをバランスよく拾うこと**。ポジセンチに偏らず、下方修正・買収や不祥事も拾う"
    )
    report = call_agent("news_collector", user_prompt, model=model, progress=log)
    return report, items + list(tdnet_items) + list(jp_items) + list(kabutan_items)


# ---- 合議実行 -------------------------------------------------------------

_JSON_BLOCK_RE = re.compile(r"```json\s*(\{.*?\})\s*```", re.DOTALL)
_BARE_JSON_RE = re.compile(r"(\{[^{}]*\"decision\"[^{}]*\})", re.DOTALL)

DECISION_FALLBACK_PATTERNS = [
    (r"\b(VETO|拒否)\b", "VETO"),
    (r"\bCONDITIONAL\s*APPROVE\b|\b条件付き(承認|可)\b", "CONDITIONAL"),
    (r"\bAPPROVE\b|\b承認\b", "APPROVE"),
    (r"\bWAIT\b|\b見送り\b|\bNO[- ]GO\b", "WAIT"),
    (r"\bBUY\b|\b買い\b", "BUY"),
    (r"\bHOLD\b|\b保有\b", "HOLD"),
]


def parse_agent_json(text: str) -> Optional[dict]:
    """エージェント出力から ```json ブロックを抽出し dict 化。失敗時は None。"""
    if not text:
        return None
    m = _JSON_BLOCK_RE.search(text)
    raw = None
    if m:
        raw = m.group(1)
    else:
        m2 = _BARE_JSON_RE.search(text)
        if m2:
            raw = m2.group(1)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return None


def _fallback_decision(text: str) -> Optional[str]:
    for pat, label in DECISION_FALLBACK_PATTERNS:
        if re.search(pat, text, re.IGNORECASE):
            return label
    return None


def extract_decision(chief_text: str, risk_text: str) -> tuple[str, list[str]]:
    """Chief + Risk の JSON ブロックから最終判断を抽出。
    - Risk VETO → 最終 VETO（Risk 優先）
    - Risk APPROVE + Chief BUY → 最終 APPROVE
    - Risk APPROVE + Chief HOLD/WAIT → 最終 HOLD/WAIT（Chief を尊重）
    - Risk APPROVE + Chief CONDITIONAL → 最終 CONDITIONAL
    """
    risk_json = parse_agent_json(risk_text)
    chief_json = parse_agent_json(chief_text)

    risk_decision = str((risk_json or {}).get("decision", "")).upper()
    chief_decision = str((chief_json or {}).get("decision", "")).upper()

    veto_reasons: list[str] = []
    if risk_json:
        vr = risk_json.get("veto_reasons") or []
        if isinstance(vr, list):
            veto_reasons = [str(x) for x in vr][:5]
        if not veto_reasons:
            kr = risk_json.get("key_reasons") or []
            if isinstance(kr, list):
                veto_reasons = [str(x) for x in kr][:5]

    # Risk VETO は最優先
    if risk_decision == "VETO":
        return "VETO", veto_reasons

    # Risk APPROVE/CONDITIONAL の場合、Chief の判断を尊重
    if chief_decision in ("HOLD", "WAIT"):
        return chief_decision, veto_reasons
    if chief_decision in ("BUY", "APPROVE"):
        return "APPROVE", veto_reasons
    if chief_decision == "CONDITIONAL":
        return "CONDITIONAL", veto_reasons
    if risk_decision:
        return risk_decision, veto_reasons
    if chief_decision:
        return chief_decision, veto_reasons

    # Fallback: 本文を正規表現スキャン
    fb = _fallback_decision(risk_text) or _fallback_decision(chief_text)
    return (fb or "UNCLEAR"), veto_reasons


def run_meeting(
    ticker: str,
    horizon_days: int = 90,
    model: Optional[str] = None,
    include_dialog_round: bool = False,
    progress: Optional[Callable[[str], None]] = None,
    use_news_cache: bool = True,
    skip_news: bool = False,
    skip_yfinance_news: bool = False,
    skip_tdnet: bool = False,
    skip_jp_news: bool = False,
    use_regime_cache: bool = True,
    skip_regime: bool = False,
    skip_edinet: bool = False,
) -> MeetingResult:
    log = progress or (lambda _m: None)
    log(f"\n=== 合議開始: {ticker} (horizon={horizon_days}d) ===")

    risk_limits = load_risk_limits()
    market_brief, indicators = build_market_brief_with_indicators(ticker)
    factors = fetch_ticker_factors(ticker)
    factor_summary, warnings = format_factor_summary(factors, indicators)

    # EDINET 確定数値 (有報/半期報)
    edinet_summary = None
    if not skip_edinet:
        edinet_summary = fetch_edinet_summary(ticker, progress=log)
        if edinet_summary:
            factor_summary = factor_summary + "\n\n" + edinet_summary

    # TDNet 来期業績予想・業績修正 (日本株のみ)
    if ticker.endswith(".T"):
        try:
            forecast_text = _fetch_tdnet_forecast(ticker, progress=log)
            if forecast_text:
                factor_summary = factor_summary + "\n\n" + forecast_text
        except Exception as e:
            log(f"  ⚠️ TDNet 来期予想取得失敗: {e}")

    # アナリスト格付け変動 (米株のみ機能)
    aa_summary, aa_warnings = fetch_analyst_actions_summary(ticker, progress=log)
    if aa_summary:
        factor_summary = factor_summary + "\n" + aa_summary
    if aa_warnings:
        warnings.extend(aa_warnings)

    # 市場レジーム判定
    regime_summary_text = ""
    regime_label = None
    if not skip_regime:
        try:
            mr = get_market_regime(use_cache=use_regime_cache)
            regime_summary_text = format_regime_summary(mr)
            regime_label = mr.regime
        except Exception:
            pass

    # News Collector
    news_report = None
    news_items: list = []
    if not skip_news:
        news_report, news_items = run_news_collector(
            ticker, model=model, use_cache=use_news_cache, progress=log,
            skip_yfinance_news=skip_yfinance_news, skip_tdnet=skip_tdnet,
            skip_jp_news=skip_jp_news,
            company_name=factors.get("name"),
        )
    news_summary_text = news_report.content if news_report and not news_report.error else ""

    # Hidden Gem スコア (Comparator/PM への受け渡し用)
    hg_score = None
    hg_label = None
    try:
        from data.hidden_gem import calculate_hidden_gem_score
        hg = calculate_hidden_gem_score(factors, indicators)
        hg_score = hg.total
        hg_label = hg.label
    except Exception:
        pass

    # Mispricing 診断 (「なぜ未反応?」の説明可能性チェック)
    try:
        from data.mispricing import diagnose_mispricing, format_mispricing_report
        mp = diagnose_mispricing(
            factors=factors,
            indicators=indicators,
            regime_label=regime_label,
            news_summary_text=news_summary_text or None,
            aa_warnings=aa_warnings,
        )
        factor_summary = factor_summary + "\n" + format_mispricing_report(mp)
        # Hidden Gem スコア調整
        if hg_score is not None and mp.score_adjustment != 0:
            hg_score = max(0, min(100, hg_score + mp.score_adjustment))
        # ネガティブ多めなら警告追加
        if len(mp.negative_signals) >= 2:
            warnings.append(
                f"⚠ 「買い」判断警戒: 診断でネガティブ材料が"
                f"{len(mp.negative_signals)}件 — {mp.negative_signals[0][:60]}"
            )
    except Exception as e:
        log(f"  ⚠️ Mispricing 診断失敗: {e}")

    result = MeetingResult(
        ticker=ticker, timestamp=datetime.now(), horizon_days=horizon_days,
        market_data_summary=market_brief,
        factor_summary=factor_summary,
        warnings=warnings,
        news_summary=news_summary_text or None,
        news_raw_count=len(news_items),
        regime_summary=regime_summary_text or None,
        regime_label=regime_label,
        edinet_summary=edinet_summary,
        hidden_gem_score=hg_score,
        hidden_gem_label=hg_label,
    )
    if news_report:
        result.reports.append(news_report)

    # Stage 1: 5アナリスト (並列、agent別 prompt)
    analysts = ANALYSTS
    per_agent = build_per_agent_prompts(
        ticker, horizon_days, market_brief, risk_limits,
        factor_summary, warnings, analysts,
        news_summary=news_summary_text,
        regime_summary=regime_summary_text,
    )
    result.reports.extend(
        call_agents_parallel(analysts, per_agent, model=model, progress=log)
    )

    # Bull 推奨度キャップ: ボラ 80%超 or モメンタム +100%超の場合、推奨度を 50 にキャップ
    vol60 = factors.get("volatility_60d")
    mom3m = factors.get("momentum_3m")
    needs_bull_cap = (isinstance(vol60, (int, float)) and vol60 > 80) or \
                     (isinstance(mom3m, (int, float)) and mom3m > 100)
    if needs_bull_cap:
        for r in result.reports:
            if r.name == "bull_analyst" and r.content:
                j = parse_agent_json(r.content)
                if j and isinstance(j.get("confidence"), (int, float)) and j["confidence"] > 50:
                    old_conf = j["confidence"]
                    # JSON 内の confidence を 50 に書き換え
                    import re
                    r.content = re.sub(
                        r'("confidence"\s*:\s*)\d+',
                        r'\g<1>50',
                        r.content, count=1,
                    )
                    # 本文中の推奨度も書き換え
                    r.content = re.sub(
                        r'(買い推奨度[^:：]*[：:]\s*)\d+',
                        r'\g<1>50',
                        r.content, count=1,
                    )
                    r.content += (
                        f"\n\n> ⚠️ **自動キャップ適用**: 元の推奨度 {old_conf} → 50 に制限 "
                        f"(ボラティリティ {vol60 or 'N/A'}% / モメンタム {mom3m or 'N/A'}% が投機的水準のため)"
                    )
                    log(f"  → [bull_analyst] 推奨度キャップ適用: {old_conf} → 50")

    # Bear 事実矛盾検出: News Collector のセンチメントと Bear の記述が矛盾していないかチェック
    news_sentiment = _extract_news_sentiment(news_summary_text)
    if news_sentiment:
        sentiment_lower = news_sentiment.lower()
        is_neutral_or_positive = any(w in sentiment_lower for w in ["中立", "材料乏しい", "強気", "ポジティブ"])
        if is_neutral_or_positive:
            for r in result.reports:
                if r.name == "bear_analyst" and r.content:
                    import re
                    # Bear が「ネガティブ優勢」「弱気優勢」等と書いていないかチェック
                    contradiction = re.search(
                        r'(ネガティブ[がはの]*優勢|弱気[がはの]*優勢|ネガティブニュース[がはの]*存在|ネガティブニュース[がはの]*多)',
                        r.content
                    )
                    if contradiction:
                        r.content += (
                            f"\n\n> ⚠️ **事実矛盾注記 (自動検出)**: Bear は「{contradiction.group()}」と記述していますが、"
                            f"News Collector の全体センチメント判定は「{news_sentiment}」です。"
                            f"Bear のこの記述は事実と矛盾している可能性があります。Chief/Risk はこの点を考慮してください。"
                        )
                        log(f"  → [bear_analyst] 事実矛盾検出: 「{contradiction.group()}」 vs News Collector「{news_sentiment}」")

    # 以降の Chief / Risk 用に汎用 user_prompt を1つ作っておく
    user_prompt = _build_user_prompt(
        ticker, horizon_days, market_brief, risk_limits,
        factor_summary=factor_summary, warnings=warnings,
        news_summary=news_summary_text,
        regime_summary=regime_summary_text,
    )

    # Optional: Bull↔Bear 対話
    if include_dialog_round:
        log("  → 対話ラウンド: Bull に Bear への反論を求める")
        bear_text = next((r.content for r in result.reports if r.name == "bear_analyst"), "")
        rebuttal_prompt = user_prompt + f"\n\n## 弱気派の意見\n\n{bear_text}\n\n上記の弱気要因に対し、データに基づき反論できる点があれば述べてください。反論できない点は『反論不可』と明記してください。"
        rebuttal = call_agent("bull_analyst", rebuttal_prompt, model=model, progress=log)
        rebuttal.name = "bull_analyst_rebuttal"
        result.reports.append(rebuttal)
        result.rounds.append({"type": "bull_rebuttal_to_bear"})

    # Stage 2: Chief 統合
    summaries = "\n\n".join([
        f"### {r.name}\n\n{r.content}" for r in result.reports
        if r.name in analysts or r.name.endswith("_rebuttal")
    ])
    chief_prompt = user_prompt + f"\n\n## アナリスト各位のレポート\n\n{summaries}\n\n上記を統合し、議長としての推奨を出してください。"
    chief = call_agent("chief_officer", chief_prompt, model=model, progress=log)
    result.reports.append(chief)

    # Stage 3: Risk Guardian 最終承認
    # deepseek-r1 は入力 4000tok 制限のため、Risk 用に圧縮版プロンプトを作る
    risk_summaries = _build_risk_summary(result.reports, analysts)
    # Chief の結論 (JSON ブロック + 損切り/利確ライン) だけ抽出
    chief_conclusion = _extract_chief_conclusion(chief.content)
    risk_base = _build_user_prompt(
        ticker, horizon_days, market_brief, risk_limits,
        factor_summary="",  # factor_summary は警告だけ渡す
        warnings=warnings,
        news_summary="",
        regime_summary=regime_summary_text[:200] if regime_summary_text else "",
    )
    risk_prompt = (
        risk_base
        + f"\n\n## アナリスト投票サマリ\n\n{risk_summaries}"
        + f"\n\n## 議長の推奨\n\n{chief_conclusion}"
        + "\n\n上記を見て、元本守護の観点から VETO すべきか、Conditional Approve か判断してください。"
    )
    risk = call_agent("risk_guardian", risk_prompt, model=model, progress=log)
    result.reports.append(risk)

    decision, veto_reasons = extract_decision(chief.content, risk.content)
    result.final_decision = decision
    result.veto_reasons = veto_reasons

    # Chief / Risk の decision/confidence を直接格納 (バックテスト・分析用)
    cj = parse_agent_json(chief.content) or {}
    rj = parse_agent_json(risk.content) or {}
    result.chief_decision = (str(cj.get("decision")).upper() if cj.get("decision") else None)
    result.risk_decision = (str(rj.get("decision")).upper() if rj.get("decision") else None)
    try:
        if cj.get("confidence") is not None:
            result.chief_confidence = int(cj.get("confidence"))
    except Exception:
        pass
    try:
        if rj.get("confidence") is not None:
            result.risk_confidence = int(rj.get("confidence"))
    except Exception:
        pass

    log(f"\n=== 最終判断: {decision} ===")
    return result


# ---- 議事録出力 -----------------------------------------------------------

def write_meeting_minutes(result: MeetingResult, suffix: str = "") -> Path:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    fname = f"{result.timestamp.strftime('%Y%m%d-%H%M')}_{result.ticker.replace('.', '_')}{suffix}.md"
    path = REPORT_DIR / fname

    lines = [
        f"# 合議議事録: {result.ticker}",
        "",
        f"- 日時: {result.timestamp.isoformat(timespec='seconds')}",
        f"- 想定保有期間: {result.horizon_days}日",
        f"- **最終判断: {result.final_decision or '未確定'}**",
        "",
    ]
    if result.veto_reasons:
        lines.append("## VETO / 条件理由")
        lines.extend(f"- {r}" for r in result.veto_reasons)
        lines.append("")
    if result.market_data_summary:
        lines.append("## 市場データ（自動取得）")
        lines.append("```")
        lines.append(result.market_data_summary)
        lines.append("```")
        lines.append("")

    # Hidden Gem スコア表示
    if result.hidden_gem_score is not None:
        lines.extend([
            f"## Hidden Gem スコア: {result.hidden_gem_score}/100 ({result.hidden_gem_label})",
            "",
        ])

    for r in result.reports:
        meta = f" _(model={r.model_used or '-'}, tok={r.completion_tokens or '-'})_"
        lines.extend([
            f"## {r.name}{meta}",
            "",
            r.content if not r.error else f"⚠️ エラー: {r.error}",
            "",
            "---",
            "",
        ])

    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# ---- 複数銘柄: Comparator + Portfolio ------------------------------------

def run_comparator(
    meetings: list[MeetingResult],
    model: Optional[str] = None,
    progress: Optional[Callable[[str], None]] = None,
) -> AgentReport:
    log = progress or (lambda _m: None)
    log(f"\n=== Comparator: {len(meetings)}銘柄を比較 ===")
    # Hidden Gem スコア比較表を冒頭に
    gem_table = ["| Ticker | 最終判断 | Hidden Gem | レジーム |",
                 "|---|---|---|---|"]
    for m in meetings:
        gem = f"{m.hidden_gem_score}/100 ({m.hidden_gem_label})" if m.hidden_gem_score is not None else "N/A"
        gem_table.append(f"| {m.ticker} | {m.final_decision} | {gem} | {m.regime_label or '-'} |")

    summaries = []
    for m in meetings:
        chief = next((r.content for r in m.reports if r.name == "chief_officer"), "")
        risk = next((r.content for r in m.reports if r.name == "risk_guardian"), "")
        gem_line = ""
        if m.hidden_gem_score is not None:
            gem_line = f"\n**Hidden Gem スコア**: {m.hidden_gem_score}/100 ({m.hidden_gem_label})\n"
        summaries.append(
            f"### {m.ticker}（最終: {m.final_decision}）{gem_line}\n"
            f"#### Chief\n{chief}\n\n#### Risk\n{risk}\n"
        )
    prompt = (
        "# 比較合議\n\n"
        "## Hidden Gem スコア比較 (期待値高 × 市場未反応の度合い、参考)\n\n"
        + "\n".join(gem_table)
        + "\n\n_※ Hidden Gem スコアは「機関投資家の期待が高いのに市場がまだ反応していない」"
        "度合いの定量指標です。スコアが高いほどバーゲン候補。ただし VETO 銘柄は除外、"
        "スコアだけで判断せず Chief/Risk の総合判断を尊重すること。_\n\n"
        "---\n\n以下、各候補銘柄の Chief と Risk Guardian の判断です。\n\n"
        + "\n\n---\n\n".join(summaries)
        + "\n\nこれらを横並びで比較し、ランク付けしてください。"
        " Hidden Gem スコアが高い銘柄は『市場未反応のチャンス』候補として注目してよいですが、"
        " Risk Guardian が VETO した銘柄はランキングから除外してください。"
    )
    return call_agent("comparator", prompt, model=model, progress=log)


def run_portfolio_manager(
    meetings: list[MeetingResult],
    comparator_report: AgentReport,
    model: Optional[str] = None,
    current_positions: Optional[str] = None,
    progress: Optional[Callable[[str], None]] = None,
) -> AgentReport:
    log = progress or (lambda _m: None)
    log("\n=== Portfolio Manager: 配分案 ===")
    risk = load_risk_limits()
    pos = current_positions or "（保有なし）"
    prompt = f"""# ポートフォリオ配分検討

## 制約
- 予算: ¥{risk['initial_capital_jpy']:,}
- 防衛ライン: ¥{risk['absolute_floor_jpy']:,}
- 同時保有上限: {risk['max_positions']}銘柄
- 1トレード最大: {risk['max_position_per_trade_pct']}%

## 現状ポジション
{pos}

## 候補銘柄の合議結果
{chr(10).join(f"- {m.ticker}: {m.final_decision}" for m in meetings)}

## Comparator のランキング
{comparator_report.content}

上記を踏まえて配分案 A/B/C を提示し、推奨を1つ選んでください。
"""
    return call_agent("portfolio_manager", prompt, model=model, progress=log)


def write_portfolio_minutes(
    meetings: list[MeetingResult],
    comparator: AgentReport,
    portfolio: AgentReport,
) -> Path:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M")
    tickers = "_".join(m.ticker.replace(".", "") for m in meetings)[:60]
    path = REPORT_DIR / f"{ts}_portfolio_{tickers}.md"
    lines = [
        f"# ポートフォリオ合議: {', '.join(m.ticker for m in meetings)}",
        "",
        f"- 日時: {ts}",
        "",
        "## 各銘柄の最終判断",
        *(f"- **{m.ticker}**: {m.final_decision}" for m in meetings),
        "",
        f"## Comparator _(model={comparator.model_used})_",
        "",
        comparator.content if not comparator.error else f"⚠️ {comparator.error}",
        "",
        f"## Portfolio Manager _(model={portfolio.model_used})_",
        "",
        portfolio.content if not portfolio.error else f"⚠️ {portfolio.error}",
        "",
        "## 個別銘柄議事録",
        *(f"- {m.ticker}: 別ファイル参照" for m in meetings),
    ]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# ---- 案F: Brief 専用 (Chief/Risk は Copilot Chat 側で人間=Opus が担当) -------

def run_briefs_only(
    ticker: str,
    horizon_days: int = 90,
    model: Optional[str] = None,
    progress: Optional[Callable[[str], None]] = None,
    use_news_cache: bool = True,
    skip_news: bool = False,
    skip_yfinance_news: bool = False,
    skip_tdnet: bool = False,
    skip_jp_news: bool = False,
    use_regime_cache: bool = True,
    skip_regime: bool = False,
    skip_edinet: bool = False,
) -> MeetingResult:
    """5アナリストだけ並列実行。Chief/Risk はスキップして Markdown を返す。
    News Collector を先に呼んで結果を Analyst に注入する。
    """
    log = progress or (lambda _m: None)
    log(f"\n=== Brief 生成: {ticker} (horizon={horizon_days}d) ===")

    risk_limits = load_risk_limits()
    market_brief, indicators = build_market_brief_with_indicators(ticker)
    factors = fetch_ticker_factors(ticker)
    factor_summary, warnings = format_factor_summary(factors, indicators)
    if warnings:
        for w in warnings:
            log(f"  ⚠️  {w}")

    # EDINET 確定数値 (有報/半期報)
    edinet_summary = None
    if not skip_edinet:
        edinet_summary = fetch_edinet_summary(ticker, progress=log)
        if edinet_summary:
            factor_summary = factor_summary + "\n\n" + edinet_summary

    # アナリスト格付け変動 (米株のみ機能)
    aa_summary, aa_warnings = fetch_analyst_actions_summary(ticker, progress=log)
    if aa_summary:
        factor_summary = factor_summary + "\n" + aa_summary
    if aa_warnings:
        warnings.extend(aa_warnings)

    # 市場レジーム判定 (改善Top3-3)
    regime_summary_text = ""
    regime_label = None
    if not skip_regime:
        try:
            mr = get_market_regime(use_cache=use_regime_cache)
            regime_summary_text = format_regime_summary(mr)
            regime_label = mr.regime
            log(f"  → 市場レジーム: {mr.regime} (score={mr.score:+d})")
        except Exception as e:
            log(f"  ⚠️ 市場レジーム取得失敗: {e}")

    # News Collector (Analyst より先に実行)
    news_report = None
    news_items: list = []
    if not skip_news:
        news_report, news_items = run_news_collector(
            ticker, model=model, use_cache=use_news_cache, progress=log,
            skip_yfinance_news=skip_yfinance_news, skip_tdnet=skip_tdnet,
            skip_jp_news=skip_jp_news,
            company_name=factors.get("name"),
        )

    news_summary_text = news_report.content if news_report and not news_report.error else ""

    # Hidden Gem スコア
    hg_score = None
    hg_label = None
    try:
        from data.hidden_gem import calculate_hidden_gem_score
        hg = calculate_hidden_gem_score(factors, indicators)
        hg_score = hg.total
        hg_label = hg.label
    except Exception:
        pass

    # Mispricing 診断
    try:
        from data.mispricing import diagnose_mispricing, format_mispricing_report
        mp = diagnose_mispricing(
            factors=factors,
            indicators=indicators,
            regime_label=regime_label,
            news_summary_text=news_summary_text or None,
            aa_warnings=aa_warnings,
        )
        factor_summary = factor_summary + "\n" + format_mispricing_report(mp)
        if hg_score is not None and mp.score_adjustment != 0:
            hg_score = max(0, min(100, hg_score + mp.score_adjustment))
        if len(mp.negative_signals) >= 2:
            warnings.append(
                f"⚠ 「買い」判断警戒: 診断でネガティブ材料が"
                f"{len(mp.negative_signals)}件 — {mp.negative_signals[0][:60]}"
            )
    except Exception as e:
        log(f"  ⚠️ Mispricing 診断失敗: {e}")

    result = MeetingResult(
        ticker=ticker, timestamp=datetime.now(), horizon_days=horizon_days,
        market_data_summary=market_brief,
        factor_summary=factor_summary,
        warnings=warnings,
        news_summary=news_summary_text or None,
        news_raw_count=len(news_items),
        regime_summary=regime_summary_text or None,
        regime_label=regime_label,
        edinet_summary=edinet_summary,
        hidden_gem_score=hg_score,
        hidden_gem_label=hg_label,
    )
    if news_report:
        result.reports.append(news_report)

    per_agent = build_per_agent_prompts(
        ticker, horizon_days, market_brief, risk_limits,
        factor_summary, warnings, ANALYSTS,
        news_summary=news_summary_text,
        regime_summary=regime_summary_text,
    )
    result.reports.extend(
        call_agents_parallel(ANALYSTS, per_agent, model=model, progress=log)
    )
    # final_decision は付けない (人間=Copilot Chat が後で判断)
    result.final_decision = "PENDING_HUMAN_REVIEW"
    return result


def write_brief_minutes(result: MeetingResult, suffix: str = "_brief") -> Path:
    """Brief を reports/ に書き出し。Chief/Risk セクションは欠席表示。"""
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    fname = f"{result.timestamp.strftime('%Y%m%d-%H%M')}_{result.ticker.replace('.', '_')}{suffix}.md"
    path = REPORT_DIR / fname

    total_tok = sum((r.completion_tokens or 0) for r in result.reports)
    analyst_count = sum(1 for r in result.reports if r.name in ANALYSTS)
    lines = [
        f"# 銘柄調査ブリーフ: {result.ticker}",
        "",
        f"- 日時: {result.timestamp.isoformat(timespec='seconds')}",
        f"- 想定保有期間: {result.horizon_days}日",
        f"- ステータス: **{result.final_decision}** ← Copilot Chat (Opus) で Chief/Risk 判断を行ってください",
        f"- アナリスト: {analyst_count}名 / 出力合計: {total_tok}tok / 取得ニュース: {result.news_raw_count}件",
        "",
    ]
    if result.warnings:
        lines.append("## ⚠️ 自動検出された警告")
        lines.extend(f"- {w}" for w in result.warnings)
        lines.append("")
    if result.factor_summary:
        lines.append("## 銘柄サマリ・ファンダメンタル参考値")
        lines.append("")
        lines.append(result.factor_summary)
        lines.append("")
    lines.extend([
        "## 市場データ（自動取得）",
        "```",
        result.market_data_summary or "(N/A)",
        "```",
        "",
    ])
    for r in result.reports:
        meta = f" _(model={r.model_used or '-'}, tok={r.completion_tokens or '-'})_"
        lines.extend([
            f"## {r.name}{meta}",
            "",
            r.content if not r.error else f"⚠️ エラー: {r.error}",
            "",
            "---",
            "",
        ])
    lines.extend([
        "## Chief Officer / Risk Guardian",
        "",
        "_(空欄: Copilot Chat の Opus に「この brief で最終判断して」と指示してください)_",
        "",
    ])
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


if __name__ == "__main__":
    print("Available agents:")
    for name in list_available_agents():
        prompt = load_prompt(name)
        print(f"  - {name}: {len(prompt):,} chars")
