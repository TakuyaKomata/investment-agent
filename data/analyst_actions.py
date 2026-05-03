"""
アナリスト格上げ/格下げイベント取得 (yfinance.Ticker.upgrades_downgrades)

責務:
- 直近 N 日のアナリストレーティング変更を取得
- 「Buy → Sell」「目標株価 $300 → $200」のようなイベントを抽出
- factor_summary に注入し、エージェントが議論材料にできる形で渡す

注意:
- yfinance.upgrades_downgrades は **米株のみ機能**。日本株は 404 でデータ無し
- 日本株 (.T) は空リスト返却
- 古い変更は意味薄いので 60日以内デフォルト
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

import yfinance as yf


@dataclass
class AnalystAction:
    date: str          # ISO 8601
    firm: str          # "Morgan Stanley" 等
    to_grade: str      # "Overweight"
    from_grade: str    # "Equal-Weight"
    action: str        # "main", "init", "up", "down" 等
    to_target: Optional[float] = None
    from_target: Optional[float] = None

    @property
    def is_upgrade(self) -> bool:
        return self.action.lower() in ("up", "upgrade")

    @property
    def is_downgrade(self) -> bool:
        return self.action.lower() in ("down", "downgrade")


def fetch_analyst_actions(
    ticker: str,
    days: int = 60,
    max_items: int = 8,
) -> list[AnalystAction]:
    """直近 days 日のアナリスト格付け変更を取得。米株のみ機能。"""
    if ticker.upper().endswith(".T"):
        return []

    try:
        t = yf.Ticker(ticker)
        df = t.upgrades_downgrades
    except Exception:
        return []

    if df is None or len(df) == 0:
        return []

    cutoff = datetime.now() - timedelta(days=days)
    items: list[AnalystAction] = []
    # df の index は GradeDate (pandas Timestamp, tz は naive のことが多い)
    # 列: Firm, ToGrade, FromGrade, Action, priceTargetAction, currentPriceTarget, priorPriceTarget
    for idx, row in df.head(max_items * 4).iterrows():
        try:
            # tz aware なら naive に揃える
            dt = idx.to_pydatetime() if hasattr(idx, "to_pydatetime") else None
            if dt is None:
                continue
            if dt.tzinfo is not None:
                dt = dt.replace(tzinfo=None)
            if dt < cutoff:
                continue
            items.append(AnalystAction(
                date=dt.isoformat(),
                firm=str(row.get("Firm", "")),
                to_grade=str(row.get("ToGrade", "") or ""),
                from_grade=str(row.get("FromGrade", "") or ""),
                action=str(row.get("Action", "") or ""),
                to_target=_safe_float(row.get("currentPriceTarget")),
                from_target=_safe_float(row.get("priorPriceTarget")),
            ))
            if len(items) >= max_items:
                break
        except Exception:
            continue
    return items


def _safe_float(v) -> Optional[float]:
    try:
        f = float(v)
        if f == 0:
            return None
        return f
    except Exception:
        return None


def format_analyst_actions(items: list[AnalystAction]) -> tuple[str, list[str]]:
    """factor_summary 用の Markdown と警告リストを返す。"""
    if not items:
        return "", []

    lines = ["", "### アナリスト格付け変動 (直近60日)", "",
             "| 日付 | 証券会社 | アクション | レーティング | 目標株価 |",
             "|---|---|---|---|---|"]
    up_count = 0
    down_count = 0
    target_changes: list[tuple[str, float, float]] = []

    for a in items:
        date_short = a.date[:10] if a.date else ""
        action_label = a.action
        if a.is_upgrade:
            action_label = "🔼 UP"
            up_count += 1
        elif a.is_downgrade:
            action_label = "🔽 DOWN"
            down_count += 1
        elif a.action.lower() in ("init",):
            action_label = "INIT"
        elif a.action.lower() in ("main", "reit"):
            action_label = "維持"

        rating = a.to_grade
        if a.from_grade and a.from_grade != a.to_grade:
            rating = f"{a.from_grade} → {a.to_grade}"

        target = ""
        if a.to_target:
            if a.from_target and a.from_target != a.to_target:
                pct = (a.to_target / a.from_target - 1) * 100
                arrow = "↑" if pct > 0 else "↓"
                target = f"${a.from_target:,.0f} {arrow} ${a.to_target:,.0f} ({pct:+.0f}%)"
                target_changes.append((a.firm, a.from_target, a.to_target))
            else:
                target = f"${a.to_target:,.0f}"

        lines.append(f"| {date_short} | {a.firm} | {action_label} | {rating} | {target} |")

    warnings: list[str] = []
    if down_count >= 3:
        warnings.append(
            f"⚠️ 直近60日でアナリスト格下げ {down_count}件 ← ネガティブシグナル"
        )
    if up_count >= 3:
        warnings.append(
            f"直近60日でアナリスト格上げ {up_count}件 → ポジティブシグナル"
        )
    # 大幅下方修正
    for firm, frm, to in target_changes:
        pct = (to / frm - 1) * 100
        if pct < -15:
            warnings.append(
                f"⚠️ {firm} が目標株価を {pct:+.0f}% ({frm:.0f}→{to:.0f}) 大幅下方修正"
            )

    lines.append("")
    return "\n".join(lines), warnings
