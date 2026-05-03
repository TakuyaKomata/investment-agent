"""
データ取得モジュール（Phase 2: yfinance 本実装）

責務:
- yfinance から OHLCV データを取得
- テクニカル指標（移動平均, RSI, MACD, ボリンジャーバンド, ATR）を計算
- 取得失敗時は明確に「失敗した」と返す（推測で埋めない）
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

try:
    import yfinance as yf  # type: ignore
    import pandas as pd  # type: ignore
    import numpy as np  # type: ignore
except ImportError as _e:
    yf = None  # type: ignore
    pd = None  # type: ignore
    np = None  # type: ignore
    _IMPORT_ERROR = str(_e)
else:
    _IMPORT_ERROR = None


@dataclass
class TechnicalIndicators:
    """計算済みのテクニカル指標。値が None の場合は『計算不能』を意味する。"""
    last_close: Optional[float] = None
    ma25: Optional[float] = None
    ma75: Optional[float] = None
    ma200: Optional[float] = None
    rsi14: Optional[float] = None
    macd: Optional[float] = None
    macd_signal: Optional[float] = None
    bb_upper: Optional[float] = None
    bb_middle: Optional[float] = None
    bb_lower: Optional[float] = None
    bb_position_pct: Optional[float] = None
    atr14: Optional[float] = None
    avg_volume_20: Optional[float] = None
    volume_ratio: Optional[float] = None
    high_52w: Optional[float] = None
    low_52w: Optional[float] = None
    pct_from_high: Optional[float] = None
    pct_from_low: Optional[float] = None
    notes: list[str] = field(default_factory=list)


@dataclass
class FetchResult:
    success: bool
    ticker: str
    data: Optional[object] = None
    indicators: Optional[TechnicalIndicators] = None
    error: Optional[str] = None
    source: str = "yfinance"


def _safe(v) -> Optional[float]:
    try:
        if v is None:
            return None
        f = float(v)
        if np.isnan(f) or np.isinf(f):
            return None
        return f
    except Exception:
        return None


def compute_indicators(df) -> TechnicalIndicators:
    ind = TechnicalIndicators()
    if df is None or len(df) == 0:
        ind.notes.append("データが空")
        return ind

    # 当日分が NaN のことがある (場中・休場直後等) → Close が NaN の行を落とす
    # MultiIndex カラム (例: [("Close","7203.T")]) と単純カラム ("Close") の両対応
    try:
        close_series = df["Close"]
        if hasattr(close_series, "squeeze"):
            close_series = close_series.squeeze()
        df = df[close_series.notna()]
    except Exception:
        pass
    if len(df) == 0:
        ind.notes.append("データが NaN のみ")
        return ind

    close = df["Close"].squeeze()
    high = df["High"].squeeze()
    low = df["Low"].squeeze()
    volume = df["Volume"].squeeze()

    n = len(close)
    ind.last_close = _safe(close.iloc[-1])

    if n >= 25:
        ind.ma25 = _safe(close.rolling(25).mean().iloc[-1])
    if n >= 75:
        ind.ma75 = _safe(close.rolling(75).mean().iloc[-1])
    if n >= 200:
        ind.ma200 = _safe(close.rolling(200).mean().iloc[-1])

    if n >= 15:
        delta = close.diff()
        gain = delta.where(delta > 0, 0.0).rolling(14).mean()
        loss = -delta.where(delta < 0, 0.0).rolling(14).mean()
        rs = gain / loss.replace(0, np.nan)
        rsi = 100 - (100 / (1 + rs))
        ind.rsi14 = _safe(rsi.iloc[-1])

    if n >= 35:
        ema12 = close.ewm(span=12, adjust=False).mean()
        ema26 = close.ewm(span=26, adjust=False).mean()
        macd_line = ema12 - ema26
        signal_line = macd_line.ewm(span=9, adjust=False).mean()
        ind.macd = _safe(macd_line.iloc[-1])
        ind.macd_signal = _safe(signal_line.iloc[-1])

    if n >= 20:
        mid = close.rolling(20).mean()
        std = close.rolling(20).std()
        upper = mid + 2 * std
        lower = mid - 2 * std
        ind.bb_upper = _safe(upper.iloc[-1])
        ind.bb_middle = _safe(mid.iloc[-1])
        ind.bb_lower = _safe(lower.iloc[-1])
        if ind.bb_upper and ind.bb_lower and ind.last_close:
            width = ind.bb_upper - ind.bb_lower
            if width > 0:
                ind.bb_position_pct = _safe(
                    (ind.last_close - ind.bb_lower) / width * 100
                )

    if n >= 15:
        prev_close = close.shift(1)
        tr = pd.concat([
            (high - low),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ], axis=1).max(axis=1)
        ind.atr14 = _safe(tr.rolling(14).mean().iloc[-1])

    if n >= 20:
        ind.avg_volume_20 = _safe(volume.rolling(20).mean().iloc[-1])
        if ind.avg_volume_20 and ind.avg_volume_20 > 0:
            ind.volume_ratio = _safe(volume.iloc[-1] / ind.avg_volume_20)

    window = min(n, 252)
    if window > 0:
        recent = close.iloc[-window:]
        ind.high_52w = _safe(recent.max())
        ind.low_52w = _safe(recent.min())
        if ind.high_52w and ind.last_close:
            ind.pct_from_high = _safe((ind.last_close / ind.high_52w - 1) * 100)
        if ind.low_52w and ind.last_close:
            ind.pct_from_low = _safe((ind.last_close / ind.low_52w - 1) * 100)

    if n < 200:
        ind.notes.append(f"データ不足: {n}日分のみ（200日MA未計算）")
    return ind


def fetch_ohlcv(ticker: str, period: str = "1y", interval: str = "1d") -> FetchResult:
    if yf is None:
        return FetchResult(
            success=False,
            ticker=ticker,
            error=f"パッケージ未インストール: {_IMPORT_ERROR}",
        )

    try:
        df = yf.download(
            ticker, period=period, interval=interval,
            progress=False, auto_adjust=True,
        )
        if df is None or df.empty:
            return FetchResult(
                success=False,
                ticker=ticker,
                error=f"データが空（ticker={ticker}）",
            )
        ind = compute_indicators(df)
        return FetchResult(success=True, ticker=ticker, data=df, indicators=ind)
    except Exception as e:
        return FetchResult(
            success=False,
            ticker=ticker,
            error=f"取得時に例外: {type(e).__name__}: {e}",
        )


def format_indicators(ind: TechnicalIndicators) -> str:
    if ind is None:
        return "(指標なし)"

    def fmt(v, suffix=""):
        return f"{v:,.2f}{suffix}" if v is not None else "N/A"

    macd_status = "N/A"
    if ind.macd is not None and ind.macd_signal is not None:
        macd_status = "強気" if ind.macd > ind.macd_signal else "弱気"

    ma_trend = "N/A"
    if ind.ma25 is not None and ind.ma75 is not None:
        ma_trend = "GC気配" if ind.ma25 > ind.ma75 else "DC気配"

    lines = [
        f"  終値          : {fmt(ind.last_close)}",
        f"  25日MA        : {fmt(ind.ma25)}  ({ma_trend})",
        f"  75日MA        : {fmt(ind.ma75)}",
        f"  200日MA       : {fmt(ind.ma200)}",
        f"  RSI(14)       : {fmt(ind.rsi14)}",
        f"  MACD          : {fmt(ind.macd)} / signal {fmt(ind.macd_signal)} → {macd_status}",
        f"  BB位置        : {fmt(ind.bb_position_pct, '%')} (0=下限, 100=上限)",
        f"  ATR(14)       : {fmt(ind.atr14)}",
        f"  出来高比      : {fmt(ind.volume_ratio, 'x')} (vs 20日平均)",
        f"  52週高値      : {fmt(ind.high_52w)} ({fmt(ind.pct_from_high, '%')})",
        f"  52週安値      : {fmt(ind.low_52w)} (+{fmt(ind.pct_from_low, '%')})",
    ]
    if ind.notes:
        lines.append(f"  注意          : {'; '.join(ind.notes)}")
    return "\n".join(lines)


if __name__ == "__main__":
    for t in ["7203.T", "1541.T"]:
        print(f"\n=== {t} ===")
        r = fetch_ohlcv(t, period="1y")
        if r.success:
            print(f"取得OK: {len(r.data)} 行")  # type: ignore
            print(format_indicators(r.indicators))
        else:
            print(f"取得NG: {r.error}")
