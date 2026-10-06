"""HTTP client settings shared by the AI SDKs.

Docker Desktop (and many NATs/proxies) silently drop idle TCP connections. A pooled keep-alive socket
that died while idle makes the next request hang until the read timeout (minutes) before the SDK
retries. Short keep-alive expiry plus a short connect timeout keeps failures fast and recoverable.
"""

from __future__ import annotations

from types import ModuleType
from typing import Any

import httpx


def ai_timeout(read_seconds: float, lib: ModuleType = httpx) -> Any:
    """`lib` is the HTTP package the SDK is built on (openai: httpx, newer anthropic: httpx2)."""
    return lib.Timeout(read_seconds, connect=10.0, write=30.0, pool=10.0)


def ai_limits(lib: ModuleType = httpx) -> Any:
    return lib.Limits(max_connections=20, max_keepalive_connections=5, keepalive_expiry=15.0)


def sdk_http_lib(sdk: ModuleType) -> ModuleType:
    """The httpx-compatible package an SDK expects for Timeout/Limits objects."""
    import importlib
    import inspect

    try:
        src = inspect.getsource(importlib.import_module(f"{sdk.__name__}._base_client"))
    except (ImportError, OSError, TypeError):
        return httpx
    if "import httpx2" in src:
        return importlib.import_module("httpx2")
    return httpx
