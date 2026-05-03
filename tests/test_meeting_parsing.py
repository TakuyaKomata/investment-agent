"""parse_agent_json と extract_decision の最小ユニットテスト"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from committee.meeting import parse_agent_json, extract_decision  # noqa: E402


def test_parse_json_block():
    text = """## Risk Guardian
some text
```json
{"decision": "VETO", "confidence": 90, "veto_reasons": ["決算前14日", "RSI低"]}
```
"""
    j = parse_agent_json(text)
    assert j is not None
    assert j["decision"] == "VETO"
    assert j["confidence"] == 90
    assert "決算前14日" in j["veto_reasons"]


def test_parse_bare_json():
    text = 'Some preamble. {"decision":"APPROVE","confidence":70} trailing.'
    j = parse_agent_json(text)
    assert j is not None
    assert j["decision"] == "APPROVE"


def test_parse_invalid():
    assert parse_agent_json("no json here") is None
    assert parse_agent_json("") is None


def test_extract_decision_risk_priority():
    chief = '```json\n{"decision":"APPROVE"}\n```'
    risk = '```json\n{"decision":"VETO","veto_reasons":["元本-12%"]}\n```'
    d, reasons = extract_decision(chief, risk)
    assert d == "VETO"
    assert reasons == ["元本-12%"]


def test_extract_decision_chief_when_risk_empty():
    risk = "Risk has no decision"
    chief = '```json\n{"decision":"CONDITIONAL"}\n```'
    d, _ = extract_decision(chief, risk)
    assert d == "CONDITIONAL"


def test_extract_decision_fallback_regex():
    risk = "結論として VETO 相当である"
    chief = ""
    d, _ = extract_decision(chief, risk)
    assert d == "VETO"


def test_extract_decision_unclear():
    d, reasons = extract_decision("blah", "blah")
    assert d == "UNCLEAR"
    assert reasons == []


if __name__ == "__main__":
    import sys
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  [OK] {name}")
            except AssertionError as e:
                failed += 1
                print(f"  [FAIL] {name}: {e}")
    sys.exit(1 if failed else 0)
