"""NapCat / OneBot v11 shared constants."""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Adapter version
# ---------------------------------------------------------------------------

NAPCAT_VERSION = "1.0.0"

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------

DEFAULT_HTTP_HOST = "0.0.0.0"
DEFAULT_HTTP_PORT = 8880
DEFAULT_NAPCHAT_API_URL = "http://127.0.0.1:3000"
DEFAULT_API_TIMEOUT = 30.0
MAX_MESSAGE_LENGTH = 4000
DEDUP_WINDOW_SECONDS = 300
DEDUP_MAX_SIZE = 1000

# ---------------------------------------------------------------------------
# OneBot v11 event post_type values
# ---------------------------------------------------------------------------

POST_TYPE_MESSAGE = "message"
POST_TYPE_NOTICE = "notice"
POST_TYPE_REQUEST = "request"

# ---------------------------------------------------------------------------
# OneBot v11 message_type values
# ---------------------------------------------------------------------------

MESSAGE_TYPE_PRIVATE = "private"
MESSAGE_TYPE_GROUP = "group"

# ---------------------------------------------------------------------------
# OneBot v11 sub_type values
# ---------------------------------------------------------------------------

SUB_TYPE_NORMAL = "normal"
SUB_TYPE_FRIEND = "friend"
SUB_TYPE_GROUP = "group"
