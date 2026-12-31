"""Limit actual multipart traffic even without a trustworthy Content-Length."""

from fastapi import HTTPException, Request
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException as StarletteError
from starlette.formparsers import MultiPartException

MAX_FILE_BYTES = 50 * 1024**2
MAX_AUDIO_BYTES = 15 * 1024**2
FORM_OVERHEAD = 64 * 1024


class UploadRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()
        if self.path not in ("/v1/files", "/v1/voice/transcribe") or "POST" not in self.methods:
            return handle

        async def limited(request: Request):
            limit = MAX_FILE_BYTES if self.path == "/v1/files" else MAX_AUDIO_BYTES
            remaining = limit + FORM_OVERHEAD
            try:
                declared = int(request.headers.get("content-length", "0"))
            except ValueError:
                raise HTTPException(400, "Invalid Content-Length") from None
            if declared > remaining:
                raise HTTPException(413, "Zbyt duże żądanie")

            async def receive():
                nonlocal remaining
                message = await request.receive()
                remaining -= len(message.get("body", b""))
                if remaining < 0:
                    # Starlette closes partial spooled files on MultiPartException.
                    raise MultiPartException("Zbyt duże żądanie")
                return message

            bounded = Request(request.scope, receive)
            try:
                await bounded.form(max_files=1, max_fields=8, max_part_size=FORM_OVERHEAD)
            except StarletteError:
                if remaining < 0:
                    raise HTTPException(413, "Zbyt duże żądanie") from None
                raise
            except Exception:
                # Parser errors and disconnects, which FastAPI would otherwise map to 400.
                if remaining < 0:
                    raise HTTPException(413, "Zbyt duże żądanie") from None
                raise HTTPException(400, "Nieprawidłowe dane formularza") from None
            return await handle(bounded)

        return limited
