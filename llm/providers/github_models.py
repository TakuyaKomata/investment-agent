"""
GitHub Models プロバイダ

Auth: GITHUB_TOKEN または GH_TOKEN 環境変数
Endpoint: https://models.github.ai/inference (新エンドポイント)
            https://models.inference.ai.azure.com (旧/フォールバック)
API: OpenAI 互換の /chat/completions

Note:
- model_id は GitHub Models カタログの識別子をそのまま渡す
  例) "openai/gpt-4o-mini", "openai/gpt-5", "xai/grok-3"
- 旧エンドポイントは publisher プレフィックス非対応 → 自動で剥がす
- GPT-5 / o系は max_completion_tokens / temperature 不可 → 自動でリカバリ
- レート制限(429)は Retry-After に従って自動リトライ
"""
from __future__ import annotations

import re
import time
from typing import Optional

import requests

from llm.client import CompletionResult, env_token

ENDPOINTS = [
    "https://models.github.ai/inference/chat/completions",
    "https://models.inference.ai.azure.com/chat/completions",
]

MAX_RATE_LIMIT_RETRIES = 5


def _strip_publisher(model_id: str) -> str:
    return model_id.split("/", 1)[1] if "/" in model_id else model_id


def _token() -> Optional[str]:
    return env_token("GITHUB_TOKEN", "GH_TOKEN", "GITHUB_MODELS_TOKEN")


def _parse_wait_seconds(text: str) -> int:
    m = re.search(r"wait\s+(\d+)\s+seconds?", text, re.IGNORECASE)
    if m:
        return int(m.group(1))
    return 30


def _token() -> Optional[str]:
    return env_token("GITHUB_TOKEN", "GH_TOKEN", "GITHUB_MODELS_TOKEN")


def complete(
    messages: list[dict],
    model_id: str,
    temperature: float = 0.5,
    max_tokens: int = 2000,
) -> CompletionResult:
    token = _token()
    if not token:
        return CompletionResult(
            text="", model_used=model_id, provider="github_models",
            error="GITHUB_TOKEN 環境変数が未設定",
        )

    payload = {
        "model": model_id,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    last_err = None
    for url in ENDPOINTS:
        # 旧エンドポイントは publisher プレフィックスを取らない
        effective_id = model_id if "models.github.ai" in url else _strip_publisher(model_id)
        payload_local = {**payload, "model": effective_id}
        rate_retries = 0
        # GPT-5 / o系は max_tokens を受け付けず max_completion_tokens を要求する
        # 1回目でそのエラーが返ったら自動的に置換して再試行
        for attempt in range(2 + MAX_RATE_LIMIT_RETRIES):
            try:
                r = requests.post(url, headers=headers, json=payload_local, timeout=120)
            except requests.RequestException as e:
                last_err = f"通信例外({url}): {type(e).__name__}: {e}"
                break

            if r.status_code == 429 and rate_retries < MAX_RATE_LIMIT_RETRIES:
                wait = _parse_wait_seconds(r.text)
                rate_retries += 1
                time.sleep(min(wait + 2, 65))
                continue

            if r.status_code == 400 and "max_completion_tokens" in r.text and "max_tokens" in payload_local:
                payload_local = {k: v for k, v in payload_local.items() if k != "max_tokens"}
                payload_local["max_completion_tokens"] = max_tokens
                payload_local.pop("temperature", None)
                continue

            if r.status_code == 400 and "temperature" in r.text and "temperature" in payload_local:
                payload_local.pop("temperature", None)
                continue

            break
        else:
            continue

        if r.status_code == 200:
            try:
                data = r.json()
                choice = data["choices"][0]
                text = choice["message"]["content"] or ""
                usage = data.get("usage") or {}
                return CompletionResult(
                    text=text,
                    model_used=model_id,
                    provider="github_models",
                    prompt_tokens=usage.get("prompt_tokens"),
                    completion_tokens=usage.get("completion_tokens"),
                    raw=data,
                )
            except (KeyError, IndexError, ValueError) as e:
                last_err = f"レスポンス解析失敗: {e}: {r.text[:200]}"
                continue

        # 401/403 は token エラー → フォールバック無意味
        if r.status_code in (401, 403):
            return CompletionResult(
                text="", model_used=model_id, provider="github_models",
                error=f"認証失敗 {r.status_code}: {r.text[:200]}",
            )

        # 404 はモデル名が違う可能性
        last_err = f"HTTP {r.status_code} ({url}): {r.text[:300]}"

    return CompletionResult(
        text="", model_used=model_id, provider="github_models",
        error=last_err or "全エンドポイント失敗",
    )
