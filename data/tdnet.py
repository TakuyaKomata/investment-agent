"""
TDNet (適時開示) 取得モジュール

責務:
- TDNet 公式の日次 HTML をスクレイプ
- 銘柄コード (4桁) でフィルタして該当銘柄の開示一覧を返す
- 過去 N 日分まで遡及取得 (デフォルト14日)
- 24h ファイルキャッシュ (config/.cache/tdnet/YYYYMMDD.json)

注意:
- TDNet は土日祝は開示なし (空白日)
- 5桁コード末尾0 (例: 47550) → 4桁 (4755) に正規化
- yfinance ticker は "4755.T" 形式 → ".T" を除去して照合
- 公式 API はないため HTML スクレイピング、構造変更で壊れる可能性
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

import requests

CACHE_DIR = Path(__file__).resolve().parent.parent / "config" / ".cache" / "tdnet"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
# 過去日のキャッシュは事実上不変なので長め (7日)
CACHE_TTL_SEC_PAST = 7 * 24 * 3600
# 当日分は更新があるので短め (1時間)
CACHE_TTL_SEC_TODAY = 3600

UA = {"User-Agent": "Mozilla/5.0 (compatible; investment-agent/0.1; research)"}
BASE_URL = "https://www.release.tdnet.info/inbs/I_list_001_{date}.html"


@dataclass
class TdnetItem:
    date: str           # "2026-04-28"
    time: str           # "16:00"
    code: str           # "4755" (4桁)
    company: str        # "楽天グループ"
    title: str          # 表題
    market: str = ""    # "東" 等
    has_xbrl: bool = False


def _normalize_code(raw: str) -> Optional[str]:
    """TDNet の 5桁コード (末尾0) → 4桁に正規化。英数字混在 (例: 265A0) はそのまま4桁化。"""
    raw = raw.strip()
    if len(raw) == 5 and raw[-1] == "0":
        return raw[:4]
    if len(raw) == 4:
        return raw
    return raw  # 想定外はそのまま返す（ETF等は数字+英字混在もあり）


def _ticker_to_code(ticker: str) -> Optional[str]:
    """yfinance ticker '4755.T' → '4755'"""
    if not ticker.endswith(".T"):
        return None
    code = ticker[:-2]
    return code if code else None


def _cache_path(d: date) -> Path:
    return CACHE_DIR / f"{d.strftime('%Y%m%d')}.json"


def _is_cache_valid(p: Path, is_today: bool) -> bool:
    if not p.exists():
        return False
    age = time.time() - p.stat().st_mtime
    ttl = CACHE_TTL_SEC_TODAY if is_today else CACHE_TTL_SEC_PAST
    return age < ttl


def _load_cache(d: date) -> Optional[list[TdnetItem]]:
    p = _cache_path(d)
    is_today = d == date.today()
    if not _is_cache_valid(p, is_today):
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return [TdnetItem(**x) for x in raw]
    except Exception:
        return None


def _save_cache(d: date, items: list[TdnetItem]) -> None:
    p = _cache_path(d)
    p.write_text(
        json.dumps([asdict(x) for x in items], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def fetch_tdnet_day(d: date) -> Optional[list[TdnetItem]]:
    """指定日の TDNet 開示一覧を全件取得。土日や開示なしは空リスト、HTTP失敗は None。"""
    cached = _load_cache(d)
    if cached is not None:
        return cached

    from bs4 import BeautifulSoup

    items: list[TdnetItem] = []
    seen_keys: set[tuple] = set()
    page = 1
    base_date = d.strftime("%Y%m%d")

    # 1ページ目から順に取得 (1ページ100件)。
    # ページURLは `_001_` の最後の3桁が 001/002/... と変わる。
    while page <= 10:  # 安全のため10ページ上限 (1000件)
        seq = f"{page:03d}"
        url = f"https://www.release.tdnet.info/inbs/I_list_{seq}_{base_date}.html"
        try:
            r = requests.get(url, headers=UA, timeout=15)
        except Exception:
            return None
        if r.status_code != 200:
            if page == 1:
                # 初回失敗 = HTTP エラー or 当該日が休場
                _save_cache(d, [])  # 空でキャッシュ (土日対策)
                return []
            break  # 後続ページが無いだけ
        r.encoding = r.apparent_encoding or "shift_jis"
        soup = BeautifulSoup(r.text, "html.parser")

        # 本体テーブル: 列が ['時刻', 'コード', '会社名', '表題', 'XBRL', '上場取引所']
        # ただしヘッダ行は前のテーブルにあり、本体テーブル (tables) の rows は全データ行のみ。
        # 戦略: 全テーブルを走査し、行頭が時刻形式 (HH:MM) で 4 列以上ある行を全部拾う。
        body_rows = []
        for t in soup.find_all("table"):
            for tr in t.find_all("tr"):
                cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                if len(cells) < 4:
                    continue
                # 時刻形式 HH:MM チェック
                t0 = cells[0]
                if len(t0) == 5 and t0[2] == ":" and t0[:2].isdigit() and t0[3:].isdigit():
                    body_rows.append(cells)

        if not body_rows:
            break

        page_items = 0
        for cells in body_rows:
            time_str = cells[0]
            code_raw = cells[1]
            company = cells[2]
            title = cells[3]
            xbrl = "XBRL" in (cells[4] if len(cells) > 4 else "")
            market = cells[5] if len(cells) > 5 else ""

            code = _normalize_code(code_raw)
            if not code:
                continue
            key = (time_str, code, title)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            items.append(TdnetItem(
                date=d.isoformat(),
                time=time_str,
                code=code,
                company=company,
                title=title,
                market=market,
                has_xbrl=xbrl,
            ))
            page_items += 1

        # ページに件数があれば次のページに進む。0件 = 最終ページ通過済
        if page_items == 0:
            break
        page += 1

    _save_cache(d, items)
    return items


def fetch_disclosures_for_ticker(
    ticker: str,
    days_back: int = 14,
    end_date: Optional[date] = None,
) -> list[TdnetItem]:
    """指定 ticker (例: '9432.T') に該当する開示を過去 N 日分取得"""
    code = _ticker_to_code(ticker)
    if not code:
        return []  # 米国株や ETF コードは対象外
    end = end_date or date.today()
    start = end - timedelta(days=days_back)

    matched: list[TdnetItem] = []
    cur = end
    while cur >= start:
        # 土日はスキップ
        if cur.weekday() >= 5:
            cur -= timedelta(days=1)
            continue
        day_items = fetch_tdnet_day(cur) or []
        for it in day_items:
            if it.code == code:
                matched.append(it)
        cur -= timedelta(days=1)

    # 新しい順にソート
    matched.sort(key=lambda x: (x.date, x.time), reverse=True)
    return matched


def format_disclosures_for_collector(items: list[TdnetItem]) -> str:
    """News Collector へ渡す用 Markdown"""
    if not items:
        return "(TDNet 開示: 過去14日に該当なし)"
    lines = [f"### TDNet 公式開示 ({len(items)}件)"]
    for i, it in enumerate(items[:20], 1):  # 最大20件
        xbrl_mark = " [XBRL]" if it.has_xbrl else ""
        lines.append(f"{i}. [{it.date} {it.time}] ({it.company}) {it.title}{xbrl_mark}")
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    # スモークテスト
    today = date.today()
    items = fetch_tdnet_day(today) or []
    print(f"{today}: {len(items)}件")

    for tk in ["9432.T", "8306.T", "7203.T", "4755.T"]:
        d = fetch_disclosures_for_ticker(tk, days_back=14)
        print(f"\n=== {tk}: {len(d)}件 ===")
        for x in d[:5]:
            print(f"  [{x.date} {x.time}] {x.title[:60]}")
