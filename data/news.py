"""
ニュース取得モジュール（Phase 4: News Collector の入力源）

責務:
- yfinance.Ticker.news から直近ニュースを取得
- 日付・タイトル・サマリ・URL・提供元を整形
- 24h ファイルキャッシュ（config/.cache/news/<ticker>.json）

注意:
- yfinance のニュースは英語中心、日本株でも英語ソース (Reuters/Bloomberg/SimplyWallSt) が多い
- 銘柄と無関係なノイズ記事も混じる → News Collector エージェント側で選別
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

CACHE_DIR = Path(__file__).resolve().parent.parent / "config" / ".cache" / "news"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
CACHE_TTL_SEC = 24 * 3600


@dataclass
class NewsItem:
    title: str
    pub_date: str          # "2026-04-16"
    provider: str          # "Reuters" 等
    url: str
    summary: str = ""      # 本文サマリ（取れる場合）


def _cache_path(ticker: str) -> Path:
    safe = ticker.replace("/", "_").replace(":", "_")
    return CACHE_DIR / f"{safe}.json"


def _load_cache(ticker: str) -> Optional[list[NewsItem]]:
    p = _cache_path(ticker)
    if not p.exists():
        return None
    if time.time() - p.stat().st_mtime > CACHE_TTL_SEC:
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return [NewsItem(**x) for x in raw]
    except Exception:
        return None


def _save_cache(ticker: str, items: list[NewsItem]) -> None:
    p = _cache_path(ticker)
    p.write_text(
        json.dumps([asdict(x) for x in items], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def fetch_news(ticker: str, max_items: int = 10, use_cache: bool = True) -> list[NewsItem]:
    """銘柄の最新ニュースを取得。失敗時は空リスト。"""
    if use_cache:
        cached = _load_cache(ticker)
        if cached is not None:
            return cached[:max_items]

    try:
        import yfinance as yf  # type: ignore
    except ImportError:
        return []

    try:
        raw = yf.Ticker(ticker).news or []
    except Exception:
        return []

    items: list[NewsItem] = []
    for entry in raw[:max_items]:
        c = entry.get("content") or {}
        title = c.get("title") or ""
        if not title:
            continue
        date = c.get("pubDate") or c.get("displayTime") or ""
        prov = (c.get("provider") or {}).get("displayName") or ""
        link = (
            (c.get("clickThroughUrl") or {}).get("url")
            or (c.get("canonicalUrl") or {}).get("url")
            or ""
        )
        summary = c.get("summary") or c.get("description") or ""
        items.append(NewsItem(
            title=title.strip(),
            pub_date=date[:10] if date else "",
            provider=prov.strip(),
            url=link,
            summary=summary.strip()[:500],  # 長すぎ防止
        ))

    if items:
        _save_cache(ticker, items)
    return items


def format_news_for_collector(items: list[NewsItem]) -> str:
    """News Collector エージェントへの入力用 Markdown を作る"""
    if not items:
        return "(直近ニュース: 取得失敗または該当なし)"
    lines = []
    for i, n in enumerate(items, 1):
        lines.append(f"### {i}. [{n.pub_date}] ({n.provider}) {n.title}")
        if n.summary:
            lines.append(f"   サマリ: {n.summary[:300]}")
        if n.url:
            lines.append(f"   URL: {n.url}")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    for tk in ["9432.T", "8306.T", "AAPL"]:
        items = fetch_news(tk, use_cache=False)
        print(f"=== {tk}: {len(items)} items ===")
        for n in items[:3]:
            print(f"  [{n.pub_date}] ({n.provider}) {n.title[:80]}")
        print()
