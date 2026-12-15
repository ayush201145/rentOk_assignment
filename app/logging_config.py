"""Structured application logging with automatic secret redaction."""

import json
import logging
import re
from datetime import UTC, datetime

_SECRET_PATTERNS = (
    re.compile(r"gw_[A-Za-z0-9_-]{12,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"AQ\.[0-9A-Za-z_.-]{16,}"),
    re.compile(r"(Bearer\s+)[^\s\"']+", re.IGNORECASE),
)


def redact_sensitive_text(text: str) -> str:
    """Mask API keys and Bearer credentials in log strings."""
    masked = text
    masked = _SECRET_PATTERNS[0].sub("gw_***REDACTED***", masked)
    masked = _SECRET_PATTERNS[1].sub("AIza***REDACTED***", masked)
    masked = _SECRET_PATTERNS[2].sub("AQ.***REDACTED***", masked)
    masked = _SECRET_PATTERNS[3].sub(r"\1***REDACTED***", masked)
    return masked


class SecretRedactingFilter(logging.Filter):
    """Ensure formatted log messages and exception text do not leak credentials."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_sensitive_text(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    redact_sensitive_text(a) if isinstance(a, str) else a for a in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: redact_sensitive_text(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
        return True


class JsonLogFormatter(logging.Formatter):
    """Minimal structured JSON log formatter."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_sensitive_text(record.getMessage()),
        }
        for attr in ("request_id", "key_id", "status", "http_status", "latency_ms", "error_code"):
            val = getattr(record, attr, None)
            if val is not None:
                payload[attr] = val
        if record.exc_info:
            payload["exception"] = redact_sensitive_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    """Configure root structured logging for the gateway."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter())
    handler.addFilter(SecretRedactingFilter())

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    root_logger.addHandler(handler)
