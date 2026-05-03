"""各モデルのレート制限を簡易テスト"""
import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from llm.client import complete

MODELS = [
    "gpt-4o-mini",
    "gpt-5-nano",
    "grok-3",
    "llama-4-maverick",
    "deepseek-r1",
    "o4-mini",
]

PROMPT = [
    {"role": "system", "content": "You are a stock analyst. Be concise."},
    {"role": "user", "content": "In 2 sentences, is Toyota (7203.T) a buy at PER 18 and ROE 9%?"},
]

for m in MODELS:
    t0 = time.time()
    r = complete(PROMPT, model=m, use_fallback=False)
    dt = time.time() - t0
    status = "OK" if r.success else f"FAIL: {r.error[:80]}"
    tok = r.completion_tokens or "?"
    print(f"{m:25s} {dt:5.1f}s  {tok:>5}tok  {status}")
    print(f"  → {(r.text or '')[:120]}")
    print()
