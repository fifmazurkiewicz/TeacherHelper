"""Jeden klient HTTP na proces dla wywołań LLM: połączenia TLS wracają do puli zamiast powstawać co wywołanie."""

import asyncio

import httpx

_client: httpx.AsyncClient | None = None
_loop: asyncio.AbstractEventLoop | None = None


def shared_client() -> httpx.AsyncClient:
    """Timeout podaje wywołujący przy każdym żądaniu."""
    global _client, _loop
    loop = asyncio.get_running_loop()
    if _client is None or _loop is not loop:
        _client, _loop = httpx.AsyncClient(), loop
    return _client


async def close_shared_client() -> None:
    global _client, _loop
    client, _client, _loop = _client, None, None
    if client is not None:
        await client.aclose()
