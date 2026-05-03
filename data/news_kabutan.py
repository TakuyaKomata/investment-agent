"""
株探 (Kabutan) ニュース取得モジュール

責務:
- 株探の銘柄別ニュースページからニュース一覧を取得
- 中小型株でもニュースが充実しているため、yfinance/Google News を補完
- 日本株 (.T) のみ対応
- 24h ファイルキャッシュで負荷抑制

注意:
- 株探は HTML スクレイピング。構造変更でパースが壊れる可能性
- ロボット排除ポリシーに注意。リクエスト頻度を抑えること
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import requests
from bs4 import BeautifulSoup

CACHE_DIR = Path(__file__).resolve().parent.parent / "config" / ".cache" / "kabutan"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
CACHE_TTL_SEC = 24 * 3600

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}


@dataclass
class KabutanNewsItem:
    datetime: str       # ISO形式 or "YYYY-MM-DD"
    category: str       # "開示" / "特集" / "材料" / "修正" / "テク" / "５％" etc
    title: str


def _cache_path(code: str) -> Path:
    return CACHE_DIR / f"{code}.json"


def _load_cache(code: str) -> Optional[list[KabutanNewsItem]]:
    p = _cache_path(code)
    if not p.exists():
        return None
    if time.time() - p.stat().st_mtime > CACHE_TTL_SEC:
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return [KabutanNewsItem(**x) for x in raw]
    except Exception:
        return None


def _save_cache(code: str, items: list[KabutanNewsItem]) -> None:
    p = _cache_path(code)
    data = [{"datetime": it.datetime, "category": it.category, "title": it.title} for it in items]
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def fetch_kabutan_news(ticker: str, use_cache: bool = True) -> list[KabutanNewsItem]:
    """株探から銘柄ニュースを取得。日本株(.T)のみ対応。"""
    if not ticker.endswith(".T"):
        return []

    code = ticker.replace(".T", "")
    if not code.isdigit():
        return []

    if use_cache:
        cached = _load_cache(code)
        if cached is not None:
            return cached

    url = f"https://kabutan.jp/stock/news?code={code}"
    try:
        r = requests.get(url, headers=UA, timeout=15)
        if r.status_code != 200:
            return []
    except Exception:
        return []

    try:
        soup = BeautifulSoup(r.text, "html.parser")
        items: list[KabutanNewsItem] = []

        for table in soup.find_all("table"):
            rows = table.find_all("tr")
            if len(rows) < 5:
                continue
            for row in rows[1:21]:  # 最大20件
                # datetime
                time_tag = row.find("time")
                dt = time_tag.get("datetime", "") if time_tag else ""
                if dt and "T" in dt:
                    dt = dt[:10]  # 日付部分のみ

                # タイトル
                a = row.find("a")
                title = a.get_text(strip=True) if a else ""

                # カテゴリ
                cat_div = row.find("div", class_=lambda c: c and "newsctg" in str(c))
                cat = cat_div.get_text(strip=True) if cat_div else ""

                if title and len(title) > 5:
                    items.append(KabutanNewsItem(datetime=dt, category=cat, title=title))

        if items:
            _save_cache(code, items)
        return items

    except Exception:
        return []


def format_kabutan_for_collector(items: list[KabutanNewsItem]) -> str:
    """News Collector へ渡す用 Markdown"""
    if not items:
        return ""
    # テクニカル系の汎用記事（全銘柄に出る）を除外
    filtered = [
        it for it in items
        if it.category not in ("テク",) and
        not any(kw in it.title for kw in ["ゴールデンクロス", "デッドクロス", "パラボリック", "ＭＡＣＤ｜"])
    ]
    if not filtered:
        return ""
    lines = [f"### 株探ニュース ({len(filtered)}件)"]
    for i, it in enumerate(filtered[:15], 1):
        lines.append(f"{i}. [{it.datetime}] ({it.category}) {it.title}")
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    for t in ["7972.T", "3964.T", "2220.T"]:
        items = fetch_kabutan_news(t, use_cache=False)
        text = format_kabutan_for_collector(items)
        print(f"\n=== {t} ({len(items)} raw) ===")
        print(text or "(なし)")
