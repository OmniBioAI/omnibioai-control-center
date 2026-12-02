"""scripts/check_cron_health.py: paused/unscheduled jobs are not checked, recovered jobs close their issue."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_cron_health.py"
_spec = importlib.util.spec_from_file_location("check_cron_health_script", SCRIPT)
check = importlib.util.module_from_spec(_spec)
sys.modules["check_cron_health_script"] = check
_spec.loader.exec_module(check)


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setenv("AUTH_SECRET_KEY", "test-secret-test-secret-test-secret")


def _job(job_id, paused=False):
    return {"id": job_id, "name": job_id, "paused": paused, "schedule": "0 4 * * *", "last_run_at": None}


def _run(jobs, open_issues, diagnose):
    issues = {f"[cron-health:{i}]": {"id": f"ki-{i}", "title": f"[cron-health:{i}] x", "description": "d"}
              for i in open_issues}
    with patch.object(check, "_fetch_jobs", return_value=jobs), \
            patch.object(check, "_existing_open_issue", side_effect=lambda m: issues.get(m)), \
            patch.object(check, "_diagnose", side_effect=diagnose) as diag, \
            patch.object(check, "_create_known_issue", return_value={"id": "ki-new"}) as create, \
            patch.object(check.requests, "put", return_value=MagicMock()) as put:
        assert check.main() == 0
    return diag, create, put


def test_paused_and_unscheduled_jobs_are_not_checked_and_their_issues_close():
    diag, create, put = _run([_job("nvme-backup", paused=True), _job("run-chunks", paused=None)],
                             ["nvme-backup", "run-chunks"], diagnose=lambda j: "would be unhealthy")
    diag.assert_not_called()
    create.assert_not_called()
    resolved = {c.args[0].rsplit("/", 1)[1]: c.kwargs["json"] for c in put.call_args_list}
    assert set(resolved) == {"ki-nvme-backup", "ki-run-chunks"}
    assert all(v["status"] == "resolved" for v in resolved.values())
    assert "paused (commented out in the crontab)" in resolved["ki-nvme-backup"]["description"]
    assert "not scheduled in the crontab" in resolved["ki-run-chunks"]["description"]
    assert put.call_args.kwargs["headers"]["Authorization"].startswith("Bearer ")


def test_paused_job_without_an_issue_does_nothing():
    _, create, put = _run([_job("pubmed-sync", paused=True)], [], diagnose=lambda j: "x")
    create.assert_not_called()
    put.assert_not_called()


def test_recovered_job_closes_its_issue():
    _, create, put = _run([_job("mysql-backup")], ["mysql-backup"], diagnose=lambda j: None)
    create.assert_not_called()
    assert put.call_args.args[0].endswith("/known-issues/ki-mysql-backup")
    assert put.call_args.kwargs["json"]["status"] == "resolved"
    assert "healthy again" in put.call_args.kwargs["json"]["description"]


def test_unhealthy_job_with_an_open_issue_is_not_filed_again():
    _, create, put = _run([_job("plugin-image-sync-check")], ["plugin-image-sync-check"], diagnose=lambda j: "failed")
    create.assert_not_called()
    put.assert_not_called()


def test_unhealthy_job_without_an_issue_is_filed():
    _, create, put = _run([_job("plugin-image-sync-check")], [], diagnose=lambda j: "failed run")
    create.assert_called_once()
    assert create.call_args.args[0].startswith("[cron-health:plugin-image-sync-check]")
    put.assert_not_called()
