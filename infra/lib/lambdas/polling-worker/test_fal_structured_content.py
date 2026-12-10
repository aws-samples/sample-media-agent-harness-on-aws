"""fal's check_job answer is read over every level it carries: its status is in the text, not in structuredContent.

Since fal's MCP server added its media-viewer app (2026-11-06) a check_job result carries the job twice: the text
block's JSON (status, result, what the model reads) and a top-level ``structuredContent`` for the app, which has NO
status. The worker always preferred ``structuredContent`` and took it whole, so every poll of a finished or running
fal job read "status response has no recognisable status field; keys=[assets, endpoint_id, job_presentation,
request_id]" and struck it out FAILED. ``gateway_invoker.answer_payload`` now merges the levels and no level hides
another's status.

The answers below are that real shape (long hint strings trimmed).

Run with: cd agent && uv run --extra dev pytest -q ../infra/lib/lambdas/polling-worker/test_fal_structured_content.py
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))

import gateway_invoker  # noqa: E402
import handler  # noqa: E402

JOB = "01a1b2c6-abb0-7900-a47b-60ea62903aed"
EP = "minimax/h3-max/text-to-video"
QUEUE = f"https://queue.fal.run/minimax/h3-max/requests/{JOB}"
VIDEO = "https://d1136r02jkm2w0.cloudfront.net/artifacts/external/8b7e729ce3587846e62a5feb.mp4"


def _viewer(state, assets):
    return {"assets": assets, "endpoint_id": EP, "request_id": JOB,
            "job_presentation": {"state": state, "mode": "explicit", "resource_uri": "ui://fal/media-viewer/v16.html"}}


COMPLETED = {
    "content": [{"type": "text", "text": json.dumps({
        "status": "COMPLETED", "has_result": True, "waited_seconds": 2, "request_id": JOB,
        "status_url": f"{QUEUE}/status", "response_url": QUEUE, "cancel_url": f"{QUEUE}/cancel", "endpoint_id": EP,
        "hint": "The job is COMPLETED and its result is included.",
        "result": {"video": {"url": VIDEO, "content_type": "video/mp4", "file_size": 6813526}},
        "media": [{"url": VIDEO, "json_path": "result.video.url", "media_type": "video", "content_type": "video/mp4"}],
    })}],
    "structuredContent": _viewer("available", [{"url": VIDEO, "media_type": "video", "content_type": "video/mp4"}]),
    "isError": False,
}
RUNNING = {
    "content": [{"type": "text", "text": json.dumps({
        "status": "IN_PROGRESS", "has_result": False, "waited_seconds": 39, "request_id": JOB,
        "status_url": f"{QUEUE}/status", "response_url": QUEUE, "cancel_url": f"{QUEUE}/cancel",
    })}],
    "structuredContent": _viewer("pending", []),
    "isError": False,
}


class _Reg:
    def __init__(self):
        self.terminal, self.active, self.errors, self.notes = None, [], [], []

    def set_terminal(self, job_id, **kw):
        self.terminal = {"job_id": job_id, **kw}

    def set_active_status(self, job_id, status, expected_status):
        self.active.append(status)
        return True

    def bump_error(self, job_id, message):
        self.errors.append(message)
        return 1

    def note_error(self, job_id, message):
        self.notes.append(message)


def _fal_job():
    return {"jobId": JOB, "actorId": "a", "gatewayId": "harness-user-mcp", "statusTool": "usr___check_job",
            "resultsTool": "usr___get_job_result", "resultsGatewayId": "harness-user-mcp", "status": "RUNNING",
            "endpointId": "minimax/h3-max", "trioId": "fal|job"}


def _invoke(monkeypatch, result):
    """``invoke_status_tool`` end to end, with the gateway answering ``result`` to tools/call."""
    monkeypatch.setattr(gateway_invoker, "_resolve_gateway_descriptor", lambda *a, **k: {
        "url": "https://gw.example/mcp", "auth_type": "jwt",
        "auth_config": {"token_endpoint": "https://t", "client_id": "c", "client_secret_arn": "arn:s"}})
    monkeypatch.setattr(gateway_invoker, "_resolve_client_secret", lambda *a, **k: "s")
    monkeypatch.setattr(gateway_invoker, "_fetch_oauth_token", lambda **k: "tok")

    def post(url, body, headers=None):
        if body.get("method") == "tools/call":
            return 200, {}, {"jsonrpc": "2.0", "id": "call-1", "result": result}
        return 200, {"mcp-session-id": "sess-1"}, {}
    monkeypatch.setattr(gateway_invoker, "_http_json_post", post)
    return gateway_invoker.invoke_status_tool(
        gateway_id="harness-user-mcp", status_tool="usr___check_job", job_id=JOB, actor_id="a",
        gateway_registry_table=object(), secrets_client=object(), endpoint_id="minimax/h3-max")


@pytest.mark.parametrize("result,status", [(COMPLETED, "SUCCEEDED"), (RUNNING, "RUNNING")])
def test_the_status_tool_answer_keeps_the_texts_status_and_the_viewers_keys(monkeypatch, result, status):
    payload = _invoke(monkeypatch, result)
    assert handler._normalize_status(payload) == status
    assert "job_presentation" in payload and payload["request_id"] == JOB


def test_a_completed_fal_job_with_its_app_settles_succeeded(monkeypatch):
    monkeypatch.setattr(handler, "_publish_job_result", lambda *a, **k: "jobs/x/result.json")
    reg = _Reg()
    handler.reconcile(_fal_job(), _invoke(monkeypatch, COMPLETED), registry=reg)
    assert reg.errors == [] and reg.notes == []
    assert reg.terminal["status"] == "SUCCEEDED"
    assert any(u.endswith("8b7e729ce3587846e62a5feb.mp4") for u in reg.terminal["artifact_urls"])


def test_a_running_fal_job_with_its_app_stays_running(monkeypatch):
    reg = _Reg()
    handler.reconcile(_fal_job(), _invoke(monkeypatch, RUNNING), registry=reg)
    assert reg.errors == [] and reg.notes == [] and reg.terminal is None
    assert reg.active == ["RUNNING"]


def test_a_structured_status_still_wins_and_a_lone_level_is_read_as_before():
    # Both levels carry a status: structuredContent's own is kept (it is the newer, typed form).
    both = {"content": [{"type": "text", "text": '{"status": "IN_PROGRESS"}'}],
            "structuredContent": {"status": "COMPLETED", "request_id": JOB}}
    assert gateway_invoker.answer_payload(both)["status"] == "COMPLETED"
    # A transport "ok" on one level never hides a job's state on the other.
    ok = {"content": [{"type": "text", "text": '{"status": "FAILED", "request_id": "r"}'}],
          "structuredContent": {"status": "ok"}}
    assert gateway_invoker.answer_payload(ok)["status"] == "FAILED"
    # Only structuredContent, or only a text object: that object, as before.
    assert gateway_invoker.answer_payload({"structuredContent": {"status": "COMPLETED"}}) == {"status": "COMPLETED"}
    assert gateway_invoker.answer_payload(
        {"content": [{"type": "text", "text": '{"status": "IN_QUEUE"}'}]}) == {"status": "IN_QUEUE"}
    # Neither: None, and the invoker surfaces the raw envelope (a broken contract that still strikes).
    assert gateway_invoker.answer_payload({"content": [{"type": "text", "text": "Job not found"}]}) is None


def test_an_envelope_inside_the_text_is_unwrapped():
    inner = {"structuredContent": {"request_id": JOB}, "content": [], "isError": False, "status": "COMPLETED"}
    payload = gateway_invoker.answer_payload({"content": [{"type": "text", "text": json.dumps(inner)}]})
    assert payload == {"status": "COMPLETED", "request_id": JOB}


def test_the_worker_reads_answers_with_the_layers_one_implementation():
    """One reading for both Lambdas: the plan chainer's invoker imports the same function from the layer."""
    import mcp_answer

    assert gateway_invoker.answer_payload is mcp_answer.answer_payload
