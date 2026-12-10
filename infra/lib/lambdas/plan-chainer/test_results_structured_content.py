"""A plan step's job result is read over every level fal's answer carries: never the media viewer's keys alone.

Since fal's MCP server added its media-viewer app (2026-11-06), a finished job's answer carries the job twice: the
text block's JSON (status, the result with its video url, what the model reads) and a top-level ``structuredContent``
for the app with only ``{assets, endpoint_id, job_presentation, request_id}``. The chainer's gateway invoker preferred
``structuredContent`` and took it WHOLE, so the mechanical results fetch stored the viewer's keys as the step's result
and the next step was handed no result at all. It now reads the answer as the polling worker does
(``mcp_answer.answer_payload``, one copy in the result-resolution layer).

The answer below is fal's real shape (long hint strings trimmed).
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

HERE = Path(__file__).resolve().parent
REGION = "us-west-2"
SID = "c0ffee00-1111-2222-3333-777777777777"
PLAN = "p-fal-result"
BUCKET = "skills-bkt"
JOB = "01a1b2c6-abb0-7900-a47b-60ea62903aed"
EP = "minimax/h3-max/text-to-video"
QUEUE = f"https://queue.fal.run/minimax/h3-max/requests/{JOB}"
VIDEO = "https://d1136r02jkm2w0.cloudfront.net/artifacts/external/8b7e729ce3587846e62a5feb.mp4"

for _k, _v in (("JOB_REGISTRY_TABLE", "job-registry"), ("PLAN_STATE_TABLE", "plan-state"),
               ("GATEWAY_REGISTRY_TABLE", "t"), ("SKILLS_S3_BUCKET", BUCKET),
               ("TASK_AGENT_RUNTIME_ARN", "arn:aws:bedrock-agentcore:us-west-2:1:runtime/task")):
    os.environ.setdefault(_k, _v)
_spec = importlib.util.spec_from_file_location("_ch_results_structured", HERE / "handler.py")
pc = importlib.util.module_from_spec(_spec)
sys.modules["_ch_results_structured"] = pc
_spec.loader.exec_module(pc)

import gateway_invoker  # noqa: E402  (the chainer's own: the one its handler imported)
import mcp_answer  # noqa: E402

COMPLETED = {
    "content": [{"type": "text", "text": json.dumps({
        "status": "COMPLETED", "has_result": True, "waited_seconds": 2, "request_id": JOB,
        "status_url": f"{QUEUE}/status", "response_url": QUEUE, "cancel_url": f"{QUEUE}/cancel", "endpoint_id": EP,
        "hint": "The job is COMPLETED and its result is included.",
        "result": {"video": {"url": VIDEO, "content_type": "video/mp4", "file_size": 6813526}},
        "media": [{"url": VIDEO, "json_path": "result.video.url", "media_type": "video", "content_type": "video/mp4"}],
    })}],
    "structuredContent": {
        "assets": [{"url": VIDEO, "media_type": "video", "content_type": "video/mp4"}],
        "endpoint_id": EP, "request_id": JOB,
        "job_presentation": {"state": "available", "mode": "explicit", "resource_uri": "ui://fal/media-viewer/v16.html"},
    },
    "isError": False,
}


def _gateway_answers(monkeypatch, result):
    """The chainer's real ``invoke_mcp_tool``, with the gateway answering ``result`` to tools/call."""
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


def test_the_results_tool_answer_keeps_the_texts_result_and_status(monkeypatch):
    _gateway_answers(monkeypatch, COMPLETED)
    payload = gateway_invoker.invoke_mcp_tool(
        gateway_id="harness-user-mcp", tool_name="usr___get_job_result", job_id=JOB, actor_id="a",
        gateway_registry_table=object(), secrets_client=object(), endpoint_id="minimax/h3-max")
    assert payload["status"] == "COMPLETED"
    assert payload["result"]["video"]["url"] == VIDEO
    assert "job_presentation" in payload and payload["request_id"] == JOB


@pytest.fixture
def aws(monkeypatch):
    for k, v in (("AWS_ACCESS_KEY_ID", "t"), ("AWS_SECRET_ACCESS_KEY", "t"), ("AWS_DEFAULT_REGION", REGION)):
        monkeypatch.setenv(k, v)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name=REGION)
        plan = ddb.create_table(
            TableName="plan-state", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "session_id", "KeyType": "HASH"},
                       {"AttributeName": "node_id", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "session_id", "AttributeType": "S"},
                                  {"AttributeName": "node_id", "AttributeType": "S"}])
        jobs = ddb.create_table(
            TableName="job-registry", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "jobId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "jobId", "AttributeType": "S"}])
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        monkeypatch.setattr(pc, "_plan_table", plan)
        monkeypatch.setattr(pc, "_job_table", jobs)
        monkeypatch.setattr(pc, "_s3", s3)
        monkeypatch.setattr(pc, "_gateway_table", object())
        monkeypatch.setattr(pc, "SKILLS_S3_BUCKET", BUCKET)
        jobs.put_item(Item={"jobId": JOB, "resultsTool": "usr___get_job_result", "resultsGatewayId": "harness-user-mcp",
                            "gatewayId": "harness-user-mcp", "endpointId": "minimax/h3-max"})
        plan.put_item(Item={**pc._node_key(SID, PLAN, "video"), "plan_id": PLAN, "node": "video",
                            "status": "results_ready", "job_id": JOB})
        yield {"plan": plan, "s3": s3}


def test_a_plan_step_stores_fals_result_not_the_viewers_keys(aws, monkeypatch):
    _gateway_answers(monkeypatch, COMPLETED)
    pc._dispatch_results_fetch(SID, PLAN, "actor-1", "video", {"job_id": JOB, "endpoint_id": "minimax/h3-max"})
    row = aws["plan"].get_item(Key=pc._node_key(SID, PLAN, "video"))["Item"]
    assert row["status"] == "completed"
    stored = json.loads(aws["s3"].get_object(Bucket=BUCKET, Key=row["result_s3_key"])["Body"].read())
    assert stored["result"]["video"]["url"] == VIDEO and stored["status"] == "COMPLETED"
    manifest = json.loads(aws["s3"].get_object(Bucket=BUCKET, Key=f"plans/{SID}/{PLAN}/manifest.json")["Body"].read())
    assert manifest["outputs"]["video"]["value"]["result"]["video"]["url"] == VIDEO


def test_the_chainer_reads_answers_with_the_layers_one_implementation():
    assert gateway_invoker.answer_payload is mcp_answer.answer_payload
    assert Path(mcp_answer.__file__).resolve().parent.name == "python"  # the result-resolution layer's copy
