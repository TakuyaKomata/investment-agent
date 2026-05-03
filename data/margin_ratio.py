"""
信用倍率取得モジュール

責務:
- Yahoo Finance Japan から銘柄別の信用取引残高（信用倍率）を取得
- 信用倍率 = 買残 / 売残 (高いほど戻り売り圧力大)
- 日本株 (.T) のみ対応
- 24h ファイルキャッシュで負荷抑制

注意:
- Yahoo Finance Japan のスクレイピング。構造変更でパースが壊れる可能性あり
- 信用残データは週次更新（毎週火曜16:30頃）なのでリアルタイムではない
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import requests
from bs4 import BeautifulSoup

CACHE_DIR = Path(__file__).resolve().parent.parent / "config" / ".cache" / "margin"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
CACHE_TTL_SEC = 24 * 3600

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}


@dataclass
class MarginData:
    ticker: str
    date: Optional[str] = None       # 最新データ日付 (YYYY/MM/DD)
    margin_buy: Optional[int] = None  # 買残 (株数)
    margin_sell: Optional[int] = None # 売残 (株数)
    margin_ratio: Optional[float] = None  # 信用倍率
    error: Optional[str] = None


def _cache_path(ticker: str) -> Path:
    safe = ticker.replace(".", "_")
    return CACHE_DIR / f"{safe}.json"


def _load_cache(ticker: str) -> Optional[MarginData]:
    p = _cache_path(ticker)
    if not p.exists():
        return None
    if time.time() - p.stat().st_mtime > CACHE_TTL_SEC:
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return MarginData(**raw)
    except Exception:
        return None


def _save_cache(data: MarginData) -> None:
    p = _cache_path(data.ticker)
    d = {
        "ticker": data.ticker,
        "date": data.date,
        "margin_buy": data.margin_buy,
        "margin_sell": data.margin_sell,
        "margin_ratio": data.margin_ratio,
        "error": data.error,
    }
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


def fetch_margin_ratio(ticker: str, use_cache: bool = True) -> MarginData:
    """指定銘柄の信用倍率を取得 (日本株のみ)"""
    if not ticker.endswith(".T"):
        return MarginData(ticker=ticker, error="日本株 (.T) のみ対応")

    if use_cache:
        cached = _load_cache(ticker)
        if cached is not None:
            return cached

    code = ticker.replace(".T", "")
    url = f"https://finance.yahoo.co.jp/quote/{ticker}/margin"

    try:
        r = requests.get(url, headers=UA, timeout=15)
        if r.status_code != 200:
            return MarginData(ticker=ticker, error=f"HTTP {r.status_code}")
    except Exception as e:
        return MarginData(ticker=ticker, error=f"リクエスト失敗: {type(e).__name__}")

    try:
        soup = BeautifulSoup(r.text, "html.parser")
        tables = soup.find_all("table")
        if not tables:
            return MarginData(ticker=ticker, error="テーブル未検出")

        # 最初のテーブルの1行目が最新データ
        # ヘッダ: 日付 | 売残 | 買残 | 売残増減 | 買残増減 | 信用倍率
        table = tables[0]
        rows = table.find_all("tr")
        if len(rows) < 2:
            return MarginData(ticker=ticker, error="データ行なし")

        # ヘッダ行をスキップして最新行を取得
        cells = [td.get_text(strip=True) for td in rows[1].find_all(["td", "th"])]
        if len(cells) < 6:
            return MarginData(ticker=ticker, error=f"カラム不足: {len(cells)}")

        date_str = cells[0]
        sell_str = cells[1].replace(",", "")
        buy_str = cells[2].replace(",", "")
        ratio_str = cells[5].replace(",", "")

        margin_sell = int(sell_str) if sell_str.isdigit() else None
        margin_buy = int(buy_str) if buy_str.isdigit() else None

        try:
            margin_ratio = float(ratio_str)
        except ValueError:
            # "---" 等の場合
            margin_ratio = None
            if margin_sell and margin_sell > 0 and margin_buy is not None:
                margin_ratio = margin_buy / margin_sell

        data = MarginData(
            ticker=ticker,
            date=date_str,
            margin_buy=margin_buy,
            margin_sell=margin_sell,
            margin_ratio=margin_ratio,
        )
        _save_cache(data)
        return data

    except Exception as e:
        return MarginData(ticker=ticker, error=f"パース失敗: {type(e).__name__}: {e}")


if __name__ == "__main__":
    # テスト
    for t in ["7203.T", "9432.T", "8306.T"]:
        m = fetch_margin_ratio(t, use_cache=False)
        print(f"{t}: ratio={m.margin_ratio} buy={m.margin_buy} sell={m.margin_sell} date={m.date} err={m.error}")
