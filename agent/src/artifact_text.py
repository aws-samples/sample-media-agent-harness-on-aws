"""Shared rules for ``artifact(operation='upload', text=...)``: a TEXT file uploaded as plain UTF-8.

Used by the artifact tool in BOTH the main agent (``main.py``) and the task / plan-node agent
(``task_agent.py``). The tool itself is duplicated across those two files; its bound and its error
texts live here once, as ``artifact_import`` does for the import fetch, so the pair cannot drift.

Why ``text`` exists: ``upload`` took only base64, and a model cannot base64-encode text by hand
reliably, so a chat could not write a 9-14 KB hand-off note inline ("the only upload tool takes
hand-encoded base64 for files under about 12 KB"), and three that tried stopped at the output-token
limit (customer install 2026-11-24). Plain text costs one output token per few characters instead.
"""
from __future__ import annotations

import json
from typing import Optional

# ~8K output tokens, half the default per-response cap (model.factory.DEFAULT_MAX_TOKENS 16384).
MAX_INLINE_UPLOAD_TEXT_CHARS = 32768

# The content type of a text upload whose extension names none.
DEFAULT_TEXT_CONTENT_TYPE = "text/plain; charset=utf-8"

# Appended to the base64 too-large remedy, so a text file is steered to `text` rather than a sandbox run.
BASE64_TEXT_HINT = "Text (a note, JSON, Markdown) goes as `text`, not base64. "


def upload_text_error(text: str, data_b64: str, bucket: str, full_key: str) -> Optional[str]:
    """The JSON error an ``upload`` with ``text`` is refused with, or ``None`` when it may be written.

    Refused: ``text`` together with ``data_b64`` (which one is the file?), and ``text`` over
    ``MAX_INLINE_UPLOAD_TEXT_CHARS``. The remedy names code_interpreter only where it exists: a
    generation plan node has none, so it is offered as one option among those that always work."""
    if text and data_b64:
        return json.dumps({"error": "upload takes `text` (plain UTF-8) OR `data_b64`, not both"})
    if len(text or "") > MAX_INLINE_UPLOAD_TEXT_CHARS:
        return json.dumps({"error": (
            f"INLINE_UPLOAD_TOO_LARGE: this text is {len(text)} characters; inline text is capped at "
            f"{MAX_INLINE_UPLOAD_TEXT_CHARS} (the model writes every character as output). Shorten it (point to "
            "files by their s3:// key instead of copying their contents), split it into several files, or, where "
            f"code_interpreter is available, have it write the file to s3://{bucket}/{full_key} and adopt it.")})
    return None
