"""
ファクター取得モジュール（Phase 3）

責務:
- yfinance からファンダメンタルファクター（PER, ROE, 配当利回り, 時価総額）
- 価格履歴から派生ファクター（モメンタム3ヶ月, ボラティリティ60日, 売買代金20日平均）
- 次回決算日までの日数

注意:
- yfinance の info / fast_info は時々失敗・遅延する。失敗は None で返し errors にメッセージ
- 大量取得時のレート制限を避けるため、呼び出し側でスロットリング推奨
"""
from __future__ import annotations

import math
from datetime import date, datetime, timezone
from typing import Optional

try:
    import yfinance as yf  # type: ignore
    import numpy as np  # type: ignore
    import pandas as pd  # type: ignore
except ImportError:
    yf = None  # type: ignore
    np = None  # type: ignore
    pd = None  # type: ignore

from committee.scoring import FactorRow


def _safe(v) -> Optional[float]:
    try:
        if v is None:
            return None
        f = float(v)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except Exception:
        return None


def fetch_factor_row(ticker: str, name: str, market: str) -> FactorRow:
    if yf is None:
        return FactorRow(ticker=ticker, name=name, market=market, error="yfinance未インストール")

    row = FactorRow(ticker=ticker, name=name, market=market)
    errors: list[str] = []

    # 1) 価格履歴（モメンタム / ボラ / 売買代金）
    # タイムアウト付きで yf.download を呼ぶ (ハング対策)
    import time as _time
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FTE
    df = None
    def _dl():
        return yf.download(
            ticker, period="6mo", interval="1d",
            progress=False, auto_adjust=True, threads=False,
        )
    with ThreadPoolExecutor(max_workers=1) as _p:
        _fut = _p.submit(_dl)
        try:
            df = _fut.result(timeout=20)
        except (FTE, Exception):
            errors.append("価格履歴タイムアウト")
    try:
        if df is not None and not df.empty:
            close = df["Close"].squeeze().dropna()  # 当日 NaN 除去
            volume = df["Volume"].squeeze().dropna()
            if len(close) > 0:
                row.last_close = _safe(close.iloc[-1])
            if len(close) >= 60:
                # 3ヶ月リターン (約63営業日)
                lookback = min(63, len(close) - 1)
                old = _safe(close.iloc[-lookback - 1])
                cur = _safe(close.iloc[-1])
                if old and cur and old > 0:
                    row.momentum_3m = (cur / old - 1) * 100
                # 60日ボラ（年率%）
                rets = close.pct_change().dropna().iloc[-60:]
                if len(rets) >= 30:
                    row.volatility_60d = _safe(rets.std() * (252 ** 0.5) * 100)
            if len(close) >= 20:
                avg_vol = _safe(volume.iloc[-20:].mean())
                if avg_vol is not None and row.last_close is not None:
                    row.avg_dollar_volume = avg_vol * row.last_close
        else:
            errors.append("価格履歴が空")
    except Exception as e:
        errors.append(f"価格履歴例外: {type(e).__name__}")

    # 2) ファンダメンタル（info）
    try:
        t = yf.Ticker(ticker)
        info = {}
        from concurrent.futures import ThreadPoolExecutor, TimeoutError as FTE
        def _get_info():
            return t.info or {}
        with ThreadPoolExecutor(max_workers=1) as _p:
            _fut = _p.submit(_get_info)
            try:
                info = _fut.result(timeout=15)
            except (FTE, Exception):
                info = {}
        row.per = _safe(info.get("trailingPE"))
        row.forward_pe = _safe(info.get("forwardPE"))
        # ROE は returnOnEquity（小数）→ %
        roe_raw = _safe(info.get("returnOnEquity"))
        if roe_raw is not None:
            row.roe = roe_raw * 100 if abs(roe_raw) < 5 else roe_raw
        dy_raw = _safe(info.get("dividendYield"))
        if dy_raw is not None:
            # yfinance は0.01=1% で返すケースと既に%のケースがある
            row.div_yield = dy_raw * 100 if dy_raw < 1 else dy_raw
        row.market_cap = _safe(info.get("marketCap"))

        # 3) 次回決算日 (yfinance: t.calendar が dict、Earnings Date は list[date])
        try:
            cal = t.calendar
            ed = None
            if isinstance(cal, dict):
                ed = cal.get("Earnings Date")
                if isinstance(ed, list) and ed:
                    ed = ed[0]
            elif cal is not None and hasattr(cal, "loc"):
                if "Earnings Date" in cal.index:
                    val = cal.loc["Earnings Date"]
                    ed = val.iloc[0] if hasattr(val, "iloc") else val

            # date / datetime / pandas.Timestamp を統一して datetime に変換
            if ed is not None:
                if hasattr(ed, "to_pydatetime"):
                    ed = ed.to_pydatetime()
                if isinstance(ed, datetime):
                    if ed.tzinfo is None:
                        ed = ed.replace(tzinfo=timezone.utc)
                elif isinstance(ed, date):  # date は datetime のスーパークラス
                    ed = datetime(ed.year, ed.month, ed.day, tzinfo=timezone.utc)
                else:
                    ed = None
                if isinstance(ed, datetime):
                    delta = (ed - datetime.now(timezone.utc)).days
                    row.next_earnings_days = delta

            # フォールバック: info["earningsTimestamp"] を使う (UNIX秒)
            if row.next_earnings_days is None:
                ts = info.get("earningsTimestamp") or info.get("earningsTimestampStart")
                if isinstance(ts, (int, float)) and ts > 0:
                    ed = datetime.fromtimestamp(int(ts), tz=timezone.utc)
                    row.next_earnings_days = (ed - datetime.now(timezone.utc)).days
        except Exception:
            pass

        # 銘柄名の補強
        for k in ("longName", "shortName"):
            v = info.get(k)
            if v and (not row.name or row.name == ticker):
                row.name = v
                break

        # 4) アナリストコンセンサス
        row.target_mean_price = _safe(info.get("targetMeanPrice"))
        row.target_high_price = _safe(info.get("targetHighPrice"))
        row.target_low_price = _safe(info.get("targetLowPrice"))
        n_an = info.get("numberOfAnalystOpinions")
        if isinstance(n_an, (int, float)) and n_an > 0:
            row.num_analysts = int(n_an)
        row.recommendation_mean = _safe(info.get("recommendationMean"))
        rk = info.get("recommendationKey")
        if isinstance(rk, str) and rk:
            row.recommendation_key = rk

        # 5) 過去決算サプライズ履歴 (直近4Q)
        try:
            h = t.earnings_history
            if h is not None and hasattr(h, "tail"):
                tail = h.tail(4)
                hist = []
                beat = 0
                surprises = []
                for idx, r in tail.iterrows():
                    sp = _safe(r.get("surprisePercent"))
                    if sp is not None:
                        # yfinance は小数 (例: 0.2543 = 25.43%) で返す
                        sp_pct = sp * 100 if abs(sp) < 5 else sp
                        if sp_pct > 0:
                            beat += 1
                        surprises.append(sp_pct)
                    hist.append({
                        "quarter": str(idx),
                        "eps_actual": _safe(r.get("epsActual")),
                        "eps_estimate": _safe(r.get("epsEstimate")),
                        "surprise_pct": (sp * 100 if (sp is not None and abs(sp) < 5) else sp),
                    })
                row.earnings_surprise_history = hist
                row.surprise_beat_count = beat
                if surprises:
                    row.avg_surprise_pct = sum(surprises) / len(surprises)
        except Exception:
            pass
    except Exception as e:
        errors.append(f"info例外: {type(e).__name__}")

    # 6) 信用倍率 (日本株のみ) — meeting 段階で個別取得するのでスキップ
    # screening で 3000+ 銘柄を処理する際の速度優先
    # if market == "JP" and ticker.endswith(".T"):
    #     from data.margin_ratio import fetch_margin_ratio
    #     md = fetch_margin_ratio(ticker)
    #     if md.margin_ratio is not None:
    #         row.margin_ratio = md.margin_ratio

    if errors:
        row.notes.extend(errors)
    return row
