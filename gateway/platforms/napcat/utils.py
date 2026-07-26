"""NapCat shared utilities — config coercion, CQ-code helpers."""

from __future__ import annotations

import re
from typing import Any, Dict, List

# ---------------------------------------------------------------------------
# CQ-code parsing
# ---------------------------------------------------------------------------

_CQ_AT_RE = re.compile(r"\[CQ:at,qq=(\d+)\]")
_CQ_IMAGE_RE = re.compile(r"\[CQ:image,.*?url=([^,\]]+).*?\]")
_CQ_FACE_RE = re.compile(r"\[CQ:face,id=(\d+)\]")


def strip_cq_tags(raw: str) -> str:
    """Strip all CQ-code tags, returning plain text."""
    return re.sub(r"\[CQ:[a-z]+,.*?\]", "", raw)


def extract_at_targets(raw: str) -> List[str]:
    """Extract QQ numbers from all [CQ:at,qq=...] tags."""
    return _CQ_AT_RE.findall(raw)


def extract_image_urls(raw: str) -> List[str]:
    """Extract image URLs from [CQ:image,...] tags."""
    return _CQ_IMAGE_RE.findall(raw)


def build_text_cq(text: str) -> Dict[str, Any]:
    """Build a OneBot v11 text message segment."""
    return {"type": "text", "data": {"text": text}}


def build_at_cq(qq: str) -> Dict[str, Any]:
    """Build a OneBot v11 @mention segment."""
    return {"type": "at", "data": {"qq": str(qq)}}


def build_image_cq(file_path: str) -> Dict[str, Any]:
    """Build a OneBot v11 image segment (local file)."""
    return {"type": "image", "data": {"file": f"file://{file_path}"}}


def build_image_url_cq(url: str) -> Dict[str, Any]:
    """Build a OneBot v11 image segment (URL)."""
    return {"type": "image", "data": {"file": url}}


def coerce_list(value: Any) -> List[str]:
    """Coerce config values into a trimmed string list."""
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()] if str(value).strip() else []
