"""
LLM クライアント抽象化レイヤ

設計方針:
- モデルは config/llm.json で定義（プロバイダ非依存のID）
- プロバイダは llm/providers/ 配下にプラグインとして追加
- 新モデル追加: config/llm.json に1行追加するだけ
- 廃止モデル: fallback_chain で自動的に次候補へ
- 不明なエラー / レート制限 / モデル無し は明示的に伝播

公開API:
    complete(messages, model=None, agent=None, **overrides) -> CompletionResult
"""
from __future__ import annotations

import importlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "llm.json"

# 環境変数を補う候補ファイル（.gitignore 済み）。
# 形式は「KEY=VALUE」1行ずつ、# で始まる行はコメント。
_ENV_FILES = [
    ROOT / "secrets" / "llm.env",
    ROOT / ".env",
]


def _load_env_files() -> None:
    """secrets/llm.env or .env から環境変数に注入。既存の os.environ を上書きしない。"""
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
            # ロード失敗は致命的ではない（環境変数で補える）
            pass


_load_env_files()


@dataclass
class CompletionResult:
    text: str
    model_used: str
    provider: str
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    error: Optional[str] = None
    raw: Optional[dict] = None

    @property
    def success(self) -> bool:
        return self.error is None and bool(self.text)


class LLMConfig:
    _cache: Optional[dict] = None

    @classmethod
    def load(cls) -> dict:
        if cls._cache is None:
            cls._cache = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        return cls._cache

    @classmethod
    def reload(cls) -> dict:
        cls._cache = None
        return cls.load()

    @classmethod
    def get_model_spec(cls, model_key: str) -> Optional[dict]:
        cfg = cls.load()
        spec = cfg.get("models", {}).get(model_key)
        if spec is None:
            return None
        return {**spec, "_key": model_key}

    @classmethod
    def resolve_model(cls, model: Optional[str], agent: Optional[str]) -> str:
        cfg = cls.load()
        if model:
            return model
        if agent:
            assigned = cfg.get("agent_model_assignment", {}).get(agent)
            if assigned:
                return assigned
        return cfg.get("default_model")

    @classmethod
    def fallback_chain(cls, primary: str) -> list[str]:
        cfg = cls.load()
        chain = cfg.get("fallback_chain", [])
        # primary を先頭に置き、重複を除く
        result = [primary]
        for m in chain:
            if m != primary and m not in result:
                result.append(m)
        return result


def _get_provider(name: str):
    """providers/<name>.py をロードし、CompletionProvider 互換オブジェクトを返す"""
    try:
        mod = importlib.import_module(f"llm.providers.{name}")
    except ImportError as e:
        raise RuntimeError(f"プロバイダ '{name}' のロードに失敗: {e}") from e
    if not hasattr(mod, "complete"):
        raise RuntimeError(f"プロバイダ '{name}' に complete() がない")
    return mod


def complete(
    messages: list[dict],
    model: Optional[str] = None,
    agent: Optional[str] = None,
    use_fallback: bool = True,
    **overrides,
) -> CompletionResult:
    """
    汎用補完。messages は OpenAI 互換の [{"role":"system|user|assistant","content":...}]

    Args:
        messages: チャットメッセージ
        model: モデルキー (config/llm.json の models キー)
        agent: エージェント名（agent_model_assignment 参照）
        use_fallback: 失敗時に fallback_chain を辿るか
        overrides: temperature / max_tokens 等の上書き
    """
    primary = LLMConfig.resolve_model(model, agent)
    if not primary:
        return CompletionResult(
            text="", model_used="", provider="",
            error="モデルが解決できない（default_model も未設定）",
        )

    candidates = LLMConfig.fallback_chain(primary) if use_fallback else [primary]
    last_err: Optional[str] = None

    for model_key in candidates:
        spec = LLMConfig.get_model_spec(model_key)
        if spec is None:
            last_err = f"モデル '{model_key}' が config/llm.json に未登録"
            continue
        provider_name = spec["provider"]
        try:
            provider = _get_provider(provider_name)
        except Exception as e:
            last_err = str(e)
            continue

        params = {
            "model_id": spec["model_id"],
            "temperature": overrides.get("temperature", spec.get("temperature", 0.5)),
            "max_tokens": overrides.get("max_tokens", spec.get("max_tokens", 2000)),
        }
        result = provider.complete(messages=messages, **params)
        result.model_used = model_key
        result.provider = provider_name
        if result.success:
            return result
        last_err = f"[{model_key}] {result.error}"
        # 認証エラーは fallback しても無駄
        if result.error and ("auth" in result.error.lower() or "token" in result.error.lower()):
            break

    return CompletionResult(
        text="", model_used=primary, provider="",
        error=last_err or "全モデル失敗",
    )


def env_token(*candidates: str) -> Optional[str]:
    """環境変数を順に探して最初に見つかった値を返す"""
    for k in candidates:
        v = os.environ.get(k)
        if v:
            return v
    return None
