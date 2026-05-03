"""
EDINET (金融庁の有価証券報告書等開示システム) クライアント

責務:
- EDINET API v2 で提出書類一覧を取得 (Subscription-Key 認証)
- 銘柄コード (4桁) から直近の有価証券報告書/半期報告書 docID を検索
- XBRL zip をダウンロード → 主要財務数値 (売上/営業利益/純利益/EPS) を抽出
- ファイルキャッシュ (config/.cache/edinet/)

スコープ (Phase A):
- 有価証券報告書 (docTypeCode=120) と 半期報告書 (160) の確定数値のみ
- JGAAP / IFRS の主要タグに対応 (US-GAAP は対象外)
- 当期・前年同期比較
- ガイダンス・セグメント別は対象外 (Phase B/C)

注意:
- EDINET には決算短信は無い (TDNet 専管)。四半期速報も廃止 (2024年4月以降)
- 有報は3月期決算なら6月、半期報は12月頃に集中
- API キーが無いと list_documents 等は呼べない (raise EdinetAuthError)
"""
from __future__ import annotations

import json
import os
import re
import time
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Optional
from xml.etree import ElementTree as ET

import requests

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / "config" / ".cache" / "edinet"
ZIP_CACHE_DIR = CACHE_DIR / "zips"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
ZIP_CACHE_DIR.mkdir(parents=True, exist_ok=True)

# 環境変数ファイル候補 (llm.py と同じ流儀)
_ENV_FILES = [
    ROOT / "secrets" / "edinet.env",
    ROOT / "secrets" / "llm.env",
    ROOT / ".env",
]

CACHE_TTL_SEC_PAST = 7 * 24 * 3600
CACHE_TTL_SEC_TODAY = 3600

EDINET_BASE = "https://api.edinet-fsa.go.jp/api/v2"
UA = {"User-Agent": "investment-agent/0.1 (research)"}

# 対象 docTypeCode
DOC_TYPE_YUHO = "120"        # 有価証券報告書
DOC_TYPE_HANKI = "160"       # 半期報告書
DOC_TYPE_RINJI = "180"       # 臨時報告書
DOC_TYPE_TEISEI_YUHO = "130"  # 訂正有報


class EdinetAuthError(RuntimeError):
    pass


class EdinetApiError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# 環境変数ロード
# ---------------------------------------------------------------------------
def _load_env_files() -> None:
    for path in _ENV_FILES:
        if not path.exists():
            continue
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
        except Exception:
            pass


_load_env_files()


def get_api_key() -> str:
    key = os.environ.get("EDINET_API_KEY", "").strip()
    if not key or key.startswith("xxxx"):
        raise EdinetAuthError(
            "EDINET_API_KEY が未設定です。"
            "secrets/edinet.env.sample を参考に secrets/edinet.env を作成してください。"
        )
    return key


# ---------------------------------------------------------------------------
# データ構造
# ---------------------------------------------------------------------------
@dataclass
class EdinetDocument:
    doc_id: str
    sec_code: Optional[str]      # 5桁 (例 "72030") or None
    filer_name: str
    doc_type_code: str           # "120" 等
    doc_description: str
    submit_datetime: str         # "2025-06-25 09:01"
    period_start: Optional[str] = None
    period_end: Optional[str] = None
    has_xbrl: bool = False

    @property
    def ticker_code(self) -> Optional[str]:
        """5桁コード (末尾0) → 4桁。yfinance は '7203.T'。"""
        if not self.sec_code:
            return None
        c = self.sec_code.strip()
        if len(c) == 5 and c[-1] == "0":
            return c[:4]
        if len(c) == 4:
            return c
        return c


@dataclass
class FinancialFacts:
    """単一期間の主要財務数値。単位は円 (raw のまま、unit は別途参照)。"""
    period_label: str            # "current" / "prior" 等
    period_end: Optional[str] = None  # "2025-03-31"
    accounting_standard: Optional[str] = None  # "JGAAP" / "IFRS"
    net_sales: Optional[float] = None         # 売上高 (or 営業収益)
    operating_income: Optional[float] = None  # 営業利益
    ordinary_income: Optional[float] = None   # 経常利益 (JGAAPのみ)
    profit_loss: Optional[float] = None       # 当期純利益 (親会社株主帰属)
    eps: Optional[float] = None               # 1株当たり当期純利益
    equity: Optional[float] = None            # 純資産
    total_assets: Optional[float] = None      # 総資産
    raw_tags_found: list[str] = field(default_factory=list)


@dataclass
class FinancialReport:
    """1書類分の抽出結果。current vs prior の比較を含む。"""
    doc_id: str
    sec_code: Optional[str]
    filer_name: str
    doc_type_code: str
    period_end: Optional[str]
    submit_datetime: str
    accounting_standard: Optional[str]
    current: Optional[FinancialFacts]
    prior: Optional[FinancialFacts]


# ---------------------------------------------------------------------------
# 日次一覧取得 (キャッシュ付き)
# ---------------------------------------------------------------------------
def _list_cache_path(d: date) -> Path:
    return CACHE_DIR / f"list_{d.strftime('%Y%m%d')}.json"


def _is_cache_valid(p: Path, is_today: bool) -> bool:
    if not p.exists():
        return False
    age = time.time() - p.stat().st_mtime
    ttl = CACHE_TTL_SEC_TODAY if is_today else CACHE_TTL_SEC_PAST
    return age < ttl


def list_documents(d: date, use_cache: bool = True) -> list[EdinetDocument]:
    """指定日に EDINET に提出された全書類のメタデータ一覧を返す。

    type=2 は提出書類とメタデータ (証券コード等) を含む。
    """
    p = _list_cache_path(d)
    is_today = d == date.today()
    if use_cache and _is_cache_valid(p, is_today):
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            return [EdinetDocument(**x) for x in raw]
        except Exception:
            pass

    api_key = get_api_key()
    url = f"{EDINET_BASE}/documents.json"
    params = {
        "date": d.strftime("%Y-%m-%d"),
        "type": 2,
        "Subscription-Key": api_key,
    }
    r = requests.get(url, params=params, headers=UA, timeout=30)
    if r.status_code == 404:
        # 当該日の書類がない (休日等)
        items: list[EdinetDocument] = []
    elif r.status_code != 200:
        raise EdinetApiError(
            f"EDINET list_documents failed: {r.status_code} {r.text[:200]}"
        )
    else:
        body = r.json()
        meta = body.get("metadata", {})
        status = meta.get("status")
        if status not in ("200", 200):
            # ステータスが 200 以外: 404=データなし, 500=サーバエラー
            if str(status) == "404":
                items = []
            else:
                raise EdinetApiError(
                    f"EDINET metadata status {status}: {meta.get('message')}"
                )
        else:
            results = body.get("results", []) or []
            items = [_parse_document(x) for x in results]

    # キャッシュ保存
    try:
        p.write_text(
            json.dumps([asdict(x) for x in items], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass
    return items


def _parse_document(raw: dict) -> EdinetDocument:
    return EdinetDocument(
        doc_id=raw.get("docID") or "",
        sec_code=raw.get("secCode"),
        filer_name=raw.get("filerName") or "",
        doc_type_code=raw.get("docTypeCode") or "",
        doc_description=raw.get("docDescription") or "",
        submit_datetime=raw.get("submitDateTime") or "",
        period_start=raw.get("periodStart"),
        period_end=raw.get("periodEnd"),
        has_xbrl=bool(raw.get("xbrlFlag") == "1"),
    )


# ---------------------------------------------------------------------------
# 銘柄→直近書類検索
# ---------------------------------------------------------------------------
def find_recent_reports(
    ticker: str,
    doc_type_codes: Iterable[str] = (DOC_TYPE_YUHO, DOC_TYPE_HANKI),
    days_back: int = 400,
    max_hits: int = 4,
    parallel_workers: int = 8,
) -> list[EdinetDocument]:
    """指定銘柄の直近の有報/半期報を新しい順で返す。

    EDINET は日次走査が必要なので、days_back 日まで遡る。
    XBRL ありのもののみ返す。
    平日のみ並列で list_documents を叩き、見つかったものを日付降順で返す。
    """
    target_code = _ticker_to_5digit(ticker)
    if not target_code:
        return []

    from concurrent.futures import ThreadPoolExecutor

    today = date.today()
    weekdays: list[date] = []
    for delta in range(0, days_back + 1):
        d = today - timedelta(days=delta)
        if d.weekday() < 5:
            weekdays.append(d)

    type_set = set(doc_type_codes)
    hits_by_date: dict[date, list[EdinetDocument]] = {}

    def _scan(d: date) -> tuple[date, list[EdinetDocument]]:
        try:
            docs = list_documents(d)
        except EdinetAuthError:
            raise
        except Exception:
            return d, []
        matched = [
            x for x in docs
            if x.has_xbrl and x.doc_type_code in type_set and x.sec_code == target_code
        ]
        return d, matched

    with ThreadPoolExecutor(max_workers=parallel_workers) as ex:
        for d, matched in ex.map(_scan, weekdays):
            if matched:
                hits_by_date[d] = matched

    # 日付降順 (新しい順) で平坦化
    flat: list[EdinetDocument] = []
    for d in sorted(hits_by_date.keys(), reverse=True):
        flat.extend(hits_by_date[d])
        if len(flat) >= max_hits:
            return flat[:max_hits]
    return flat


def _ticker_to_5digit(ticker: str) -> Optional[str]:
    """yfinance '7203.T' → EDINET secCode '72030' (末尾0付与)。"""
    if not ticker:
        return None
    t = ticker.upper()
    if t.endswith(".T"):
        t = t[:-2]
    if len(t) == 4 and t.isdigit():
        return t + "0"
    if len(t) == 5:
        return t
    return None


# ---------------------------------------------------------------------------
# XBRL zip ダウンロード
# ---------------------------------------------------------------------------
def download_xbrl_zip(doc_id: str, use_cache: bool = True) -> Path:
    """XBRL 形式 (type=1) の zip をダウンロード。キャッシュ済みならそれを返す。"""
    cache_path = ZIP_CACHE_DIR / f"{doc_id}.zip"
    if use_cache and cache_path.exists() and cache_path.stat().st_size > 0:
        return cache_path
    api_key = get_api_key()
    url = f"{EDINET_BASE}/documents/{doc_id}"
    params = {"type": 1, "Subscription-Key": api_key}
    r = requests.get(url, params=params, headers=UA, timeout=60, stream=True)
    if r.status_code != 200:
        raise EdinetApiError(
            f"EDINET download_xbrl_zip failed for {doc_id}: {r.status_code}"
        )
    cache_path.write_bytes(r.content)
    return cache_path


# ---------------------------------------------------------------------------
# XBRL 主要数値抽出
# ---------------------------------------------------------------------------
# JGAAP / IFRS の主要タグ。タクソノミ prefix は jppfs_cor / jpigp_cor / jpcrp_cor 等。
# ローカル名で照合するため prefix は無視する。
# *KeyFinancialData は「主要な経営指標等の推移」用に会社固有拡張要素で
# `jpcrp030000-asr_E<EDINET-Code>:` prefix で定義される (例: トヨタの売上)。
_TAG_NET_SALES = {
    # JGAAP
    "NetSales", "NetSalesSummaryOfBusinessResults",
    "OperatingRevenue1", "OperatingRevenue", "OperatingRevenuesSummaryOfBusinessResults",
    # IFRS
    "RevenueIFRS", "NetSalesIFRS", "RevenueIFRSSummaryOfBusinessResults",
    "OperatingRevenuesIFRS", "OperatingRevenuesIFRSSummaryOfBusinessResults",
    # 会社拡張: KeyFinancialData バリアント (トヨタ等)
    "NetSalesIFRSKeyFinancialData",
    "RevenueIFRSKeyFinancialData",
    "OperatingRevenuesIFRSKeyFinancialData",
    "TotalNetRevenuesIFRS", "TotalNetRevenuesIFRSKeyFinancialData",
    "SalesRevenuesIFRS", "SalesRevenuesIFRSKeyFinancialData",
}
_TAG_OPERATING_INCOME = {
    "OperatingIncome", "OperatingIncomeSummaryOfBusinessResults",
    "OperatingProfitLossIFRS", "OperatingProfitLossIFRSSummaryOfBusinessResults",
    "OperatingProfitLossIFRSKeyFinancialData",
}
_TAG_ORDINARY_INCOME = {
    "OrdinaryIncome", "OrdinaryIncomeSummaryOfBusinessResults",
}
_TAG_PROFIT_LOSS = {
    # JGAAP: 親会社株主に帰属する当期純利益
    "ProfitLossAttributableToOwnersOfParent",
    "ProfitLossAttributableToOwnersOfParentSummaryOfBusinessResults",
    "NetIncome", "ProfitLoss",
    # IFRS
    "ProfitLossAttributableToOwnersOfParentIFRS",
    "ProfitLossAttributableToOwnersOfParentIFRSSummaryOfBusinessResults",
    "ProfitLossAttributableToOwnersOfParentIFRSKeyFinancialData",
    "ProfitLossIFRS", "ProfitLossIFRSKeyFinancialData",
}
_TAG_EPS = {
    "BasicEarningsLossPerShare",
    "BasicEarningsLossPerShareSummaryOfBusinessResults",
    "BasicEarningsLossPerShareIFRS",
    "BasicEarningsLossPerShareIFRSSummaryOfBusinessResults",
    "BasicEarningsLossPerShareIFRSKeyFinancialData",
    "BasicAndDilutedEarningsLossPerShareIFRS",
}
_TAG_EQUITY = {
    "NetAssets", "NetAssetsSummaryOfBusinessResults",
    "EquityIFRS", "EquityIFRSSummaryOfBusinessResults",
    "EquityIFRSKeyFinancialData",
}
_TAG_TOTAL_ASSETS = {
    "TotalAssets", "TotalAssetsSummaryOfBusinessResults",
    "TotalAssetsIFRS", "TotalAssetsIFRSSummaryOfBusinessResults",
    "TotalAssetsIFRSKeyFinancialData",
}

# context ID パターン (タクソノミ標準)
# 例: CurrentYearDuration, Prior1YearDuration, CurrentYearInstant, Prior1YearInstant
# 半期報 (160) は Current 接頭辞なしで InterimDuration / InterimInstant
_CTX_CURRENT = re.compile(r"^(Current(Year|Quarter|HalfYear|Period)|Interim)(Duration|Instant)$")
_CTX_PRIOR = re.compile(r"^Prior1(Year|Quarter|HalfYear|Period|Interim)(Duration|Instant)$")


def extract_financials_from_zip(zip_path: Path) -> FinancialReport:
    """XBRL zip を開いて主要財務数値を抽出する。

    EDINET の zip 構造: XBRL/PublicDoc/*.xbrl が本体。
    iXBRL HTML (XBRL/PublicDoc/*.htm) もあるが、生 .xbrl の方がパース簡単。
    """
    with zipfile.ZipFile(zip_path) as zf:
        xbrl_names = [n for n in zf.namelist()
                      if n.startswith("XBRL/PublicDoc/") and n.endswith(".xbrl")]
        if not xbrl_names:
            return _empty_report(zip_path.stem)
        # メインの .xbrl (通常は jpcrp030000-asr-... のような長いファイル名が1つ)
        xbrl_names.sort(key=len)
        main_xbrl = xbrl_names[0]
        with zf.open(main_xbrl) as f:
            content = f.read()

    return _parse_xbrl(content, doc_id=zip_path.stem)


def _empty_report(doc_id: str) -> FinancialReport:
    return FinancialReport(
        doc_id=doc_id, sec_code=None, filer_name="", doc_type_code="",
        period_end=None, submit_datetime="",
        accounting_standard=None, current=None, prior=None,
    )


def _parse_xbrl(content: bytes, doc_id: str) -> FinancialReport:
    """XBRL を ET でパースし、context と fact を抽出して FinancialReport に詰める。"""
    try:
        root = ET.fromstring(content)
    except ET.ParseError as e:
        raise EdinetApiError(f"XBRL parse error in {doc_id}: {e}")

    # 1) context を集める {ctx_id: (period_start, period_end, label)}
    contexts: dict[str, dict] = {}
    for ctx in root.iter():
        tag = _localname(ctx.tag)
        if tag != "context":
            continue
        ctx_id = ctx.get("id") or ""
        period = _find_child(ctx, "period")
        if period is None:
            continue
        start = _text_of_child(period, "startDate")
        end = _text_of_child(period, "endDate") or _text_of_child(period, "instant")
        label = "current" if _CTX_CURRENT.match(ctx_id) else \
                "prior" if _CTX_PRIOR.match(ctx_id) else None
        # ConsolidatedMember があるものを優先したいが、Phase A では ID 完全一致のみ採用
        # (NonConsolidatedMember 等は除外)
        if ctx_id in (
            "CurrentYearDuration", "CurrentYearInstant",
            "Prior1YearDuration", "Prior1YearInstant",
            "CurrentHalfYearDuration", "CurrentHalfYearInstant",
            "Prior1HalfYearDuration", "Prior1HalfYearInstant",
            # 半期報告書 (docType 160) は Current 接頭辞なしで Interim* を使う
            "InterimDuration", "InterimInstant",
            "Prior1InterimDuration", "Prior1InterimInstant",
        ):
            contexts[ctx_id] = {"start": start, "end": end, "label": label}

    # 2) fact を集める。同じ tag が複数 context に対して出る。
    current = FinancialFacts(period_label="current")
    prior = FinancialFacts(period_label="prior")
    standards_seen: set[str] = set()

    for el in root.iter():
        tag = _localname(el.tag)
        ctx_ref = el.get("contextRef")
        if not ctx_ref or ctx_ref not in contexts:
            continue
        text = (el.text or "").strip()
        if not text:
            continue
        target = current if contexts[ctx_ref]["label"] == "current" else \
                 prior if contexts[ctx_ref]["label"] == "prior" else None
        if target is None:
            continue

        prefix = (el.tag.split("}", 1)[0].lstrip("{") if "}" in el.tag else "")
        if "ifrs" in prefix.lower() or "IFRS" in tag:
            standards_seen.add("IFRS")
        elif "jppfs" in prefix.lower() or "jpcrp" in prefix.lower():
            standards_seen.add("JGAAP")

        val = _to_float(text)
        if val is None:
            continue

        _assign_if_match(target, tag, val)

    # period_end と standard 確定
    if "CurrentYearDuration" in contexts:
        current.period_end = contexts["CurrentYearDuration"]["end"]
    elif "CurrentHalfYearDuration" in contexts:
        current.period_end = contexts["CurrentHalfYearDuration"]["end"]
    elif "InterimDuration" in contexts:
        current.period_end = contexts["InterimDuration"]["end"]
    if "Prior1YearDuration" in contexts:
        prior.period_end = contexts["Prior1YearDuration"]["end"]
    elif "Prior1InterimDuration" in contexts:
        prior.period_end = contexts["Prior1InterimDuration"]["end"]

    standard = "IFRS" if "IFRS" in standards_seen else (
        "JGAAP" if "JGAAP" in standards_seen else None
    )
    current.accounting_standard = standard
    prior.accounting_standard = standard

    return FinancialReport(
        doc_id=doc_id,
        sec_code=None,
        filer_name="",
        doc_type_code="",
        period_end=current.period_end,
        submit_datetime="",
        accounting_standard=standard,
        current=current if any(_facts_has_value(current)) else None,
        prior=prior if any(_facts_has_value(prior)) else None,
    )


def _facts_has_value(f: FinancialFacts) -> Iterable[bool]:
    return [
        f.net_sales is not None,
        f.operating_income is not None,
        f.profit_loss is not None,
        f.eps is not None,
    ]


def _assign_if_match(target: FinancialFacts, local_tag: str, val: float) -> None:
    """タグ集合と照合して一致したら値を入れる。複数候補ある場合は最初の値を優先 (None のみ上書き)。"""
    def set_if_none(attr: str, v: float) -> None:
        if getattr(target, attr) is None:
            setattr(target, attr, v)
            target.raw_tags_found.append(local_tag)

    if local_tag in _TAG_NET_SALES:
        set_if_none("net_sales", val)
    elif local_tag in _TAG_OPERATING_INCOME:
        set_if_none("operating_income", val)
    elif local_tag in _TAG_ORDINARY_INCOME:
        set_if_none("ordinary_income", val)
    elif local_tag in _TAG_PROFIT_LOSS:
        set_if_none("profit_loss", val)
    elif local_tag in _TAG_EPS:
        set_if_none("eps", val)
    elif local_tag in _TAG_EQUITY:
        set_if_none("equity", val)
    elif local_tag in _TAG_TOTAL_ASSETS:
        set_if_none("total_assets", val)


def _localname(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def _find_child(el: ET.Element, local: str) -> Optional[ET.Element]:
    for c in el:
        if _localname(c.tag) == local:
            return c
    return None


def _text_of_child(el: ET.Element, local: str) -> Optional[str]:
    c = _find_child(el, local)
    if c is None:
        return None
    t = (c.text or "").strip()
    return t or None


def _to_float(text: str) -> Optional[float]:
    text = text.replace(",", "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# 高レベル便利関数
# ---------------------------------------------------------------------------
def get_latest_financial_report(
    ticker: str,
    days_back: int = 400,
) -> Optional[FinancialReport]:
    """銘柄の直近の有報/半期報を取得して FinancialReport を返す。見つからなければ None。"""
    docs = find_recent_reports(ticker, days_back=days_back, max_hits=1)
    if not docs:
        return None
    doc = docs[0]
    zip_path = download_xbrl_zip(doc.doc_id)
    report = extract_financials_from_zip(zip_path)
    # メタを EdinetDocument 由来で補強
    report.sec_code = doc.sec_code
    report.filer_name = doc.filer_name
    report.doc_type_code = doc.doc_type_code
    report.submit_datetime = doc.submit_datetime
    if not report.period_end:
        report.period_end = doc.period_end
    return report


def format_report_summary(report: FinancialReport) -> str:
    """合議用に圧縮した日本語サマリ (1ブロック) を返す。"""
    if not report or not report.current:
        return "EDINET: 直近の有報/半期報から数値を抽出できませんでした"

    type_label = {
        DOC_TYPE_YUHO: "有価証券報告書",
        DOC_TYPE_HANKI: "半期報告書",
    }.get(report.doc_type_code, f"docType={report.doc_type_code}")

    lines = [
        f"## EDINET 確定値 ({type_label} / {report.period_end} / "
        f"会計基準 {report.accounting_standard or '?'} / 提出 {report.submit_datetime})",
    ]

    cur, pri = report.current, report.prior

    def _fmt(v: Optional[float], unit: str = "百万円") -> str:
        if v is None:
            return "N/A"
        if unit == "百万円":
            return f"{v / 1_000_000:,.0f}百万円"
        if unit == "円":
            return f"{v:,.2f}円"
        return f"{v:,.0f}"

    def _yoy(c: Optional[float], p: Optional[float]) -> str:
        if c is None or p is None or p == 0:
            return ""
        chg = (c - p) / abs(p) * 100
        sign = "+" if chg >= 0 else ""
        return f" (前年比 {sign}{chg:.1f}%)"

    rows = [
        ("売上高", cur.net_sales, pri.net_sales if pri else None, "百万円"),
        ("営業利益", cur.operating_income, pri.operating_income if pri else None, "百万円"),
        ("経常利益", cur.ordinary_income, pri.ordinary_income if pri else None, "百万円"),
        ("純利益(親会社株主)", cur.profit_loss, pri.profit_loss if pri else None, "百万円"),
        ("EPS", cur.eps, pri.eps if pri else None, "円"),
        ("純資産", cur.equity, pri.equity if pri else None, "百万円"),
        ("総資産", cur.total_assets, pri.total_assets if pri else None, "百万円"),
    ]
    for label, c, p, unit in rows:
        if c is None and p is None:
            continue
        lines.append(f"- {label}: {_fmt(c, unit)}{_yoy(c, p)}")

    return "\n".join(lines)
