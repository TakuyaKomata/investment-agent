import sys, requests
from bs4 import BeautifulSoup

sys.stdout.reconfigure(encoding="utf-8")

def fetch_kabutan_news(code: str, max_items: int = 20):
    """株探から銘柄ニュースを取得"""
    url = f"https://kabutan.jp/stock/news?code={code}"
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
    if r.status_code != 200:
        print(f"Error: {r.status_code}")
        return []
    soup = BeautifulSoup(r.text, "html.parser")
    
    items = []
    # ニューステーブルは日付+時刻+カテゴリ+タイトルの4カラム構造
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 5:
            continue
        for row in rows[1:max_items+1]:  # ヘッダスキップ
            cells = row.find_all("td")
            if len(cells) < 2:
                continue
            # 日付・時刻セル
            time_tag = row.find("time")
            dt = time_tag.get("datetime", "") if time_tag else ""
            # タイトル (a タグ)
            a = row.find("a")
            title = a.get_text(strip=True) if a else ""
            # カテゴリ div
            cat_div = row.find("div", class_=lambda c: c and "newsctg" in str(c))
            cat = cat_div.get_text(strip=True) if cat_div else ""
            
            if title and len(title) > 5:
                items.append({
                    "datetime": dt,
                    "category": cat,
                    "title": title,
                })
    return items

# テスト
for code in ["7972", "3964", "2220"]:
    print(f"\n=== {code} ===")
    news = fetch_kabutan_news(code)
    print(f"  {len(news)} items")
    for n in news[:8]:
        print(f"  [{n['datetime'][:10]}] ({n['category']}) {n['title'][:70]}")
