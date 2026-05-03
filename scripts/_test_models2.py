"""非OpenAIモデルのレート制限テスト"""
import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from llm.client import complete

MODELS = [
    "grok-3",
    "llama-4-maverick",
    "deepseek-r1",
]

PROMPT = [
    {"role": "system", "content": "You are a stock analyst. Be concise."},
    {"role": "user", "content": "In 2 sentences, is Toyota (7203.T) a buy at PER 18 and ROE 9%?"},
]

for m in MODELS:
    t0 = time.time()
    r = complete(PROMPT, model=m, use_fallback=False)
    dt = time.time() - t0
    status = "OK" if r.success else f"FAIL: {r.error[:120]}"
    tok = r.completion_tokens or "?"
    print(f"{m:25s} {dt:5.1f}s  {tok:>5}tok  {status}", flush=True)
    print(f"  → {(r.text or '')[:200]}", flush=True)
    print(flush=True)
