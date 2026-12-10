"""A status tool's answer that names NO job is not a strike against the job.

In production 109 of 136 fal jobs logged "status response has no recognisable status field; keys=['account',
'checked_at', 'message', 'status']" and 32 that fal had finished ended FAILED: five such reads in a row (one a minute)
reached NON_TRANSIENT_THRESHOLD. That answer carries none of a job's identity (request_id, endpoint_id, status_url, ...:
JOB_IDENTITY_KEYS) and no job state word, so it says nothing about the job: it is logged and recorded on the row
(its status and message, so the next occurrence is a one-line diagnosis), the row stays active, and the age sweep still
bounds it. An answer WITH a job's identity whose status is unknown still strikes, as before; so does an error, and an
answer the gateway returned unparsed.

The answers are what ``gateway_invoker.invoke_status_tool`` hands ``reconcile``: the tool's text JSON, parsed. Only the
account answer's four keys were logged in production, so its values are illustrative.

Run with: cd agent && uv run --extra dev pytest -q ../infra/lib/lambdas/polling-worker/test_non_job_answers.py
"""
import os
import sys

import boto3
import pytest
from moto import mock_aws

sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("JOB_REGISTRY_TABLE", "test-table")

import handler  # noqa: E402
from registry import JobRegistry  # noqa: E402

JOB = "01a1b2c6-abb0-7900-a47b-60ea62903aed"
ROW = {"jobId": JOB, "actorId": "a1", "gatewayId": "harness-user-mcp", "statusTool": "usr___check_job",
       "resultsTool": "usr___get_job_result", "resultsGatewayId": "harness-user-mcp", "trioId": "usr|fal|job",
       "endpointId": "minimax/h3-max", "status": "RUNNING", "sessionId": "s1", "pollPartition": "ACTIVE"}

ACCOUNT = {"account": {"authenticated": True}, "checked_at": "2026-11-18T09:12:03Z",
           "message": "The account is reachable. Name a request_id and endpoint_id to read a job.",
           "status": "authenticated"}
VIDEO = "https://d1136r02jkm2w0.cloudfront.net/artifacts/external/8b7e729ce3587846e62a5feb.mp4"
COMPLETED = {"status": "COMPLETED", "has_result": True, "request_id": JOB,
             "status_url": f"https://queue.fal.run/minimax/h3-max/requests/{JOB}/status",
             "response_url": f"https://queue.fal.run/minimax/h3-max/requests/{JOB}",
             "endpoint_id": "minimax/h3-max/text-to-video",
             "result": {"video": {"url": VIDEO, "content_type": "video/mp4"}}}


@pytest.fixture
def registry(monkeypatch):
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(TableName="jobs", KeySchema=[{"AttributeName": "jobId", "KeyType": "HASH"}],
                         AttributeDefinitions=[{"AttributeName": "jobId", "AttributeType": "S"}],
                         BillingMode="PAY_PER_REQUEST")
        monkeypatch.setattr(handler, "_publish_job_result", lambda *a, **k: "jobs/x/result.json")
        reg = JobRegistry("jobs", "us-east-1", "poll-partition-index")
        reg._table.put_item(Item=dict(ROW))
        yield reg


def _row(reg):
    return reg.get_job(JOB)


def _account_saying(word):
    return {**ACCOUNT, "status": word}


def test_the_account_answer_names_no_job():
    assert handler._normalize_status(ACCOUNT) is None
    assert not handler._has_job_identity(ACCOUNT, job_id=JOB)
    assert handler._is_non_job_answer(ROW, ACCOUNT) is True


def test_a_real_check_job_answer_names_its_job():
    assert handler._has_job_identity(COMPLETED)
    assert handler._is_non_job_answer(ROW, COMPLETED) is False


# Spelled out (not read off the handler at collection) so the names are pinned, and so a run that collects a sibling
# Lambda's ``handler`` first fails these tests instead of aborting the whole collection.
IDENTITY_KEYS = ("endpointId", "endpoint_id", "executionArn", "execution_arn", "jobId", "job_id", "requestId",
                 "request_id", "responseUrl", "response_url", "statusUrl", "status_url")


def test_the_identity_keys_are_the_queue_request_job_and_execution_names():
    assert handler.JOB_IDENTITY_KEYS == frozenset(IDENTITY_KEYS)


@pytest.mark.parametrize("key", IDENTITY_KEYS)
def test_any_identity_key_names_a_job_at_the_top_or_one_down(key):
    assert handler._has_job_identity({key: "x-1", "status": "weird"})
    assert handler._has_job_identity({"job": {key: "x-1"}, "status": "weird"})
    assert not handler._has_job_identity({key: "", "status": "weird"})


def test_non_job_answers_never_strike_the_job_out(registry):
    for _ in range(handler.NON_TRANSIENT_THRESHOLD + 2):
        handler.reconcile(_row(registry), dict(ACCOUNT), registry=registry)
    row = _row(registry)
    assert row["status"] == "RUNNING" and row.get("pollPartition") == "ACTIVE"
    assert int(row.get("consecutiveErrors", 0)) == 0
    assert "status='authenticated'" in row["lastError"]
    assert "Name a request_id" in row["lastError"]
    assert "keys=['account', 'checked_at', 'message', 'status']" in row["lastError"]


def test_a_later_completed_read_settles_the_job_and_clears_the_diagnostic(registry):
    for _ in range(handler.NON_TRANSIENT_THRESHOLD + 1):
        handler.reconcile(_row(registry), dict(ACCOUNT), registry=registry)
    handler.reconcile(_row(registry), dict(COMPLETED), registry=registry)
    row = _row(registry)
    assert row["status"] == "SUCCEEDED"
    assert row.get("lastError") is None
    assert any(u.endswith("8b7e729ce3587846e62a5feb.mp4") for u in row["artifactUrls"])


def test_an_answer_that_names_its_job_with_an_unknown_status_still_strikes(registry):
    answer = {"request_id": JOB, "status": "MYSTERY_STATE", "message": "what is this"}
    for _ in range(handler.NON_TRANSIENT_THRESHOLD):
        handler.reconcile(_row(registry), answer, registry=registry)
    row = _row(registry)
    assert row["status"] == "FAILED"
    assert "status='MYSTERY_STATE'" in row["lastError"] and "what is this" in row["lastError"]


def test_an_error_answer_without_identity_still_strikes(registry):
    """A rejection is about the call that named the job: still counted (a wrong request shape must end)."""
    answer = {"error": True, "errorCode": "ValidationException", "message": "Missing required field(s): 'endpoint_id'"}
    for _ in range(handler.NON_TRANSIENT_THRESHOLD):
        handler.reconcile(_row(registry), answer, registry=registry)
    assert _row(registry)["status"] == "FAILED"


def test_the_diagnostic_names_the_status_and_message_and_nothing_else():
    long_status, long_message = "S" * 300, "M" * 900
    message = handler._unrecognised_status_message({
        "status": long_status, "message": long_message,
        "result": {"video": {"url": "https://signed.example/v.mp4?X-Amz-Signature=secret"}}})
    assert f"status={'S' * 40!r}" in message and "S" * 41 not in message
    assert "M" * 200 in message and "M" * 201 not in message
    assert "signed.example" not in message and "secret" not in message
    # A status that is no string is named by its type, never dumped.
    assert "status=<dict>" in handler._unrecognised_status_message({"status": {"url": "https://signed.example"}})
    assert "signed.example" not in handler._unrecognised_status_message({"status": {"url": "https://signed.example"}})


@pytest.mark.parametrize("word", ["ok", "OK", "active", "healthy", None])
def test_a_non_job_answer_never_settles_strikes_or_moves_the_job(registry, word):
    """An answer that names no job AND says no job state (an account or health verdict: the transport's "ok" alone,
    a word the vocabulary does not read, or no status at all) is no evidence about the job: it moves nothing."""
    for _ in range(handler.NON_TRANSIENT_THRESHOLD + 1):
        handler.reconcile(_row(registry), _account_saying(word), registry=registry)
    row = _row(registry)
    assert row["status"] == "RUNNING" and row.get("pollPartition") == "ACTIVE"
    assert int(row.get("consecutiveErrors", 0)) == 0 and "terminalAt" not in row
    assert row["lastError"].startswith("not a job's answer")


@pytest.mark.parametrize("word,expected", [("COMPLETED", "SUCCEEDED"), ("success", "SUCCEEDED"), ("FAILED", "FAILED")])
def test_a_job_state_word_settles_the_job_although_the_answer_does_not_echo_its_id(registry, word, expected):
    """A status tool is the job's own, so its job state word is evidence even when the answer repeats no id: many MCP
    servers answer just ``{"status": "completed"}``. Read as "no evidence", such a job would sit RUNNING until the age
    sweep TIMED it OUT."""
    handler.reconcile(_row(registry), {"status": word}, registry=registry)
    assert _row(registry)["status"] == expected


def test_a_job_state_word_still_moves_a_running_job_without_an_echo(registry):
    handler.reconcile(_row(registry), {"status": "IN_PROGRESS"}, registry=registry)
    row = _row(registry)
    assert row["status"] == "RUNNING" and int(row.get("consecutiveErrors", 0)) == 0 and not row.get("lastError")


def test_an_unparsed_answer_is_a_broken_contract_and_still_strikes(registry):
    """A status tool whose result holds no JSON object (plain-text "Job not found", a drifted body) comes back as the
    raw MCP envelope. That is not "an answer about no job": it strikes, so the job ends in ~5 polls, not an hour."""
    raw = {"content": [{"type": "text", "text": "Job not found"}], "isError": False}
    assert handler._is_non_job_answer(ROW, raw) is False
    for _ in range(handler.NON_TRANSIENT_THRESHOLD):
        handler.reconcile(_row(registry), raw, registry=registry)
    assert _row(registry)["status"] == "FAILED"


def test_the_same_word_with_the_job_s_request_id_settles(registry):
    # (Without its "message": a finish whose body carries a message is read as a failure, _result_body_error.)
    answer = {k: v for k, v in _account_saying("ok").items() if k != "message"}
    handler.reconcile(_row(registry), {**answer, "request_id": JOB}, registry=registry)
    assert _row(registry)["status"] == "SUCCEEDED"


def test_an_answer_that_echoes_the_job_s_own_id_names_it(registry):
    """A server with its own key for the job (``id``, ``task``) still names it by echoing the id the worker asked for."""
    assert handler._has_job_identity({"id": JOB, "status": "ok"}, job_id=JOB)
    assert handler._has_job_identity({"task": {"id": JOB}, "status": "ok"}, job_id=JOB)
    assert not handler._has_job_identity({"id": "another-job", "status": "ok"}, job_id=JOB)
    handler.reconcile(_row(registry), {"id": JOB, "state": "COMPLETED"}, registry=registry)
    assert _row(registry)["status"] == "SUCCEEDED"


def test_a_non_job_answer_never_rewrites_a_settled_row(registry):
    registry._table.put_item(Item={**ROW, "status": "FAILED", "lastError": "earlier"})
    registry.note_error(JOB, "not a job's answer")
    assert _row(registry)["lastError"] == "earlier"


def test_the_worker_s_own_sfn_answers_settle_as_before(registry):
    registry._table.put_item(Item={**ROW, "gatewayId": handler.SFN_GATEWAY_ID})
    handler.reconcile(_row(registry), {"status": "SUCCEEDED", "error": None}, registry=registry)
    assert _row(registry)["status"] == "SUCCEEDED"


def test_an_sfn_answer_is_never_a_non_job_answer():
    """Answers the worker builds itself (DescribeExecution) carry no tool identity: the rule is for status TOOL answers
    only."""
    assert handler._is_non_job_answer({"gatewayId": handler.SFN_GATEWAY_ID}, {"status": "WEIRD"}) is False


def test_the_job_state_word_rule():
    assert handler._names_job_state({"status": "COMPLETED"})
    assert not handler._names_job_state({"status": "ok"})
    assert handler._names_job_state({"status": "ok", "job": {"status": "FAILED"}})
    assert not handler._names_job_state({"status": "authenticated"}) and not handler._names_job_state({})
