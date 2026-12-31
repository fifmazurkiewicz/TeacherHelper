from __future__ import annotations

import io
import struct
import threading
import zipfile
import zlib

from defusedxml import ElementTree as ET
from pypdf import filters as pdf_filters

# Above the 50 MiB upload cap so presentations with stored media still open.
MAX_PACKAGE_BYTES = 128 * 1024**2
MAX_XML_BYTES = 8 * 1024**2
MAX_XML_TOTAL_BYTES = 32 * 1024**2
# Parsed page content costs many times its size in memory on a 512 MB instance.
MAX_PDF_STREAM_BYTES = 8 * 1024**2
MAX_PDF_TOTAL_BYTES = 64 * 1024**2


class DocumentTooLarge(ValueError):
    def __init__(self) -> None:
        super().__init__("Zbyt duży dokument po rozpakowaniu")


def check_office_package(data: bytes) -> None:
    """Inflate every entry under a byte bound: names and declared sizes are attacker controlled.

    ``ZipFile.read`` (used by python-docx and python-pptx) inflates before it truncates.
    """
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
    if len(entries) > 2048 or sum(e.file_size for e in entries) > MAX_PACKAGE_BYTES:
        raise DocumentTooLarge
    xml_total = 0
    for entry in entries:
        content = _bounded_entry(data, entry)
        # The parsers pick parts by content type, so sniff instead of trusting the name.
        if content.lstrip(b"\xef\xbb\xbf\xfe\xff\x00 \t\r\n")[:1] == b"<":
            xml_total += len(content)
            if len(content) > MAX_XML_BYTES or xml_total > MAX_XML_TOTAL_BYTES:
                raise DocumentTooLarge


def _bounded_entry(data: bytes, entry: zipfile.ZipInfo) -> bytes:
    header = data[entry.header_offset : entry.header_offset + 30]
    if len(header) != 30 or header[:4] != b"PK\x03\x04":
        raise zipfile.BadZipFile
    name_length, extra_length = struct.unpack("<HH", header[26:])
    start = entry.header_offset + 30 + name_length + extra_length
    raw = data[start : start + entry.compress_size]
    if entry.compress_type == zipfile.ZIP_DEFLATED:
        try:
            raw = zlib.decompressobj(-15).decompress(raw, entry.file_size + 1)
        except zlib.error:
            raise zipfile.BadZipFile from None
    elif entry.compress_type != zipfile.ZIP_STORED:
        raise DocumentTooLarge
    if len(raw) > entry.file_size:
        raise DocumentTooLarge
    return raw


# pypdf 5 expands Flate, LZW and RunLength streams without a cap. The budget is per thread
# and only active while this module reads a PDF; outside it the decoders behave as before.
_pdf_budget = threading.local()
_pypdf_decompress = pdf_filters.decompress
_pypdf_run_length = pdf_filters.RunLengthDecode.decode
_pypdf_ascii85 = pdf_filters.ASCII85Decode.decode


def _pdf_stream_limit() -> int | None:
    remaining = getattr(_pdf_budget, "remaining", None)
    return None if remaining is None else min(MAX_PDF_STREAM_BYTES, remaining)


def _reject_pdf() -> None:
    # pypdf swallows some errors, so remember the refusal and stop admitting further streams.
    _pdf_budget.exceeded, _pdf_budget.remaining = True, 0
    raise DocumentTooLarge


def _charge_pdf(size: int) -> None:
    """Charge what a decoder actually produced, recovery paths included."""
    limit = _pdf_stream_limit()
    if limit is None:
        return
    if size > limit:
        _reject_pdf()
    _pdf_budget.remaining -= size


def _bounded_pdf_inflate(data: bytes) -> bytes:
    limit = _pdf_stream_limit()
    if limit is not None:
        try:
            size = len(zlib.decompressobj(zlib.MAX_WBITS | 32).decompress(data, limit + 1))
        except zlib.error:
            size = 0  # damaged before the limit: pypdf's recovery yields no more than that
        if size > limit:
            _reject_pdf()
    result = _pypdf_decompress(data)
    _charge_pdf(len(result))
    return result


class _BoundedLzwCodec(pdf_filters._LzwCodec):
    def decode(self, data: bytes) -> bytes:
        self._limit, self._size, self._last = _pdf_stream_limit(), 0, 0
        result = super().decode(data)
        _charge_pdf(len(result))
        return result

    def _next_code_decode(self, data: bytes) -> int:
        code = super()._next_code_decode(data)
        if self._limit is not None and code not in (self.CLEAR_TABLE_MARKER, self.EOD_MARKER):
            # A code outside the table repeats the previous string plus one byte.
            self._last = len(self.decoding_table[code]) if code < self._table_index else self._last + 1
            self._size += self._last
            if self._size > self._limit:
                _reject_pdf()
        return code


def _bounded_run_length(data: bytes, decode_parms=None, **kwargs) -> bytes:
    limit = _pdf_stream_limit()
    if limit is not None:
        index = size = 0
        while index < len(data) and data[index] != 128:
            length = data[index]
            size += length + 1 if length < 128 else 257 - length
            index += length + 2 if length < 128 else 2
            if size > limit:
                _reject_pdf()
    result = _pypdf_run_length(data, decode_parms, **kwargs)
    _charge_pdf(len(result))
    return result


def _charged_ascii85(data: bytes, decode_parms=None, **kwargs) -> bytes:
    # At most fourfold ("z" shorthand), so charging the result is enough.
    result = _pypdf_ascii85(data, decode_parms, **kwargs)
    _charge_pdf(len(result))
    return result


pdf_filters.decompress = _bounded_pdf_inflate
pdf_filters.ASCII85Decode.decode = staticmethod(_charged_ascii85)
pdf_filters._LzwCodec = _BoundedLzwCodec
pdf_filters.RunLengthDecode.decode = staticmethod(_bounded_run_length)


def extract_plain_text(data: bytes, mime: str, filename: str) -> str:
    """Wyodrębnia tekst do indeksowania (PDF / DOCX / TXT / JSON / prosty odczyt)."""
    name = filename.lower()
    mime_l = (mime or "").lower()
    if "application/json" in mime or name.endswith(".json"):
        return data.decode("utf-8", errors="replace")
    if mime == "text/plain" or name.endswith(".txt") or name.endswith(".md"):
        return data.decode("utf-8", errors="replace")
    if mime_l == "application/pdf" or name.endswith(".pdf"):
        return _pdf_to_text(data)
    if mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document" or name.endswith(".docx"):
        return _docx_to_text(data)
    if "presentationml.presentation" in mime_l or name.endswith(".pptx"):
        from teacher_helper.infrastructure.presentation_spec import extract_pptx_plain_text

        return extract_pptx_plain_text(data)
    return ""


def _pdf_to_text(data: bytes) -> str:
    _pdf_budget.remaining, _pdf_budget.exceeded = MAX_PDF_TOTAL_BYTES, False
    try:
        text = _read_pdf(data)
        if _pdf_budget.exceeded:
            raise DocumentTooLarge
        return text
    finally:
        _pdf_budget.remaining = None


def _read_pdf(data: bytes) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        parts: list[str] = []
        for page in reader.pages:
            t = page.extract_text()
            if t and t.strip():
                parts.append(t)
        return "\n".join(parts)
    except Exception:
        return ""


def _docx_to_text(data: bytes) -> str:
    try:
        from docx import Document

        check_office_package(data)
        doc = Document(io.BytesIO(data))
        return "\n".join(p.text for p in doc.paragraphs if p.text.strip())
    except DocumentTooLarge:
        raise
    except Exception:
        return _docx_xml_fallback(data)


def _docx_xml_fallback(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            with zf.open("word/document.xml") as f:
                xml = f.read(MAX_XML_BYTES + 1)
                if len(xml) > MAX_XML_BYTES:
                    raise DocumentTooLarge
        root = ET.fromstring(xml)
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        texts = [t.text or "" for t in root.findall(".//w:t", ns)]
        return "".join(texts)
    except DocumentTooLarge:
        raise
    except Exception:
        return ""
