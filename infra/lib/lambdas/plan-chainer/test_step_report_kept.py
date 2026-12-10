"""A job step that started several jobs keeps its own answer when its first job's result completes it.

Customer install 2026-11-24 (plan m2c10spots): ``start__<spot>`` submitted stems, shots and diarize and named all three
execution ARNs. Its row named the first (stems), and the results fetch overwrote ``plans/<sid>/<plan>/<node>/output``
with the stems result, so every enrich step that depended on it was handed the stems job alone ("the start step's
output contains only the stems job; no shots or transcript job ids exist") and 8 failed. The step's own answer is now
kept beside its output (``step_output``) and named to its consumers.

Moto-backed, through both mechanical results fetches that overwrite the step's output: the SFN execution's own
output (``_dispatch_sfn_output_as_result``) and the results tool (``_dispatch_results_fetch``).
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
SID = "c0ffee00-1111-2222-3333-666666666666"
PLAN = "p-step-report"
BUCKET = "skills-bkt"
STEMS = "arn:aws:states:us-west-2:1:execution:m2cv6-x-audio-stem:run-1"
SHOTS = "arn:aws:states:us-west-2:1:execution:m2cv6-x-shot-segmentation:run-1"
DIAR = "arn:aws:states:us-west-2:1:execution:m2cv6-x-speech-diarization:run-1"

for _k, _v in (("JOB_REGISTRY_TABLE", "job-registry"), ("PLAN_STATE_TABLE", "plan-state"),
               ("GATEWAY_REGISTRY_TABLE", "t"), ("SKILLS_S3_BUCKET", BUCKET),
               ("TASK_AGENT_RUNTIME_ARN", "arn:aws:bedrock-agentcore:us-west-2:1:runtime/task")):
    os.environ.setdefault(_k, _v)
_spec = importlib.util.spec_from_file_location("_ch_step_report", HERE / "handler.py")
pc = importlib.util.module_from_spec(_spec)
sys.modules["_ch_step_report"] = pc
_spec.loader.exec_module(pc)

STEP_ANSWER = f"Started three jobs for the spot: stems {STEMS}, shots {SHOTS}, transcript {DIAR}."
STEMS_RESULT = {"status": "SUCCEEDED", "output_prefix": "s3://proxy/stems/run-1/"}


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
        monkeypatch.setattr(pc, "SKILLS_S3_BUCKET", BUCKET)
        # The step as the Task Agent left it: its own answer is its output, its row waits on the first job.
        s3.put_object(Bucket=BUCKET, Key=f"plans/{SID}/{PLAN}/start/output", Body=STEP_ANSWER.encode())
        plan.put_item(Item={**pc._node_key(SID, PLAN, "start"), "plan_id": PLAN, "node": "start",
                            "status": "results_ready", "job_id": STEMS,
                            "result_s3_key": f"plans/{SID}/{PLAN}/start/output"})
        yield {"plan": plan, "jobs": jobs, "s3": s3}


class _Sfn:
    def describe_execution(self, executionArn=None):
        return {"status": "SUCCEEDED", "output": json.dumps(STEMS_RESULT)}


def _sfn_complete(now):
    """The SFN-output path: the execution's own output is the step's result."""
    pc._dispatch_sfn_output_as_result(SID, PLAN, "start", STEMS, now, job_item={"jobId": STEMS})


@pytest.fixture
def sfn(aws, monkeypatch):
    monkeypatch.setattr(pc, "_sfn_client_for_arn", lambda *a, **k: _Sfn())
    return _sfn_complete


@pytest.fixture
def results_tool(aws, monkeypatch):
    """The results-tool path: a registered results tool answers with the job's result."""
    aws["jobs"].put_item(Item={"jobId": STEMS, "resultsTool": "audio-stem___get_results",
                               "resultsGatewayId": "media-workflow-gateway"})
    monkeypatch.setattr(pc, "_gateway_table", object())
    monkeypatch.setattr(pc, "invoke_mcp_tool", lambda **kw: STEMS_RESULT)

    def complete(now):
        pc._dispatch_results_fetch(SID, PLAN, "actor-1", "start", {"job_id": STEMS})
    return complete


def _body(s3, key):
    return s3.get_object(Bucket=BUCKET, Key=key)["Body"].read().decode()


@pytest.mark.parametrize("path", ["sfn", "results_tool"])
def test_the_steps_own_answer_survives_its_first_jobs_result(aws, path, request):
    complete = request.getfixturevalue(path)
    complete("2026-11-24T11:00:00+00:00")
    s3, row = aws["s3"], aws["plan"].get_item(Key=pc._node_key(SID, PLAN, "start"))["Item"]
    assert row["status"] == "completed"
    # The output is the job's result, as before; the step's answer, with every job it started, is kept beside it.
    assert json.loads(_body(s3, f"plans/{SID}/{PLAN}/start/output")) == STEMS_RESULT
    assert row["step_output_key"] == f"plans/{SID}/{PLAN}/start/step_output"
    assert _body(s3, row["step_output_key"]) == STEP_ANSWER

    # A retried completion never replaces the kept answer with the job's result.
    aws["plan"].update_item(Key=pc._node_key(SID, PLAN, "start"), UpdateExpression="SET #st = :r",
                            ExpressionAttributeNames={"#st": "status"},
                            ExpressionAttributeValues={":r": "results_ready"})
    complete("2026-11-24T11:00:05+00:00")
    assert _body(s3, f"plans/{SID}/{PLAN}/start/step_output") == STEP_ANSWER

    # The consumer is told where the step's own answer is.
    text = pc._dependency_injection_text({"id": "enrich", "depends_on": ["start"]},
                                         {"start": {"status": "completed", "value": STEMS_RESULT}},
                                         {"start": row}, SID, PLAN)
    assert f"s3://{BUCKET}/plans/{SID}/{PLAN}/start/step_output" in text
    assert "THE STEP'S OWN ANSWER" in text


def test_a_step_with_no_kept_answer_reads_as_before(aws):
    text = pc._dependency_injection_text({"id": "enrich", "depends_on": ["start"]},
                                         {"start": {"status": "completed", "value": STEMS_RESULT}},
                                         {"start": {"result_s3_key": f"plans/{SID}/{PLAN}/start/output"}}, SID, PLAN)
    assert "THE STEP'S OWN ANSWER" not in text and f"plans/{SID}/{PLAN}/start/output" in text


@pytest.mark.parametrize("path", ["sfn", "results_tool"])
def test_a_failed_copy_still_completes_the_step(aws, monkeypatch, path, request):
    complete = request.getfixturevalue(path)

    def boom(**kw):
        raise RuntimeError("s3 down")
    monkeypatch.setattr(aws["s3"], "copy_object", boom)
    complete("2026-11-24T11:00:00+00:00")
    row = aws["plan"].get_item(Key=pc._node_key(SID, PLAN, "start"))["Item"]
    assert row["status"] == "completed" and "step_output_key" not in row
