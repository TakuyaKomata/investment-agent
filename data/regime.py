"""
市場レジーム判定モジュール (Phase 4)

責務:
- SP500, Nikkei, VIX, USDJPY, US 10年金利 を取得
- 200MA上下、1ヶ月変化、VIX 水準などから「リスクオン/オフ」を簡易判定
- Brief 冒頭に注入する Markdown サマリを返す
- ファイルキャッシュ (1時間 TTL)

使い方:
    from data.regime import get_market_regime
    regime, summary_md = get_market_regime()
    # regime: "RISK_ON" / "NEUTRAL" / "RISK_OFF"
    # summary_md: prompt 注入用の Markdown
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

CACHE_PATH = Path(__file__).resolve().parent.parent / "config" / ".cache" / "regime.json"
CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
CACHE_TTL_SEC = 3600  # 1時間


@dataclass
class IndexSnapshot:
    name: str
    ticker: str
    last: Optional[float] = None
    ma200: Optional[float] = None
    above_ma200: Optional[bool] = None
    chg_1m_pct: Optional[float] = None
    chg_3m_pct: Optional[float] = None


@dataclass
class MarketRegime:
    timestamp: str
    sp500: IndexSnapshot
    nikkei: IndexSnapshot
    vix: IndexSnapshot
    usdjpy: IndexSnapshot
    us10y: IndexSnapshot
    regime: str  # RISK_ON / NEUTRAL / RISK_OFF
    score: int   # -3 〜 +3
    notes: list[str]


def _safe(v) -> Optional[float]:
    try:
        if v is None:
            return None
        f = float(v)
        if f != f:  # NaN
            return None
        return f
    except Exception:
        return None


def _load_cache() -> Optional[dict]:
    if not CACHE_PATH.exists():
        return None
    if time.time() - CACHE_PATH.stat().st_mtime > CACHE_TTL_SEC:
        return None
    try:
        return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return None


def _save_cache(d: dict) -> None:
    CACHE_PATH.write_text(
        json.dumps(d, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )


def _fetch_index(ticker: str, name: str) -> IndexSnapshot:
    snap = IndexSnapshot(name=name, ticker=ticker)
    try:
        import yfinance as yf  # type: ignore
        df = yf.download(ticker, period="1y", interval="1d",
                         progress=False, auto_adjust=True, threads=False)
        if df is None or df.empty:
            return snap
        close = df["Close"].squeeze()
        snap.last = _safe(close.iloc[-1])
        if len(close) >= 200:
            snap.ma200 = _safe(close.rolling(200).mean().iloc[-1])
        if snap.last is not None and snap.ma200 is not None:
            snap.above_ma200 = snap.last > snap.ma200
        if len(close) >= 21:
            old = _safe(close.iloc[-21])
            if old and snap.last:
                snap.chg_1m_pct = (snap.last / old - 1) * 100
        if len(close) >= 63:
            old = _safe(close.iloc[-63])
            if old and snap.last:
                snap.chg_3m_pct = (snap.last / old - 1) * 100
    except Exception:
        pass
    return snap


def _classify(snaps: dict[str, IndexSnapshot]) -> tuple[str, int, list[str]]:
    """各シグナルから -1 / 0 / +1 を集計しレジームを判定"""
    score = 0
    notes: list[str] = []

    sp = snaps["sp500"]
    if sp.above_ma200 is True:
        score += 1
        notes.append("SP500 が 200MA 上 → リスクオン寄り")
    elif sp.above_ma200 is False:
        score -= 1
        notes.append("SP500 が 200MA 下 → リスクオフ寄り")

    nk = snaps["nikkei"]
    if nk.above_ma200 is True:
        score += 1
        notes.append("Nikkei が 200MA 上 → 日本株リスクオン寄り")
    elif nk.above_ma200 is False:
        score -= 1
        notes.append("Nikkei が 200MA 下 → 日本株リスクオフ寄り")

    vix = snaps["vix"]
    if vix.last is not None:
        if vix.last < 16:
            score += 1
            notes.append(f"VIX={vix.last:.1f} (低) → 市場安心モード")
        elif vix.last > 25:
            score -= 1
            notes.append(f"VIX={vix.last:.1f} (高) → 市場警戒モード")
        else:
            notes.append(f"VIX={vix.last:.1f} (中立)")

    if score >= 2:
        regime = "RISK_ON"
    elif score <= -2:
        regime = "RISK_OFF"
    else:
        regime = "NEUTRAL"

    return regime, score, notes


def get_market_regime(use_cache: bool = True) -> MarketRegime:
    if use_cache:
        cached = _load_cache()
        if cached is not None:
            try:
                # キャッシュから復元
                return MarketRegime(
                    timestamp=cached["timestamp"],
                    sp500=IndexSnapshot(**cached["sp500"]),
                    nikkei=IndexSnapshot(**cached["nikkei"]),
                    vix=IndexSnapshot(**cached["vix"]),
                    usdjpy=IndexSnapshot(**cached["usdjpy"]),
                    us10y=IndexSnapshot(**cached["us10y"]),
                    regime=cached["regime"],
                    score=cached["score"],
                    notes=cached["notes"],
                )
            except Exception:
                pass

    snaps = {
        "sp500": _fetch_index("^GSPC", "S&P 500"),
        "nikkei": _fetch_index("^N225", "日経平均"),
        "vix": _fetch_index("^VIX", "VIX"),
        "usdjpy": _fetch_index("JPY=X", "USD/JPY"),
        "us10y": _fetch_index("^TNX", "米10年金利"),
    }
    regime, score, notes = _classify(snaps)

    mr = MarketRegime(
        timestamp=datetime.now().isoformat(timespec="seconds"),
        sp500=snaps["sp500"],
        nikkei=snaps["nikkei"],
        vix=snaps["vix"],
        usdjpy=snaps["usdjpy"],
        us10y=snaps["us10y"],
        regime=regime,
        score=score,
        notes=notes,
    )
    _save_cache({k: asdict(v) if hasattr(v, "__dict__") else v for k, v in asdict(mr).items()})
    return mr


def format_regime_summary(mr: MarketRegime) -> str:
    """各エージェントに配るための Markdown 要約"""
    def fmt(snap: IndexSnapshot, fmt_str: str = "{:.2f}") -> str:
        if snap.last is None:
            return "N/A"
        return fmt_str.format(snap.last)

    def chg(v: Optional[float]) -> str:
        if v is None:
            return "N/A"
        sign = "+" if v >= 0 else ""
        return f"{sign}{v:.1f}%"

    icon = {"RISK_ON": "🟢", "NEUTRAL": "🟡", "RISK_OFF": "🔴"}.get(mr.regime, "⚪")

    lines = [
        f"**市場レジーム判定: {icon} {mr.regime} (スコア {mr.score:+d}/+3)**",
        "",
        "| 指標 | 直近値 | 200MA | 1ヶ月変化 |",
        "|---|---|---|---|",
        f"| SP500 | {fmt(mr.sp500)} | {'上' if mr.sp500.above_ma200 else '下' if mr.sp500.above_ma200 is False else 'N/A'} | {chg(mr.sp500.chg_1m_pct)} |",
        f"| 日経平均 | {fmt(mr.nikkei)} | {'上' if mr.nikkei.above_ma200 else '下' if mr.nikkei.above_ma200 is False else 'N/A'} | {chg(mr.nikkei.chg_1m_pct)} |",
        f"| VIX | {fmt(mr.vix)} | - | {chg(mr.vix.chg_1m_pct)} |",
        f"| USD/JPY | {fmt(mr.usdjpy)} | - | {chg(mr.usdjpy.chg_1m_pct)} |",
        f"| 米10年金利 | {fmt(mr.us10y)}% | - | {chg(mr.us10y.chg_1m_pct)} |",
        "",
        "判定理由:",
    ]
    lines.extend(f"- {n}" for n in mr.notes)
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    mr = get_market_regime(use_cache=False)
    print(format_regime_summary(mr))
