"""One reading of an MCP ``tools/call`` result's JSON object, shared by the polling worker and the plan chainer.

Both Lambdas call gateway tools over raw JSON-RPC (their own ``gateway_invoker``) and must read the answer the same
way; the chainer's results fetch and the worker's status poll both took ``structuredContent`` WHOLE when present. fal's
check_job (since its media-viewer app, 2026-11-06) carries its status and result in the text block's JSON and a
``structuredContent`` of only ``{assets, endpoint_id, job_presentation, request_id}`` for the app, so the worker struck
finished jobs out ("no recognisable status field") and a plan step stored the viewer's keys instead of its result.

Shipped in the result-resolution layer (one copy, mounted at /opt/python in both Lambdas) rather than duplicated into
each bundle. The module name is unique for the same reason ``result_resolution``'s is: both bundles define
``handler`` and ``gateway_invoker``. Standard library only.
"""
from __future__ import annotations

import json
from typing import Any
#: The keys a job's status is read under (the polling worker's ``handler._STATUS_KEYS``).
_STATUS_KEYS = ("status", "state", "job_status", "queue_status")

#: An MCP result's own envelope keys: never part of the job's answer.
_ENVELOPE = frozenset({"structuredContent", "content", "isError", "_meta"})


def _says_more(value: Any) -> bool:
    """A status value that says something about the job: a non-empty string other than the transport's "ok"."""
    return isinstance(value, str) and value.strip() != "" and value.strip().upper() != "OK"


def _merge(outer: dict, inner: dict) -> dict:
    """``inner`` over ``outer``, never losing a status: under each status key, ``outer``'s value stays where ``inner``
    has none, or only the transport's "ok", and ``outer``'s says more. So a level that carries no status (fal's
    media-viewer structuredContent) never hides the status another level carries, and an "ok" never hides a "FAILED"."""
    merged = {**outer, **inner}
    for key in _STATUS_KEYS:
        if not _says_more(inner.get(key)) and _says_more(outer.get(key)):
            merged[key] = outer[key]
    return merged


def _unwrap(obj: dict) -> dict:
    """An object that is itself an MCP envelope: its ``structuredContent`` merged over its other keys."""
    inner = obj.get("structuredContent")
    outer = {k: v for k, v in obj.items() if k not in _ENVELOPE}
    if isinstance(inner, dict):
        return _merge(outer, inner)
    return outer if "structuredContent" in obj else obj


def answer_payload(result: Any) -> "dict | None":
    """The JSON object an MCP ``tools/call`` result carries, over EVERY level it carries one, or ``None``.

    The levels: the first text block that parses to an object (an MCP envelope inside it is unwrapped, its
    ``structuredContent`` merged over its other keys), and the result's own ``structuredContent``, merged over the
    text's. A level never hides another's status (:func:`_merge`). Before this both Lambdas took ``structuredContent``
    WHOLE whenever it was present (the polling worker and the plan chainer alike), so fal's check_job answer, whose structuredContent is its media viewer's
    ``{assets, endpoint_id, job_presentation, request_id}`` with no status, read as status-less."""
    if not isinstance(result, dict):
        return None
    text = None
    content = result.get("content")
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        if block.get("type", "text") == "text" and isinstance(block.get("text"), str):
            try:
                parsed = json.loads(block["text"])
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(parsed, dict):
                text = _unwrap(parsed)
                break
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return _merge(text, structured) if text is not None else structured
    return text
