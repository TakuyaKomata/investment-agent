"""
合議オーケストレータ（スケルトン）

責務:
- 各エージェントのプロンプトをロード
- データを各エージェントに配って意見をもらう
- Chief Officer に統合させる
- Risk Guardian に最終承認をもらう
- 議事録を reports/ に出力

注意:
- LLM 呼び出し部分は Phase 3 で実装予定
- 現時点ではプロンプトロードと議事録テンプレ生成までのスケルトン
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional


PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts"
REPORT_DIR = Path(__file__).resolve().parent.parent / "reports"

AGENT_NAMES = [
    "bull_analyst",
    "bear_analyst",
    "technical",
    "fundamental",
    "macro_sentiment",
    "chief_officer",
    "risk_guardian",
]


@dataclass
class AgentReport:
    name: str
    content: str
    confidence: Optional[float] = None  # 0.0 - 1.0


@dataclass
class MeetingResult:
    ticker: str
    timestamp: datetime
    reports: list[AgentReport] = field(default_factory=list)
    final_decision: Optional[str] = None  # "BUY" / "HOLD" / "WAIT" / "VETO"
    veto_reasons: list[str] = field(default_factory=list)


def load_prompt(agent_name: str) -> str:
    """指定エージェントのプロンプトをロード。共通前提も結合する。"""
    common = (PROMPT_DIR / "_common_preamble.md").read_text(encoding="utf-8")
    individual = (PROMPT_DIR / f"{agent_name}.md").read_text(encoding="utf-8")
    return f"{common}\n\n---\n\n{individual}"


def list_available_agents() -> list[str]:
    """prompts/ 配下に存在するエージェント一覧を返す。"""
    return [
        p.stem
        for p in PROMPT_DIR.glob("*.md")
        if not p.stem.startswith("_")
    ]


def write_meeting_minutes(result: MeetingResult) -> Path:
    """議事録を reports/ に出力する。"""
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    fname = f"{result.timestamp.strftime('%Y%m%d-%H%M%S')}-{result.ticker.replace('.', '_')}.md"
    path = REPORT_DIR / fname

    lines = [
        f"# 議事録: {result.ticker}",
        "",
        f"- 日時: {result.timestamp.isoformat()}",
        f"- 最終判断: **{result.final_decision or '未確定'}**",
        "",
        "---",
        "",
    ]
    for r in result.reports:
        lines.extend([
            f"## {r.name}",
            "",
            r.content,
            "",
            "---",
            "",
        ])
    if result.veto_reasons:
        lines.extend([
            "## VETO 理由",
            "",
            *(f"- {reason}" for reason in result.veto_reasons),
        ])

    path.write_text("\n".join(lines), encoding="utf-8")
    return path


if __name__ == "__main__":
    # 動作確認: プロンプトがロードできるか
    print("Available agents:")
    for name in list_available_agents():
        prompt = load_prompt(name)
        print(f"  - {name}: {len(prompt)} chars")
