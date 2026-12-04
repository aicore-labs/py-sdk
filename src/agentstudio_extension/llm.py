"""Typed helpers over the host LLM capability (host/llm.*)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

from .host import HostClient

MODELS_METHOD = "host/llm.models"
CHAT_METHOD = "host/llm.chat"


@dataclass(frozen=True)
class LLMModel:
    id: str
    name: str
    provider: str
    model: str
    context_window: int = 0
    tags: List[str] = field(default_factory=list)
    health: str = ""


@dataclass(frozen=True)
class LLMLimits:
    max_messages: int = 0
    max_input_bytes: int = 0
    max_output_tokens: int = 0
    timeout_ms: int = 0


@dataclass(frozen=True)
class LLMModels:
    granted: bool
    default: str
    models: List[LLMModel]
    limits: LLMLimits


@dataclass(frozen=True)
class LLMMessage:
    role: str
    content: str


@dataclass(frozen=True)
class LLMUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


@dataclass(frozen=True)
class LLMChatRequest:
    messages: Sequence[Dict[str, str]]
    model: Optional[str] = None
    temperature: Optional[float] = None
    max_output_tokens: Optional[int] = None

    def to_params(self) -> Dict[str, Any]:
        params: Dict[str, Any] = {"messages": [dict(item) for item in self.messages]}
        if self.model:
            params["model"] = self.model
        if self.temperature is not None:
            params["temperature"] = self.temperature
        if self.max_output_tokens is not None:
            params["maxOutputTokens"] = self.max_output_tokens
        return params


@dataclass(frozen=True)
class LLMChatResult:
    model: str
    message: LLMMessage
    finish_reason: str = ""
    usage: Optional[LLMUsage] = None


def models(client: HostClient, timeout: Optional[float] = None) -> LLMModels:
    payload = client.request(MODELS_METHOD, {}, timeout)
    if not isinstance(payload, dict):
        raise ValueError("host/llm.models returned a non-object")
    raw_models = payload.get("models")
    items: List[LLMModel] = []
    if isinstance(raw_models, list):
        for item in raw_models:
            if not isinstance(item, dict):
                continue
            tags = item.get("tags")
            items.append(
                LLMModel(
                    id=str(item.get("id") or ""),
                    name=str(item.get("name") or ""),
                    provider=str(item.get("provider") or ""),
                    model=str(item.get("model") or ""),
                    context_window=_int(item.get("contextWindow")),
                    tags=[str(tag) for tag in tags] if isinstance(tags, list) else [],
                    health=str(item.get("health") or ""),
                )
            )
    raw_limits = payload.get("limits")
    limits: Dict[str, Any] = raw_limits if isinstance(raw_limits, dict) else {}
    return LLMModels(
        granted=bool(payload.get("granted")),
        default=str(payload.get("default") or ""),
        models=items,
        limits=LLMLimits(
            max_messages=_int(limits.get("maxMessages")),
            max_input_bytes=_int(limits.get("maxInputBytes")),
            max_output_tokens=_int(limits.get("maxOutputTokens")),
            timeout_ms=_int(limits.get("timeoutMs")),
        ),
    )


def chat(client: HostClient, request: LLMChatRequest, timeout: Optional[float] = None) -> LLMChatResult:
    payload = client.request(CHAT_METHOD, request.to_params(), timeout)
    if not isinstance(payload, dict):
        raise ValueError("host/llm.chat returned a non-object")
    raw_message = payload.get("message")
    message: Dict[str, Any] = raw_message if isinstance(raw_message, dict) else {}
    raw_usage = payload.get("usage")
    usage: Optional[Dict[str, Any]] = raw_usage if isinstance(raw_usage, dict) else None
    return LLMChatResult(
        model=str(payload.get("model") or ""),
        message=LLMMessage(
            role=str(message.get("role") or "assistant"),
            content=str(message.get("content") or ""),
        ),
        finish_reason=str(payload.get("finishReason") or ""),
        usage=LLMUsage(
            prompt_tokens=_int(usage.get("promptTokens")),
            completion_tokens=_int(usage.get("completionTokens")),
            total_tokens=_int(usage.get("totalTokens")),
        )
        if usage is not None
        else None,
    )


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
