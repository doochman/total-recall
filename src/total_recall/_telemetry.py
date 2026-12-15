"""
total_recall._telemetry — Structured logging and optional OpenTelemetry tracing
================================================================================

Provides trace IDs and structured log emission for the MCP server layer,
closing the observability gap (assessment.html Con #18).

Features
--------
  1. Trace IDs on every MCP tool call (UUID, propagated via thread-local)
  2. Structured JSON log output when TOTAL_RECALL_LOG_FORMAT=json
  3. Optional OpenTelemetry spans when opentelemetry-sdk is installed

Configuration (environment variables)
--------------------------------------
  TOTAL_RECALL_LOG_FORMAT=json      Emit logs as JSON lines (default: text)
  TOTAL_RECALL_LOG_LEVEL=DEBUG      Log level (default: INFO)
  TOTAL_RECALL_OTEL_ENDPOINT=...    OTLP gRPC or HTTP endpoint for traces
                                    e.g. http://localhost:4317
                                    If unset, OTel is disabled.

Usage in server.py
------------------
  from total_recall._telemetry import start_trace, end_trace, get_trace_id

  trace_id = start_trace("search_memories", {"query": query, "k": k})
  try:
      result = ...
      end_trace(trace_id, status="ok", result_count=len(result))
  except Exception as exc:
      end_trace(trace_id, status="error", error=str(exc))
      raise

Structured log output (JSON format)
-------------------------------------
  {"ts": 1748764800.0, "level": "INFO", "trace_id": "abc123", "tool": "search_memories",
   "event": "tool_start", "args": {"query": "RFC encoder", "k": 5}}
  {"ts": 1748764800.02, "level": "INFO", "trace_id": "abc123", "tool": "search_memories",
   "event": "tool_end", "status": "ok", "result_count": 5, "duration_ms": 18.4}
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Generator

# ── Configuration ─────────────────────────────────────────────────────────────
_LOG_FORMAT   = os.environ.get("TOTAL_RECALL_LOG_FORMAT", "text").lower()
_LOG_LEVEL    = os.environ.get("TOTAL_RECALL_LOG_LEVEL", "INFO").upper()
_OTEL_ENDPOINT = os.environ.get("TOTAL_RECALL_OTEL_ENDPOINT", "").strip()

# ── Logger setup ──────────────────────────────────────────────────────────────
_log = logging.getLogger("total_recall.mcp")

if _LOG_FORMAT == "json" and not _log.handlers:
    _handler = logging.StreamHandler()
    _handler.setLevel(_LOG_LEVEL)
    # Minimal formatter — JSON is emitted manually via _emit()
    _handler.setFormatter(logging.Formatter("%(message)s"))
    _log.addHandler(_handler)
    _log.propagate = False

# ── Optional OpenTelemetry ────────────────────────────────────────────────────
_otel_tracer: Any = None

if _OTEL_ENDPOINT:
    try:
        from opentelemetry import trace as _otel_trace  # type: ignore[import-not-found]
        from opentelemetry.sdk.trace import TracerProvider  # type: ignore[import-not-found]
        from opentelemetry.sdk.trace.export import BatchSpanProcessor  # type: ignore[import-not-found]
        from opentelemetry.sdk.trace.export.otlp.proto.grpc.trace_exporter import (  # type: ignore[import-not-found]
            OTLPSpanExporter,
        )

        _provider = TracerProvider()
        _exporter = OTLPSpanExporter(endpoint=_OTEL_ENDPOINT, insecure=True)
        _provider.add_span_processor(BatchSpanProcessor(_exporter))
        _otel_trace.set_tracer_provider(_provider)
        _otel_tracer = _otel_trace.get_tracer("total_recall.mcp")
        _log.info("OpenTelemetry tracing enabled → %s", _OTEL_ENDPOINT)
    except ImportError:
        pass  # opentelemetry-sdk not installed; traces silently disabled

# ── Thread-local trace context ────────────────────────────────────────────────
_local = threading.local()


def get_trace_id() -> str | None:
    """Return the trace ID of the current tool call, or None if outside a trace."""
    return getattr(_local, "trace_id", None)


def _emit(level: str, trace_id: str, event: str, **fields: Any) -> None:
    """Emit a structured log event."""
    if _LOG_FORMAT == "json":
        record = {
            "ts":       round(time.time(), 3),
            "level":    level,
            "trace_id": trace_id,
            "event":    event,
            **fields,
        }
        _log.log(
            getattr(logging, level, logging.INFO),
            json.dumps(record, default=str),
        )
    else:
        parts = [f"[{trace_id[:8]}]", event]
        for k, v in fields.items():
            parts.append(f"{k}={v!r}")
        _log.log(
            getattr(logging, level, logging.INFO),
            " ".join(parts),
        )


# ── Trace lifecycle ───────────────────────────────────────────────────────────

class TraceSpan:
    """Active trace span.  Created by start_trace(); finished by end_trace()."""

    __slots__ = ("id", "tool", "_start", "_otel_span", "_otel_ctx")

    def __init__(self, trace_id: str, tool_name: str) -> None:
        self.id         = trace_id
        self.tool       = tool_name
        self._start     = time.perf_counter()
        self._otel_span = None
        self._otel_ctx  = None

    def finish(self, *, status: str = "ok", **fields: Any) -> None:
        duration_ms = round((time.perf_counter() - self._start) * 1000, 2)
        _emit(
            "ERROR" if status == "error" else "INFO",
            self.id,
            "tool_end",
            tool=self.tool,
            status=status,
            duration_ms=duration_ms,
            **fields,
        )
        if self._otel_span is not None:
            try:
                from opentelemetry.trace import StatusCode  # type: ignore[import-not-found]
                self._otel_span.set_status(
                    StatusCode.ERROR if status == "error" else StatusCode.OK
                )
                self._otel_span.end()
                self._otel_ctx.__exit__(None, None, None)
            except Exception:
                pass


def start_trace(tool_name: str, args: dict[str, Any] | None = None) -> TraceSpan:
    """
    Begin a new trace span for an MCP tool call.

    Parameters
    ----------
    tool_name : Name of the MCP tool being called.
    args      : Tool arguments (logged; sensitive values should be omitted).

    Returns a TraceSpan that must be finished with span.finish().
    """
    trace_id = str(uuid.uuid4())
    _local.trace_id = trace_id

    # Sanitise args for logging (truncate large strings, drop embeddings)
    safe_args: dict[str, Any] = {}
    for k, v in (args or {}).items():
        if isinstance(v, str) and len(v) > 200:
            safe_args[k] = v[:200] + "…"
        elif isinstance(v, (list, dict)) and len(str(v)) > 300:
            safe_args[k] = f"<{type(v).__name__} len={len(v)}>"
        else:
            safe_args[k] = v

    _emit("INFO", trace_id, "tool_start", tool=tool_name, args=safe_args)

    span = TraceSpan(trace_id, tool_name)

    if _otel_tracer is not None:
        try:
            ctx = _otel_tracer.start_as_current_span(
                f"mcp.{tool_name}",
                attributes={"tool": tool_name, "trace_id": trace_id},
            )
            span._otel_ctx = ctx
            span._otel_span = ctx.__enter__()
        except Exception:
            pass

    return span


@contextmanager
def trace(
    tool_name: str,
    args: dict[str, Any] | None = None,
) -> Generator[TraceSpan, None, None]:
    """
    Context manager that creates and finishes a trace span automatically.

    Example
    -------
      with trace("search_memories", {"query": q, "k": k}) as span:
          results = store.search(q, k=k)
          # span is finished automatically on exit
    """
    span = start_trace(tool_name, args)
    try:
        yield span
        span.finish(status="ok")
    except Exception as exc:
        span.finish(status="error", error=str(exc)[:200])
        raise
    finally:
        _local.trace_id = None
