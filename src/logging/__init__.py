"""Minimal stdlib logging shim (always logs to stderr so stdio MCP stays clean)."""

from __future__ import annotations

import logging
import sys

_LOGGER_NAME = "xiaodesk"
_configured = False


def setup_logging(level: str = "INFO") -> logging.Logger:
    global _configured
    logger = logging.getLogger(_LOGGER_NAME)
    numeric = getattr(logging, str(level or "INFO").upper(), logging.INFO)
    logger.setLevel(numeric)
    if not _configured:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(
            logging.Formatter(
                "[%(asctime)s] [%(levelname)s] %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        logger.addHandler(handler)
        logger.propagate = False
        _configured = True
    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    if not _configured:
        setup_logging()
    return logging.getLogger(_LOGGER_NAME if not name else f"{_LOGGER_NAME}.{name}")
