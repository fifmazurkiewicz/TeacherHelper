from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from teacher_helper.config import get_settings

# Neon Object Storage pozwala na presigned URL ważny najwyżej 7 dni.
MAX_SIGNED_URL_SECONDS = 7 * 24 * 3600
STREAM_CHUNK_BYTES = 256 * 1024


class NeonStorage:
    """Adapter Neon Object Storage (S3, wyłącznie path-style) z presigned GET."""

    def __init__(self, client: Any | None = None) -> None:
        s = get_settings()
        self._bucket = s.neon_storage_bucket
        if client is not None:
            self._client = client
            return
        if not (s.neon_storage_endpoint_url and s.neon_storage_access_key_id and s.neon_storage_secret_access_key):
            raise RuntimeError(
                "NEON_STORAGE_ENDPOINT_URL, NEON_STORAGE_ACCESS_KEY_ID i NEON_STORAGE_SECRET_ACCESS_KEY "
                "są wymagane dla STORAGE_BACKEND=neon"
            )
        self._client = boto3.client(
            "s3",
            endpoint_url=s.neon_storage_endpoint_url,
            region_name=s.neon_storage_region,
            aws_access_key_id=s.neon_storage_access_key_id,
            aws_secret_access_key=s.neon_storage_secret_access_key,
            config=Config(s3={"addressing_style": "path"}, signature_version="s3v4", retries={"max_attempts": 2}),
        )

    async def put(self, data: bytes, prefix: str = "", *, content_type: str = "application/octet-stream") -> str:
        suffix = uuid.uuid4().hex
        key = f"{prefix.rstrip('/')}/{suffix}" if prefix else suffix
        await self.put_at(key, data, content_type=content_type)
        return key

    async def put_at(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> None:
        await asyncio.to_thread(
            self._client.put_object, Bucket=self._bucket, Key=key, Body=data, ContentType=content_type
        )

    async def get(self, key: str) -> bytes:
        response = await asyncio.to_thread(self._client.get_object, Bucket=self._bucket, Key=key)
        body = response["Body"]
        try:
            return await asyncio.to_thread(body.read)
        finally:
            body.close()

    async def open(self, key: str) -> tuple[int, AsyncIterator[bytes]]:
        """Rozmiar i strumień obiektu; brak obiektu zgłaszany przed wysłaniem odpowiedzi."""
        response = await asyncio.to_thread(self._client.get_object, Bucket=self._bucket, Key=key)
        body = response["Body"]

        async def chunks() -> AsyncIterator[bytes]:
            try:
                while chunk := await asyncio.to_thread(body.read, STREAM_CHUNK_BYTES):
                    yield chunk
            finally:
                body.close()

        return response["ContentLength"], chunks()

    async def delete(self, key: str) -> None:
        try:
            await asyncio.to_thread(self._client.delete_object, Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") not in ("NoSuchKey", "404"):
                raise

    async def signed_url(self, key: str, *, expires_in: int = 3600) -> str:
        if expires_in <= 0 or expires_in > MAX_SIGNED_URL_SECONDS:
            raise ValueError("expires_in poza zakresem Neon Object Storage (1 s – 7 dni)")
        return await asyncio.to_thread(
            self._client.generate_presigned_url,
            "get_object",
            Params={"Bucket": self._bucket, "Key": key},
            ExpiresIn=expires_in,
        )
