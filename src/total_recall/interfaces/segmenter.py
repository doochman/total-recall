"""
total_recall/interfaces/segmenter.py — Segmenter protocol + default backend.

A Segmenter turns a raw text string into a list of Segments — discrete
addressable units that each get their own embedding, codec, and index entry.

Default backend: ParagraphSegmenter
  Splits on blank lines first, then on sentence-final punctuation for
  paragraphs longer than 400 chars.  Zero dependencies.

Alt backend (Sprint 2): TreeSitterSegmenter
  Uses tree-sitter to parse AST nodes (functions, classes, docstrings)
  and populates Segment.metadata with {lang, file, symbol, start_line,
  end_line}.  Registered via TOTAL_RECALL_SEGMENTER env var.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@dataclass
class Segment:
    """One addressable unit produced by a Segmenter."""

    text: str
    span: tuple[int, int]  # (start, end) char offsets in the original text
    metadata: dict = field(default_factory=dict)


@runtime_checkable
class Segmenter(Protocol):
    """Protocol: text → list[Segment]."""

    def segment(self, text: str, metadata: dict | None = None) -> list[Segment]:
        ...


class ParagraphSegmenter:
    """
    Default segmenter.  Behaviour-preserving equivalent of the implicit
    chunking in MemoryStore.remember(): split on blank lines, then on
    sentence boundaries for long paragraphs.

    Conformance: ParagraphSegmenter satisfies the Segmenter Protocol.
    """

    _PARA_SEP = re.compile(r"\n\s*\n")
    _SENT_END = re.compile(r"(?<=[.!?])\s+")
    _MIN_LEN = 10
    _LONG_PARA = 400

    def segment(self, text: str, metadata: dict | None = None) -> list[Segment]:
        meta = metadata or {}
        if not text.strip():
            return []

        segments: list[Segment] = []
        offset = 0

        for raw_para in self._PARA_SEP.split(text):
            if not raw_para.strip():
                offset += len(raw_para) + 2
                continue

            # Locate the paragraph within the original text
            para_start = text.find(raw_para, offset)
            if para_start == -1:
                para_start = offset

            stripped = raw_para.strip()
            # Adjust start to skip leading whitespace inside the paragraph
            local_ws = len(raw_para) - len(raw_para.lstrip())
            start = para_start + local_ws

            if len(stripped) > self._LONG_PARA:
                # Split long paragraphs at sentence boundaries
                sent_offset = start
                for raw_sent in self._SENT_END.split(stripped):
                    s = raw_sent.strip()
                    if len(s) >= self._MIN_LEN:
                        segments.append(
                            Segment(
                                text=s,
                                span=(sent_offset, sent_offset + len(s)),
                                metadata=dict(meta),
                            )
                        )
                    sent_offset += len(raw_sent) + 1  # +1 for the split space
            elif len(stripped) >= self._MIN_LEN:
                segments.append(
                    Segment(
                        text=stripped,
                        span=(start, start + len(stripped)),
                        metadata=dict(meta),
                    )
                )

            offset = para_start + len(raw_para) + 2

        if not segments:
            stripped = text.strip()
            if stripped:
                segments.append(
                    Segment(text=stripped, span=(0, len(text)), metadata=dict(meta))
                )

        return segments
