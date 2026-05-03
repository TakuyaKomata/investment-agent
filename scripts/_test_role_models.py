"""役割別モデル最適化テスト
Phase 1: レート制限テスト（5並列耐性）
Phase 2: 役割別品質比較
"""
import sys, os, time, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from concurrent.futures import ThreadPoolExecutor
from llm.client import complete

# ---- Phase 1: 5並列レート制限テスト ----
MODELS = ["gpt-4o-mini", "grok-3", "llama-4-maverick", "deepseek-r1", "o4-mini"]

SHORT_PROMPT = [
    {"role": "system", "content": "Reply in 1 sentence."},
    {"role": "user", "content": "Is PER 18 high for a Japanese construction company?"},
]

print("=" * 70)
print("Phase 1: 5並列レート制限テスト")
print("=" * 70)

for model in MODELS:
    print(f"\n--- {model} x5 parallel ---", flush=True)
    results = [None] * 5
    t0 = time.time()

    def _call(i):
        r = complete(SHORT_PROMPT, model=model, use_fallback=False)
        results[i] = r

    with ThreadPoolExecutor(max_workers=5) as ex:
        list(ex.map(_call, range(5)))

    dt = time.time() - t0
    ok = sum(1 for r in results if r and r.success)
    fail = sum(1 for r in results if r and not r.success)
    models_used = set(r.model_used for r in results if r)
    print(f"  {ok}/5 OK, {fail}/5 FAIL, {dt:.1f}s, models={models_used}", flush=True)
    if fail > 0:
        errs = [r.error[:60] for r in results if r and not r.success]
        print(f"  errors: {errs}", flush=True)

# ---- Phase 2: 役割別品質比較 ----
# 並列テストで使えることが分かったモデルだけ品質テストに進む

FACTOR_DATA = """
## 銘柄: 1950.T 日本電設工業
- 終値: ¥4,890 / PER: 18.47 / ROE: 9.07% / 配当: 2.25%
- 60日ボラ: 52.99% / RSI: 39.32 / MACD: 弱気
- 経常利益 +30.3%増（前年比）/ 増配発表
- 信用倍率: 3.38 / 時価総額: 2,854億円
- アナリストカバレッジ: 1名 / 目標株価: ¥5,400
- forwardPE: 27.46（来期減益予想の可能性）
- 52週高値から -6.86% / 52週安値から +130.29%
"""

ROLES = {
    "bear_analyst": {
        "system": "あなたは弱気派アナリスト。リスクを徹底的に洗い出す。推測と事実を区別すること。",
        "user": f"以下の銘柄のリスク要因を3つ挙げよ（各2文以内）。\n{FACTOR_DATA}",
    },
    "chief_officer": {
        "system": "あなたは投資委員会の議長。全アナリストの意見を統合し最終判断する。",
        "user": f"以下の銘柄について BUY/HOLD/WAIT/VETO を判断し、理由を3文で述べよ。\n{FACTOR_DATA}",
    },
    "risk_guardian": {
        "system": "あなたはリスクガーディアン。元本30万円を守ることが最優先。損失リスクが10%超なら即VETO。",
        "user": f"以下の銘柄に¥120,000投資した場合の最悪シナリオを評価し、APPROVE/VETOを判断せよ。\n{FACTOR_DATA}",
    },
}

# Phase 1 で5並列OKだったモデルだけテスト
QUALITY_MODELS = ["gpt-4o-mini", "grok-3", "llama-4-maverick", "deepseek-r1"]

print("\n" + "=" * 70)
print("Phase 2: 役割別品質比較")
print("=" * 70)

for role, prompts in ROLES.items():
    print(f"\n{'='*50}")
    print(f"Role: {role}")
    print(f"{'='*50}")
    for model in QUALITY_MODELS:
        t0 = time.time()
        r = complete(
            [{"role": "system", "content": prompts["system"]},
             {"role": "user", "content": prompts["user"]}],
            model=model, use_fallback=False,
        )
        dt = time.time() - t0
        tok = r.completion_tokens or "?"
        print(f"\n  [{model}] {dt:.1f}s / {tok}tok", flush=True)
        text = (r.text or r.error or "")[:400]
        print(f"  {text}", flush=True)
        time.sleep(1)  # レート制限ケア

print("\n=== DONE ===")
