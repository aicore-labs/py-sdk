"""Zero-dependency Python SDK for Agent Studio extension processes (as-ext v1).

The process talks NDJSON JSON-RPC over stdio. It answers host requests and may
call the small host allow-list advertised in ``initialize.capabilities``.
"""

from __future__ import annotations

from .context import Context
from .errors import RpcError
from .llm import (
    LLMChatRequest,
    LLMChatResult,
    LLMLimits,
    LLMMessage,
    LLMModel,
    LLMModels,
    LLMUsage,
)
from .server import Server, run, serve
from .typing_support import ParamsT, ResultT, TypedHandler, TypedHandlerT

__version__ = "0.1.0"

__all__ = [
    "serve",
    "Server",
    "Context",
    "RpcError",
    "run",
    "ParamsT",
    "ResultT",
    "TypedHandler",
    "TypedHandlerT",
    "LLMChatRequest",
    "LLMChatResult",
    "LLMLimits",
    "LLMMessage",
    "LLMModel",
    "LLMModels",
    "LLMUsage",
]
