import sys, os, requests
from bs4 import BeautifulSoup

sys.stdout.reconfigure(encoding="utf-8")

url = "https://kabutan.jp/stock/news?code=7972"
r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
soup = BeautifulSoup(r.text, "html.parser")

# ニュースリストの構造を探る
print("=== Tables ===")
for i, t in enumerate(soup.find_all("table")):
    rows = t.find_all("tr")
    if len(rows) > 2:
        first_text = rows[1].get_text(" ", strip=True)[:100] if len(rows) > 1 else ""
        print(f"  Table {i}: {len(rows)} rows | {first_text}")

print("\n=== News items (time + title pattern) ===")
# 株探は time タグと a タグの組み合わせでニュースを表示
for time_tag in soup.find_all("time")[:15]:
    dt = time_tag.get("datetime", time_tag.get_text(strip=True))
    parent = time_tag.parent
    if parent:
        a = parent.find("a")
        title = a.get_text(strip=True)[:80] if a else parent.get_text(strip=True)[:80]
        print(f"  {dt} | {title}")
