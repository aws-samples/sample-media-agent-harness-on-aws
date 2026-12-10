"""A job settled SUCCEEDED with no error keeps no error: a reader settle (the model read the job finished) used to leave
the polling worker's earlier ``lastError`` on the row ("status response has no recognisable status field; ...", or now
"not a job's answer ..."), so a made job read as failing. The worker's own settle writes ``lastError`` NULL
(infra/lib/lambdas/polling-worker/registry.py); this one removes it.
"""
from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from jobs.registry import JobRegistry

STALE = "status response has no recognisable status field; keys=['account', 'checked_at', 'message', 'status']"


@pytest.fixture
def reg(monkeypatch):
    for k, v in (("AWS_ACCESS_KEY_ID", "t"), ("AWS_SECRET_ACCESS_KEY", "t"), ("AWS_DEFAULT_REGION", "us-west-2")):
        monkeypatch.setenv(k, v)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-west-2")
        ddb.create_table(TableName="jobs", KeySchema=[{"AttributeName": "jobId", "KeyType": "HASH"}],
                         AttributeDefinitions=[{"AttributeName": "jobId", "AttributeType": "S"}],
                         BillingMode="PAY_PER_REQUEST")
        r = JobRegistry("jobs", "us-west-2")
        r._table.put_item(Item={"jobId": "j-1", "status": "RUNNING", "lastError": STALE, "consecutiveErrors": 3,
                                "pollPartition": "ACTIVE"})
        yield r


def _row(r):
    return r._table.get_item(Key={"jobId": "j-1"}, ConsistentRead=True)["Item"]


def test_a_success_settle_clears_the_worker_s_old_error(reg):
    assert reg.set_terminal("j-1", status="SUCCEEDED")
    row = _row(reg)
    assert row["status"] == "SUCCEEDED" and "lastError" not in row and "consecutiveErrors" not in row
    assert "pollPartition" not in row


def test_a_success_with_an_error_of_its_own_keeps_that_error(reg):
    assert reg.set_terminal("j-1", status="SUCCEEDED", error="made, with a warning")
    assert _row(reg)["lastError"] == "made, with a warning"


@pytest.mark.parametrize("status", ["FAILED", "TIMED_OUT", "ABORTED"])
def test_a_failure_with_no_error_given_keeps_the_last_one_seen(reg, status):
    """What a failure last said is its diagnosis: only a success clears it."""
    assert reg.set_terminal("j-1", status=status)
    assert _row(reg)["lastError"] == STALE
