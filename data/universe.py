"""
ユニバース（投資対象母集団）取得モジュール

責務:
- 東証主要銘柄（Nikkei225 + TOPIX Core30 を Wikipedia から取得）
- S&P500（Wikipedia から取得）
- ローカルキャッシュ（24h）で再取得負荷を抑制
- 取得失敗時は明示的にエラーを返し、推測で埋めない

注意:
- これらは「ユニバース候補」であり、実際の投資対象は後段の screening でフィルタする
- Wikipedia の表構造変更でパースが壊れる可能性 → 失敗時は静的フォールバックを返さず None
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import requests
from bs4 import BeautifulSoup

CACHE_DIR = Path(__file__).resolve().parent.parent / "config" / ".cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
CACHE_TTL_SEC = 24 * 3600

UA = {"User-Agent": "Mozilla/5.0 (compatible; investment-agent/0.1; research)"}


@dataclass
class UniverseItem:
    ticker: str
    name: str
    market: str  # "JP" / "US"
    source: str  # "nikkei225" / "topix_core30" / "sp500"


def _cache_path(key: str) -> Path:
    return CACHE_DIR / f"universe_{key}.json"


def _load_cache(key: str) -> Optional[list[UniverseItem]]:
    p = _cache_path(key)
    if not p.exists():
        return None
    if time.time() - p.stat().st_mtime > CACHE_TTL_SEC:
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return [UniverseItem(**x) for x in raw]
    except Exception:
        return None


def _save_cache(key: str, items: list[UniverseItem]) -> None:
    p = _cache_path(key)
    p.write_text(
        json.dumps([item.__dict__ for item in items], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _fetch_html(url: str) -> Optional[str]:
    try:
        r = requests.get(url, headers=UA, timeout=20)
        if r.status_code != 200:
            return None
        return r.text
    except Exception:
        return None


def _parse_wikipedia_table(html: str, table_index: int = 0) -> list[list[str]]:
    """指定インデックスの wikitable をパースして二次元配列で返す"""
    soup = BeautifulSoup(html, "html.parser")
    tables = soup.find_all("table", class_=lambda c: c and "wikitable" in c)
    if table_index >= len(tables):
        return []
    rows: list[list[str]] = []
    for tr in tables[table_index].find_all("tr"):
        cells = [td.get_text(" ", strip=True) for td in tr.find_all(["td", "th"])]
        if cells:
            rows.append(cells)
    return rows


def fetch_sp500() -> Optional[list[UniverseItem]]:
    cached = _load_cache("sp500")
    if cached is not None:
        return cached
    html = _fetch_html("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies")
    if not html:
        return None
    rows = _parse_wikipedia_table(html, table_index=0)
    if len(rows) < 50:
        return None
    items: list[UniverseItem] = []
    # ヘッダー: Symbol, Security, ...
    for row in rows[1:]:
        if len(row) < 2:
            continue
        sym = row[0].replace(".", "-")  # BRK.B -> BRK-B (yfinance形式)
        name = row[1]
        if not sym or len(sym) > 6:
            continue
        items.append(UniverseItem(ticker=sym, name=name, market="US", source="sp500"))
    if items:
        _save_cache("sp500", items)
    return items if items else None


def fetch_nikkei225() -> Optional[list[UniverseItem]]:
    """日経公式 CSV から Nikkei 225 構成銘柄を取得"""
    cached = _load_cache("nikkei225")
    if cached is not None:
        return cached
    url = "https://indexes.nikkei.co.jp/nkave/archives/file/nikkei_stock_average_weight_en.csv"
    text = _fetch_html(url)
    if not text:
        return None
    items: list[UniverseItem] = []
    seen: set[str] = set()
    import csv
    import io
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if not header:
        return None
    for row in reader:
        if len(row) < 3:
            continue
        code = row[1].strip().strip('"')
        name = row[2].strip().strip('"')
        if not (code.isdigit() and len(code) == 4):
            continue
        ticker = f"{code}.T"
        if ticker in seen:
            continue
        seen.add(ticker)
        items.append(UniverseItem(
            ticker=ticker, name=name, market="JP", source="nikkei225",
        ))
    if len(items) < 100:
        return None
    _save_cache("nikkei225", items)
    return items
    if items:
        _save_cache("nikkei225", items)
    return items


def fetch_topix_core30() -> Optional[list[UniverseItem]]:
    cached = _load_cache("topix_core30")
    if cached is not None:
        return cached
    html = _fetch_html("https://en.wikipedia.org/wiki/TOPIX_Core_30")
    if not html:
        return None
    soup = BeautifulSoup(html, "html.parser")
    items: list[UniverseItem] = []
    seen: set[str] = set()
    for table in soup.find_all("table", class_=lambda c: c and "wikitable" in c):
        for tr in table.find_all("tr"):
            cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
            if len(cells) < 2:
                continue
            code = None
            for c in cells:
                if c.isdigit() and len(c) == 4:
                    code = c
                    break
            if not code:
                continue
            text_cells = [c for c in cells if not c.isdigit()]
            name = max(text_cells, key=len) if text_cells else code
            ticker = f"{code}.T"
            if ticker in seen:
                continue
            seen.add(ticker)
            items.append(UniverseItem(
                ticker=ticker, name=name, market="JP", source="topix_core30",
            ))
    if not items:
        return None
    _save_cache("topix_core30", items)
    return items


def fetch_jpx_smallmid(include_standard: bool = False) -> Optional[list[UniverseItem]]:
    """JPX 公式上場銘柄一覧から中小型株を取得。
    include_standard=False: TOPIX Mid400 + Small1 + Small2 のみ (~1,500銘柄)
    include_standard=True:  + スタンダード内国株式 (~3,000銘柄)
    """
    cache_key = "jpx_smallmid_full" if include_standard else "jpx_smallmid"
    cached = _load_cache(cache_key)
    if cached is not None:
        return cached

    url = "https://www.jpx.co.jp/markets/statistics-equities/misc/tvdivq0000001vg2-att/data_j.xls"
    try:
        import pandas as pd
        r = requests.get(url, headers=UA, timeout=30)
        if r.status_code != 200:
            return None
        import io
        df = pd.read_excel(io.BytesIO(r.content))
    except Exception:
        return None

    # 内国株式のみ
    domestic = df[df["市場・商品区分"].str.contains("内国株式", na=False)]

    # 対象: TOPIX Mid400 / Small 1 / Small 2 (プライム) + スタンダード全体
    target_sizes = {"TOPIX Mid400", "TOPIX Small 1", "TOPIX Small 2"}
    items: list[UniverseItem] = []
    seen: set[str] = set()
    for _, row in domestic.iterrows():
        code = str(row["コード"]).strip()
        if not (code.isdigit() and len(code) == 4):
            continue
        ticker = f"{code}.T"
        if ticker in seen:
            continue

        market_seg = str(row["市場・商品区分"])
        size_seg = str(row.get("規模区分", "-"))

        # スタンダード内国株式
        is_standard = "スタンダード" in market_seg
        # プライム/グロースの場合は Mid400/Small のみ
        is_target_size = size_seg in target_sizes

        if is_standard and not include_standard:
            continue
        if not (is_standard or is_target_size):
            continue

        seen.add(ticker)
        name = str(row["銘柄名"]).strip()
        source = f"jpx_{size_seg.lower().replace(' ', '_')}" if is_target_size else "jpx_standard"
        items.append(UniverseItem(
            ticker=ticker, name=name, market="JP", source=source,
        ))

    if len(items) < 100:
        return None
    _save_cache(cache_key, items)
    return items


def build_universe(
    include_jp: bool = True,
    include_us: bool = True,
    include_smallmid: bool = False,
) -> tuple[list[UniverseItem], list[str]]:
    """
    ユニバース全体を構築。重複（同一ticker）はマージ。
    include_smallmid=True で中小型株 (JPX公式) を追加。
    Returns: (items, errors)
    """
    items: dict[str, UniverseItem] = {}
    errors: list[str] = []

    if include_jp:
        n225 = fetch_nikkei225()
        if n225 is None:
            errors.append("Nikkei225 取得失敗")
        else:
            for x in n225:
                items.setdefault(x.ticker, x)

        core30 = fetch_topix_core30()
        if core30 is None:
            errors.append("TOPIX Core30 取得失敗")
        else:
            for x in core30:
                # source を上書きして core30 を優先表示
                items[x.ticker] = x

        if include_smallmid:
            sm = fetch_jpx_smallmid()
            if sm is None:
                errors.append("JPX 中小型株取得失敗")
            else:
                for x in sm:
                    items.setdefault(x.ticker, x)  # N225 重複は除外

    if include_us:
        sp500 = fetch_sp500()
        if sp500 is None:
            errors.append("S&P500 取得失敗")
        else:
            for x in sp500:
                items.setdefault(x.ticker, x)

    return list(items.values()), errors


if __name__ == "__main__":
    items, errs = build_universe()
    print(f"取得: {len(items)} 銘柄")
    if errs:
        print(f"エラー: {errs}")
    by_src: dict[str, int] = {}
    for it in items:
        by_src[it.source] = by_src.get(it.source, 0) + 1
    for k, v in by_src.items():
        print(f"  {k}: {v}")
