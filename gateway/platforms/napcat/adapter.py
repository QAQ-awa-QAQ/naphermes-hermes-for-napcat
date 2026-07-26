"""
NapCat platform adapter using OneBot v11 HTTP protocol.

NapCat (NapCatQQ) runs as a QQ client bridge, exposing a OneBot v11-compatible
HTTP API. It **pushes** events to us via HTTP POST and accepts outbound
messages via its HTTP API (``/send_msg``, ``/send_group_msg``, etc.).

Architecture:
    NapCat ──POST──► our HTTP server (/napcat/webhook) ──► handle_message()
    NapCat ◄──POST── our HTTP client (NapCat API /send_msg)

Configuration in config.yaml:
    platforms:
      napcat:
        enabled: true
        extra:
          napcat_url: "http://127.0.0.1:3000"   # NapCat HTTP API base
          webhook_host: "0.0.0.0"              # where we listen (0.0.0.0 = all interfaces)
          webhook_port: 8880                     # port we listen on
          dm_policy: "pairing"                   # open | allowlist | disabled | pairing
          group_policy: "pairing"                # open | allowlist | disabled | pairing
          allow_from: ["qq_number1"]             # DM allowlist
          group_allow_from: ["group_id1"]        # group allowlist
          reply_all_groups: ["group_id2"]        # reply to ALL msgs in these groups
          require_at: true                        # require @mention in groups (default true)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

try:
    import aiohttp

    AIOHTTP_AVAILABLE = True
except ImportError:
    AIOHTTP_AVAILABLE = False
    aiohttp = None

try:
    import httpx

    HTTPX_AVAILABLE = True
except ImportError:
    HTTPX_AVAILABLE = False
    httpx = None

from aiohttp import web

from gateway.config import Platform, PlatformConfig
from gateway.platforms.base import (
    BasePlatformAdapter,
    MessageEvent,
    MessageType,
    SendResult,
)
from gateway.platforms.helpers import strip_markdown

from .constants import (
    DEFAULT_HTTP_HOST,
    DEFAULT_HTTP_PORT,
    DEFAULT_NAPCHAT_API_URL,
    DEFAULT_API_TIMEOUT,
    DEDUP_MAX_SIZE,
    DEDUP_WINDOW_SECONDS,
    MAX_MESSAGE_LENGTH,
    MESSAGE_TYPE_GROUP,
    MESSAGE_TYPE_PRIVATE,
    NAPCAT_VERSION,
)
from .utils import (
    coerce_list,
    extract_at_targets,
    strip_cq_tags,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def check_napcat_requirements() -> bool:
    """Check if NapCat runtime dependencies are available."""
    return AIOHTTP_AVAILABLE and HTTPX_AVAILABLE


# ---------------------------------------------------------------------------
# NapCatAdapter
# ---------------------------------------------------------------------------


class NapCatAdapter(BasePlatformAdapter):
    """NapCat adapter — receives OneBot v11 events via HTTP POST, sends via HTTP API."""

    SUPPORTS_MESSAGE_EDITING = False
    MAX_MESSAGE_LENGTH = MAX_MESSAGE_LENGTH

    @property
    def _log_tag(self) -> str:
        return "NapCat"

    @property
    def name(self) -> str:
        return "NapCat"

    @property
    def enforces_own_access_policy(self) -> bool:
        return True

    @property
    def is_connected(self) -> bool:
        return bool(self._running and self._http_server_started)

    def __init__(self, config: PlatformConfig):
        super().__init__(config, Platform.NAPCAT)

        extra = config.extra or {}

        # NapCat HTTP API endpoint
        self._napcat_url = str(
            extra.get("napcat_url")
            or os.getenv("NAPCAT_URL", DEFAULT_NAPCHAT_API_URL)
        ).rstrip("/")

        # NapCat HTTP API access token (required for non-localhost binding)
        self._napcat_token = str(
            extra.get("napcat_token")
            or os.getenv("NAPCAT_TOKEN", "")
        ).strip()

        # Our HTTP server to receive OneBot v11 events
        self._webhook_host = str(
            extra.get("webhook_host")
            or os.getenv("NAPCAT_WEBHOOK_HOST", DEFAULT_HTTP_HOST)
        )
        self._webhook_port = int(
            extra.get("webhook_port")
            or os.getenv("NAPCAT_WEBHOOK_PORT", str(DEFAULT_HTTP_PORT))
        )
        self._webhook_path = str(
            extra.get("webhook_path")
            or os.getenv("NAPCAT_WEBHOOK_PATH", "/napcat/webhook")
        )

        # Access control
        self._dm_policy = str(extra.get("dm_policy", "pairing")).strip().lower()
        self._allow_from = coerce_list(extra.get("allow_from"))
        self._group_policy = str(extra.get("group_policy", "pairing")).strip().lower()
        self._group_allow_from = coerce_list(extra.get("group_allow_from"))

        # Groups where we reply to ALL messages (no @mention needed)
        self._reply_all_groups = set(
            coerce_list(extra.get("reply_all_groups"))
        )
        self._require_at = bool(extra.get("require_at", True))

        # Self QQ number — used to check if we're @mentioned
        self._self_id: Optional[str] = None

        # HTTP server
        self._http_runner: Optional[web.AppRunner] = None
        self._http_site: Optional[web.TCPSite] = None
        self._http_server_started: bool = False

        # HTTP client for calling NapCat API
        self._http_client: Optional[httpx.AsyncClient] = None

        # Dedup
        self._seen_messages: Dict[str, float] = {}
        self._chat_type_map: Dict[str, str] = {}

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------

    async def connect(self, *, is_reconnect: bool = False) -> bool:
        """Start the HTTP server and HTTP client."""
        if not AIOHTTP_AVAILABLE:
            msg = "NapCat startup failed: aiohttp not installed"
            self._set_fatal_error("napcat_missing_aiohttp", msg, retryable=True)
            logger.warning("[%s] %s", self._log_tag, msg)
            return False
        if not HTTPX_AVAILABLE:
            msg = "NapCat startup failed: httpx not installed"
            self._set_fatal_error("napcat_missing_httpx", msg, retryable=True)
            logger.warning("[%s] %s", self._log_tag, msg)
            return False

        logger.info("[%s] ═══════════════════════════════════════════", self._log_tag)
        logger.info("[%s] Starting NapCat adapter v%s", self._log_tag, NAPCAT_VERSION)
        logger.info("[%s] NapCat API URL: %s", self._log_tag, self._napcat_url)
        logger.info("[%s] DM policy: %s | Group policy: %s", self._log_tag, self._dm_policy, self._group_policy)
        if self._reply_all_groups:
            logger.info("[%s] Reply-all groups: %s", self._log_tag, sorted(self._reply_all_groups))
        if not self._require_at:
            logger.info("[%s] Group @mention requirement: DISABLED (will reply to all group messages)", self._log_tag)
        logger.info("[%s] Webhook: http://%s:%d%s", self._log_tag, self._webhook_host, self._webhook_port, self._webhook_path)

        # Acquire lock (same pattern as QQAdapter)
        lock_key = f"napcat-{self._webhook_host}:{self._webhook_port}"
        if not self._acquire_platform_lock("napcat", lock_key, "NapCat webhook"):
            return False

        try:
            logger.info("[%s] Creating HTTP client...", self._log_tag)
            headers = {}
            if self._napcat_token:
                headers["Authorization"] = f"Bearer {self._napcat_token}"
                logger.info("[%s] Using access token for NapCat API", self._log_tag)
            self._http_client = httpx.AsyncClient(
                timeout=DEFAULT_API_TIMEOUT,
                follow_redirects=True,
                headers=headers,
            )

            # Start aiohttp server
            app = web.Application()
            app.router.add_post(self._webhook_path, self._handle_webhook)
            # Health check
            app.router.add_get("/napcat/health", self._handle_health)

            self._http_runner = web.AppRunner(app)
            await self._http_runner.setup()
            self._http_site = web.TCPSite(
                self._http_runner, self._webhook_host, self._webhook_port
            )
            await self._http_site.start()
            self._http_server_started = True
            logger.info("[%s] HTTP server started ✓", self._log_tag)

            # Resolve self_id from NapCat
            await self._resolve_self_id()

            self._mark_connected()
            logger.info("[%s] ═══════════════════════════════════════════", self._log_tag)
            logger.info("[%s] ✅ NapCat adapter READY — listening on http://%s:%d%s",
                self._log_tag, self._webhook_host, self._webhook_port, self._webhook_path)
            logger.info("[%s]    Self QQ: %s", self._log_tag, self._self_id or "unknown")
            logger.info("[%s]    Make sure NapCat posts events to: http://YOUR_IP:%d%s",
                self._log_tag, self._webhook_port, self._webhook_path)
            logger.info("[%s] ═══════════════════════════════════════════", self._log_tag)
            return True
        except Exception as exc:
            msg = f"NapCat startup failed: {exc}"
            self._set_fatal_error("napcat_startup", msg, retryable=True)
            logger.error("[%s] ❌ %s", self._log_tag, msg, exc_info=True)
            await self._cleanup()
            self._release_platform_lock()
            return False

    async def disconnect(self) -> None:
        """Stop HTTP server and client."""
        self._running = False
        self._mark_disconnected()
        logger.info("[%s] Shutting down...", self._log_tag)
        await self._cleanup()
        self._release_platform_lock()
        logger.info("[%s] ⛔ Disconnected", self._log_tag)

    async def _cleanup(self) -> None:
        """Clean up server and client."""
        if self._http_site:
            await self._http_site.stop()
            self._http_site = None
        if self._http_runner:
            await self._http_runner.cleanup()
            self._http_runner = None
        self._http_server_started = False

        if self._http_client:
            await self._http_client.aclose()
            self._http_client = None

    async def _resolve_self_id(self) -> None:
        """Query NapCat for our own QQ number."""
        try:
            resp = await self._http_client.get(
                f"{self._napcat_url}/get_login_info"
            )
            if resp.status_code == 200:
                data = resp.json()
                if data.get("status") == "ok":
                    self._self_id = str(data["data"]["user_id"])
                    logger.info("[%s] Self QQ resolved: %s", self._log_tag, self._self_id)
                else:
                    logger.warning("[%s] get_login_info returned status=%s: %s",
                        self._log_tag, data.get("status"), data.get("wording", ""))
            else:
                logger.warning("[%s] get_login_info HTTP %d — is NapCat running at %s?",
                    self._log_tag, resp.status_code, self._napcat_url)
        except Exception as exc:
            logger.warning("[%s] Failed to get self_id from NapCat at %s: %s",
                self._log_tag, self._napcat_url, exc)
            logger.warning("[%s] Group @mention detection will NOT work until self_id is known", self._log_tag)

    # ------------------------------------------------------------------
    # HTTP webhook handler — receives OneBot v11 events
    # ------------------------------------------------------------------

    async def _handle_health(self, request: web.Request) -> web.Response:
        return web.json_response({"status": "ok", "platform": "napcat"})

    async def _handle_webhook(self, request: web.Request) -> web.Response:
        """Receive OneBot v11 event from NapCat HTTP POST."""
        try:
            body = await request.json()
        except Exception:
            logger.debug("[%s] Invalid JSON in webhook", self._log_tag)
            return web.json_response({"status": "error", "message": "invalid json"}, status=400)

        # Quick response — process asynchronously
        asyncio.create_task(self._process_event(body))

        return web.json_response({"status": "ok"})

    async def _process_event(self, body: Dict[str, Any]) -> None:
        """Process a OneBot v11 event."""
        post_type = body.get("post_type", "")
        if post_type != "message":
            logger.debug("[%s] Ignored non-message event: post_type=%s", self._log_tag, post_type)
            return

        message_type = body.get("message_type", "")
        sub_type = body.get("sub_type", "")

        # Parse the OneBot v11 message array
        message_array = body.get("message", [])
        raw_text = ""
        image_urls: List[str] = []

        if isinstance(message_array, list):
            for seg in message_array:
                if not isinstance(seg, dict):
                    continue
                seg_type = seg.get("type", "")
                seg_data = seg.get("data", {}) or {}
                if seg_type == "text":
                    raw_text += seg_data.get("text", "")
                elif seg_type == "image":
                    url = seg_data.get("url", "")
                    if url:
                        image_urls.append(url)
            # Fallback: use raw_message if message array produced nothing
            if not raw_text and not image_urls:
                raw_text = body.get("raw_message", "") or ""

        # Dedup
        msg_id = str(body.get("message_id", "") or uuid.uuid4().hex[:12])
        if self._is_duplicate(msg_id):
            logger.debug("[%s] Duplicate message ignored: msg_id=%s", self._log_tag, msg_id)
            return

        sender = body.get("sender", {}) or {}
        sender_id = str(sender.get("user_id", ""))
        sender_name = sender.get("nickname", "") or sender.get("card", "")

        if message_type == MESSAGE_TYPE_PRIVATE:
            await self._handle_private_message(
                body, msg_id, raw_text, image_urls, sender_id, sender_name
            )
        elif message_type == MESSAGE_TYPE_GROUP:
            await self._handle_group_message(
                body, msg_id, raw_text, image_urls, sender_id, sender_name
            )
        else:
            logger.debug("[%s] Ignored unknown message_type: %s", self._log_tag, message_type)

    # ------------------------------------------------------------------
    # Private message handler
    # ------------------------------------------------------------------

    async def _handle_private_message(
        self,
        body: Dict[str, Any],
        msg_id: str,
        raw_text: str,
        image_urls: List[str],
        sender_id: str,
        sender_name: str,
    ) -> None:
        if not sender_id:
            return
        if not self._is_dm_intake_allowed(sender_id):
            logger.info("[%s] 🚫 DM rejected by policy (dm_policy=%s): sender=%s(%s)",
                self._log_tag, self._dm_policy, sender_name or "?", sender_id)
            return

        text = strip_cq_tags(raw_text).strip()
        if not text and not image_urls:
            logger.debug("[%s] Empty DM from %s(%s) — ignored", self._log_tag, sender_name or "?", sender_id)
            return

        self._chat_type_map[sender_id] = "private"

        preview = text[:80].replace("\n", " ")
        logger.info("[%s] 📩 DM from %s(%s): %s%s",
            self._log_tag,
            sender_name or "?", sender_id,
            f"\"{preview}\"",
            f" + {len(image_urls)} image(s)" if image_urls else "",
        )

        event = MessageEvent(
            source=self.build_source(
                chat_id=sender_id,
                user_id=sender_id,
                user_name=sender_name or None,
                chat_type="dm",
            ),
            text=text,
            message_type=MessageType.PHOTO if image_urls else MessageType.TEXT,
            raw_message=body,
            message_id=msg_id,
            media_urls=image_urls,
            timestamp=datetime.now(tz=timezone.utc),
        )
        await self.handle_message(event)

    # ------------------------------------------------------------------
    # Group message handler
    # ------------------------------------------------------------------

    async def _handle_group_message(
        self,
        body: Dict[str, Any],
        msg_id: str,
        raw_text: str,
        image_urls: List[str],
        sender_id: str,
        sender_name: str,
    ) -> None:
        group_id = str(body.get("group_id", ""))
        if not group_id or not sender_id:
            return

        # Access check
        if not self._is_group_allowed(group_id, sender_id):
            logger.info("[%s] 🚫 Group rejected (policy=%s): group=%s sender=%s(%s)",
                self._log_tag, self._group_policy, group_id, sender_name or "?", sender_id)
            return

        text = strip_cq_tags(raw_text).strip()

        # Determine if this message should trigger a reply
        should_reply = False
        skip_reason = ""

        if group_id in self._reply_all_groups:
            # This group is configured to reply to ALL messages
            should_reply = True
        elif self._require_at and self._self_id:
            # Only reply if @mentioned
            at_targets = extract_at_targets(raw_text)
            if self._self_id in at_targets:
                should_reply = True
                # Remove the @mention from text for cleaner prompt
                text = re.sub(
                    rf"\[CQ:at,qq={re.escape(self._self_id)}\]\s*",
                    "",
                    raw_text,
                )
                text = strip_cq_tags(text).strip()
            else:
                skip_reason = f"not @mentioned (at_targets={at_targets})"
        elif not self._require_at:
            # require_at is false — reply to all
            should_reply = True

        if not should_reply:
            logger.info("[%s] 🔇 Group msg skipped: group=%s sender=%s(%s) reason=%s text=%.60s",
                self._log_tag, group_id, sender_name or "?", sender_id,
                skip_reason, text.replace("\n", " "))
            return

        if not text and not image_urls:
            return

        self._chat_type_map[group_id] = "group"

        preview = text[:80].replace("\n", " ")
        logger.info("[%s] 📢 Group from %s(%s) in %s: \"%s\"%s",
            self._log_tag,
            sender_name or "?", sender_id, group_id,
            preview,
            f" + {len(image_urls)} image(s)" if image_urls else "",
        )

        event = MessageEvent(
            source=self.build_source(
                chat_id=group_id,
                user_id=sender_id,
                user_name=sender_name or None,
                chat_type="group",
            ),
            text=text,
            message_type=MessageType.PHOTO if image_urls else MessageType.TEXT,
            raw_message=body,
            message_id=msg_id,
            media_urls=image_urls,
            timestamp=datetime.now(tz=timezone.utc),
        )
        await self.handle_message(event)

    # ------------------------------------------------------------------
    # Outbound messaging — NapCat HTTP API
    # ------------------------------------------------------------------

    async def send(
        self,
        chat_id: str,
        content: str,
        reply_to: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> SendResult:
        """Send a text message via NapCat HTTP API."""
        del metadata

        if not content or not content.strip():
            return SendResult(success=True)

        formatted = self.format_message(content)
        chunks = self.truncate_message(formatted, self.MAX_MESSAGE_LENGTH)

        last_result = SendResult(success=False, error="No chunks")
        for chunk in chunks:
            last_result = await self._send_text_chunk(chat_id, chunk, reply_to)
            if not last_result.success:
                break
            reply_to = None
        return last_result

    async def _send_text_chunk(
        self,
        chat_id: str,
        content: str,
        reply_to: Optional[str] = None,
    ) -> SendResult:
        """Send a single text chunk to the right endpoint."""
        chat_type = self._guess_chat_type(chat_id)

        try:
            if chat_type == "private":
                result = await self._api_send_private_msg(chat_id, content)
            else:
                result = await self._api_send_group_msg(chat_id, content, reply_to)

            if result.success:
                preview = content[:60].replace("\n", " ")
                logger.info("[%s] 📤 Sent %s → %s: \"%s\"",
                    self._log_tag, chat_type, chat_id, preview)
            else:
                logger.warning("[%s] ❌ Send failed %s → %s: %s",
                    self._log_tag, chat_type, chat_id, result.error)
            return result
        except Exception as exc:
            logger.error("[%s] ❌ Send exception %s → %s: %s",
                self._log_tag, chat_type, chat_id, exc)
            return SendResult(success=False, error=str(exc))

    async def _api_send_private_msg(
        self, user_id: str, text: str
    ) -> SendResult:
        resp = await self._http_client.post(
            f"{self._napcat_url}/send_private_msg",
            json={
                "user_id": int(user_id),
                "message": [{"type": "text", "data": {"text": text}}],
            },
        )
        data = resp.json()
        if data.get("status") == "ok":
            msg_id = str(data.get("data", {}).get("message_id", uuid.uuid4().hex[:12]))
            return SendResult(success=True, message_id=msg_id)
        return SendResult(success=False, error=data.get("wording", str(data)))

    async def _api_send_group_msg(
        self, group_id: str, text: str, reply_to: Optional[str] = None
    ) -> SendResult:
        payload: Dict[str, Any] = {
            "group_id": int(group_id),
            "message": [{"type": "text", "data": {"text": text}}],
        }
        resp = await self._http_client.post(
            f"{self._napcat_url}/send_group_msg",
            json=payload,
        )
        data = resp.json()
        if data.get("status") == "ok":
            msg_id = str(data.get("data", {}).get("message_id", uuid.uuid4().hex[:12]))
            return SendResult(success=True, message_id=msg_id)
        return SendResult(success=False, error=data.get("wording", str(data)))

    # ------------------------------------------------------------------
    # Media sending
    # ------------------------------------------------------------------

    async def send_image(
        self,
        chat_id: str,
        image_url: str,
        caption: Optional[str] = None,
        reply_to: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> SendResult:
        del metadata
        chat_type = self._guess_chat_type(chat_id)

        try:
            payload: Dict[str, Any] = {
                "message": [{"type": "image", "data": {"file": image_url}}],
            }
            if caption:
                payload["message"].insert(0, {"type": "text", "data": {"text": caption}})

            endpoint = (
                "/send_private_msg"
                if chat_type == "private"
                else "/send_group_msg"
            )
            target_key = "user_id" if chat_type == "private" else "group_id"
            payload[target_key] = int(chat_id)

            resp = await self._http_client.post(
                f"{self._napcat_url}{endpoint}", json=payload
            )
            data = resp.json()
            if data.get("status") == "ok":
                msg_id = str(data.get("data", {}).get("message_id", ""))
                return SendResult(success=True, message_id=msg_id)
            return SendResult(success=False, error=data.get("wording", "unknown"))
        except Exception as exc:
            return SendResult(success=False, error=str(exc))

    # ------------------------------------------------------------------
    # Format
    # ------------------------------------------------------------------

    def format_message(self, content: str) -> str:
        """Strip markdown from content — OneBot sends plain text."""
        return strip_markdown(content)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _guess_chat_type(self, chat_id: str) -> str:
        if chat_id in self._chat_type_map:
            return self._chat_type_map[chat_id]
        return "private"

    async def get_chat_info(self, chat_id: str) -> Dict[str, Any]:
        """Return chat info based on chat type heuristics."""
        chat_type = self._guess_chat_type(chat_id)
        return {
            "name": chat_id,
            "type": "group" if chat_type == "group" else "dm",
        }

    def _is_duplicate(self, msg_id: str) -> bool:
        now = time.time()
        if len(self._seen_messages) > DEDUP_MAX_SIZE:
            cutoff = now - DEDUP_WINDOW_SECONDS
            self._seen_messages = {
                k: v for k, v in self._seen_messages.items() if v > cutoff
            }
        if msg_id in self._seen_messages:
            return True
        self._seen_messages[msg_id] = now
        return False

    # ------------------------------------------------------------------
    # Access control
    # ------------------------------------------------------------------

    def _is_dm_intake_allowed(self, user_id: str) -> bool:
        principal = str(user_id or "").strip()
        if not principal:
            return False
        if self._dm_policy == "disabled":
            return False
        if self._dm_policy == "allowlist":
            return self._entry_matches(self._allow_from, principal)
        if self._dm_policy == "pairing":
            return True
        if self._dm_policy == "open":
            return _check_all_allowed("NAPCAT_ALLOW_ALL_USERS")
        return False

    def _is_group_allowed(self, group_id: str, user_id: str) -> bool:
        if self._group_policy == "disabled":
            return False
        if self._group_policy == "allowlist":
            return self._entry_matches(self._group_allow_from, group_id)
        if self._group_policy == "pairing":
            return False
        if self._group_policy == "open":
            return _check_all_allowed("NAPCAT_ALLOW_ALL_USERS")
        return False

    @staticmethod
    def _entry_matches(entries: List[str], target: str) -> bool:
        normalized = str(target).strip().lower()
        for entry in entries:
            e = str(entry).strip().lower()
            if e == "*" or e == normalized:
                return True
        return False


def _check_all_allowed(env_name: str) -> bool:
    if os.getenv("GATEWAY_ALLOW_ALL_USERS", "").lower() in {"true", "1", "yes"}:
        return True
    return os.getenv(env_name, "").lower() in {"true", "1", "yes"}
