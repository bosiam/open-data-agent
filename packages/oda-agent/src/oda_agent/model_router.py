"""Multi-provider LLM router (Gemini, OpenAI, DashScope, DeepSeek, Ollama) via langchain-openai."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal

from langchain_openai import ChatOpenAI
from pydantic import SecretStr

ModelTier = Literal["tier_fast", "tier_sql", "tier_reasoning"]

TIER_ENV_KEYS: dict[ModelTier, str] = {
    "tier_fast": "ODA_TIER_FAST_MODEL",
    "tier_sql": "ODA_TIER_SQL_MODEL",
    "tier_reasoning": "ODA_TIER_REASONING_MODEL",
}

NODE_DEFAULT_TIER: dict[str, ModelTier] = {
    "intake": "tier_fast",
    "query_enhance": "tier_fast",
    "complexity_check": "tier_fast",
    "archive_memory": "tier_fast",
    "compile_or_draft": "tier_sql",
    "execute_and_deliver": "tier_reasoning",
}

SYSTEM_LANGUAGE_RULE = (
    "You are Open Data Agent, an enterprise data engineering & analytics assistant. "
    "Always reply in the same language as the user's input unless explicitly overridden."
)

PROVIDER_DEFAULTS: dict[str, tuple[str, str, str]] = {
    # provider: (env_key, default_base_url, default_model)
    "gemini": (
        "GEMINI_API_KEY",
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        "gemini-3.5-flash-lite",
    ),
    "openai": ("OPENAI_API_KEY", "https://api.openai.com/v1", "gpt-4o-mini"),
    "dashscope": (
        "DASHSCOPE_API_KEY",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "qwen-plus",
    ),
    "deepseek": ("DEEPSEEK_API_KEY", "https://api.deepseek.com/v1", "deepseek-chat"),
    "ollama": ("OLLAMA_API_KEY", "http://localhost:11434/v1", "qwen2.5:14b"),
}


@dataclass(frozen=True)
class ModelConfig:
    provider: str
    model_name: str
    base_url: str
    api_key: str
    tier: ModelTier = "tier_fast"


class BuiltinLangChainRouter:
    """Resolves provider credentials & tier overrides from env and builds a ChatOpenAI model."""

    def resolve_config(
        self,
        provider: str | None = None,
        model_name: str | None = None,
        tier: ModelTier = "tier_fast",
    ) -> ModelConfig:
        chosen = provider or self._auto_detect_provider()
        if chosen not in PROVIDER_DEFAULTS:
            raise ValueError(f"Unsupported LLM provider: {chosen}")
        env_key, default_url, default_model = PROVIDER_DEFAULTS[chosen]
        api_key = os.getenv(env_key, "ollama" if chosen == "ollama" else "")
        base_url = os.getenv("OLLAMA_BASE_URL", default_url) if chosen == "ollama" else default_url
        tier_env_model = os.getenv(TIER_ENV_KEYS[tier])
        provider_env_model = os.getenv(f"{chosen.upper()}_MODEL")
        return ModelConfig(
            provider=chosen,
            model_name=model_name or tier_env_model or provider_env_model or default_model,
            base_url=base_url,
            api_key=api_key,
            tier=tier,
        )

    def _auto_detect_provider(self) -> str:
        for provider in ("gemini", "openai", "dashscope", "deepseek"):
            env_key = PROVIDER_DEFAULTS[provider][0]
            if os.getenv(env_key):
                return provider
        return "ollama"

    def get_chat_model(
        self,
        provider: str | None = None,
        model_name: str | None = None,
        tier: ModelTier = "tier_fast",
        temperature: float = 0.0,
    ) -> ChatOpenAI:
        cfg = self.resolve_config(provider=provider, model_name=model_name, tier=tier)
        return ChatOpenAI(
            model=cfg.model_name,
            api_key=SecretStr(cfg.api_key),
            base_url=cfg.base_url,
            temperature=temperature,
        )

    def get_node_model(
        self,
        node: str,
        provider: str | None = None,
        temperature: float = 0.0,
    ) -> ChatOpenAI:
        tier = NODE_DEFAULT_TIER.get(node, "tier_fast")
        return self.get_chat_model(provider=provider, tier=tier, temperature=temperature)
