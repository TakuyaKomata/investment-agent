"""
日本語経済ニュース取得モジュール (Google News RSS)

責務:
- Google News 公式 RSS で銘柄関連の日本語ニュースを取得
- 会社名 + ticker をクエリにして関連性高いニュースを集める
- 24h ファイルキャッシュ
- 検索失敗・0件は空リスト返却 (致命的エラーは投げない)

なぜ Google News RSS か:
- 公式 RSS、認証不要、無料、レート制限緩い
- 日経/Yahoo Finance/Reuters JP/各種日本語メディアを横断
- Yahoo Finance Japan の銘柄ページスクレイプより安定 (Yahoo は構造変更頻繁)

注意:
- ニュース全文ではなく見出し+リンク+発行元のみ
- 重複ありえる (Google News 側で同記事を複数メディアから配信) → タイトル類似度でフィルタ
- 政治・スポーツ等の同名銘柄ノイズあり → News Collector エージェントが除外
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from xml.etree import ElementTree as ET

import requests

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / "config" / ".cache" / "news_jp"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
CACHE_TTL_SEC = 24 * 3600

UA = {"User-Agent": "Mozilla/5.0 (compatible; investment-agent/0.1)"}
GNEWS_BASE = "https://news.google.com/rss/search"


@dataclass
class JpNewsItem:
    title: str
    link: str
    published: str         # ISO8601 文字列
    source: str = ""       # 発行元 (e.g. "日経新聞", "Reuters")
    description: str = ""  # 短い概要 (HTMLタグ含む場合あり、簡易除去済)


def _cache_path(query_key: str) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9_-]", "_", query_key)[:80]
    return CACHE_DIR / f"{safe}.json"


def _is_cache_valid(p: Path) -> bool:
    if not p.exists():
        return False
    return (time.time() - p.stat().st_mtime) < CACHE_TTL_SEC


def _strip_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def fetch_jp_news(
    ticker: str,
    company_name: Optional[str] = None,
    max_items: int = 10,
    use_cache: bool = True,
) -> list[JpNewsItem]:
    """指定銘柄の日本語ニュースを Google News から取得。

    クエリ戦略:
    - company_name があれば最優先 (例: "セブン&アイ")
    - .T 銘柄なら 4桁コードもクエリに加える
    - "株" を加えて経済ニュースに絞る
    """
    code4 = None
    if ticker.upper().endswith(".T"):
        c = ticker[:-2]
        if len(c) == 4 and c.isdigit():
            code4 = c

    # クエリ文字列構築
    parts: list[str] = []
    if company_name:
        # 半角英数 () , . スペース のみ残す簡易クレンジング
        cn = re.sub(r"[\"\']", "", company_name).strip()
        parts.append(f'"{cn}"')
    if code4:
        parts.append(code4)
    if not parts:
        # フォールバック: ticker そのもの
        parts.append(ticker)
    parts.append("株")  # 同名ノイズ除去
    query = " ".join(parts)

    cache_key = f"{ticker}__{query}"
    cache_p = _cache_path(cache_key)
    if use_cache and _is_cache_valid(cache_p):
        try:
            raw = json.loads(cache_p.read_text(encoding="utf-8"))
            return [JpNewsItem(**x) for x in raw[:max_items]]
        except Exception:
            pass

    params = {
        "q": query,
        "hl": "ja",
        "gl": "JP",
        "ceid": "JP:ja",
    }
    url = f"{GNEWS_BASE}?{urllib.parse.urlencode(params)}"

    try:
        r = requests.get(url, headers=UA, timeout=15)
    except Exception:
        return []
    if r.status_code != 200:
        return []

    try:
        root = ET.fromstring(r.content)
    except ET.ParseError:
        return []

    items: list[JpNewsItem] = []
    seen_titles: set[str] = set()
    for item in root.iter("item"):
        title_el = item.find("title")
        link_el = item.find("link")
        pub_el = item.find("pubDate")
        desc_el = item.find("description")
        src_el = item.find("source")
        title = (title_el.text or "").strip() if title_el is not None else ""
        if not title:
            continue
        # タイトル先頭40文字で重複排除 (同記事の複数配信を1つに)
        key = title[:40]
        if key in seen_titles:
            continue
        seen_titles.add(key)
        link = (link_el.text or "").strip() if link_el is not None else ""
        pub = (pub_el.text or "").strip() if pub_el is not None else ""
        desc = _strip_html((desc_el.text or "")) if desc_el is not None else ""
        src = (src_el.text or "").strip() if src_el is not None else ""
        # ISO 化試行 (RFC822 → ISO)
        try:
            from email.utils import parsedate_to_datetime
            dt = parsedate_to_datetime(pub)
            pub_iso = dt.astimezone(timezone.utc).isoformat()
        except Exception:
            pub_iso = pub
        items.append(JpNewsItem(
            title=title, link=link, published=pub_iso,
            source=src, description=desc[:200],
        ))
        if len(items) >= max_items * 2:  # 余裕を持って取り、後で max_items に絞る
            break

    # 新しい順 (published ISO 文字列の降順)
    items.sort(key=lambda x: x.published, reverse=True)
    items = items[:max_items]

    try:
        cache_p.write_text(
            json.dumps([asdict(x) for x in items], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass
    return items


def format_jp_news_for_collector(items: list[JpNewsItem]) -> str:
    """News Collector に渡す Markdown 形式に整形"""
    if not items:
        return "(日本語ニュース 0件)"
    lines: list[str] = []
    for i, it in enumerate(items, 1):
        date_short = it.published[:10] if it.published else ""
        src = f" / {it.source}" if it.source else ""
        lines.append(f"### {i}. [{date_short}{src}] {it.title}")
        if it.description:
            lines.append(f"   {it.description}")
        if it.link:
            lines.append(f"   {it.link}")
        lines.append("")
    return "\n".join(lines)
