"""
Azure OpenAI プロバイダ（オプショナル）

Env:
    AZURE_OPENAI_ENDPOINT  e.g. https://xxx.openai.azure.com
    AZURE_OPENAI_API_KEY
    AZURE_OPENAI_API_VERSION  e.g. 2024-08-01-preview

model_id は Azure 上のデプロイ名を指定する。
"""
from __future__ import annotations

import os
from typing import Optional

import requests

from llm.client import CompletionResult


def complete(
    messages: list[dict],
    model_id: str,
    temperature: float = 0.5,
    max_tokens: int = 2000,
) -> CompletionResult:
    endpoint = os.environ.get("AZURE_OPENAI_ENDPOINT")
    api_key = os.environ.get("AZURE_OPENAI_API_KEY")
    api_ver = os.environ.get("AZURE_OPENAI_API_VERSION", "2024-08-01-preview")

    if not endpoint or not api_key:
        return CompletionResult(
            text="", model_used=model_id, provider="azure_openai",
            error="AZURE_OPENAI_ENDPOINT / AZURE_OPENAI_API_KEY 未設定",
        )

    url = f"{endpoint.rstrip('/')}/openai/deployments/{model_id}/chat/completions?api-version={api_ver}"
    headers = {"api-key": api_key, "Content-Type": "application/json"}
    payload = {
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    try:
        r = requests.post(url, headers=headers, json=payload, timeout=120)
    except requests.RequestException as e:
        return CompletionResult(
            text="", model_used=model_id, provider="azure_openai",
            error=f"通信例外: {type(e).__name__}: {e}",
        )
    if r.status_code != 200:
        return CompletionResult(
            text="", model_used=model_id, provider="azure_openai",
            error=f"HTTP {r.status_code}: {r.text[:300]}",
        )
    try:
        data = r.json()
        text = data["choices"][0]["message"]["content"] or ""
        usage = data.get("usage") or {}
        return CompletionResult(
            text=text, model_used=model_id, provider="azure_openai",
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            raw=data,
        )
    except (KeyError, IndexError, ValueError) as e:
        return CompletionResult(
            text="", model_used=model_id, provider="azure_openai",
            error=f"レスポンス解析失敗: {e}",
        )
