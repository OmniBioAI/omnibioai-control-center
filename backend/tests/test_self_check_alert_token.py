"""Every host self-check script mints a token the known-issues write routes accept.

Since 7887ea6 (2026-08-03) those routes check the `permissions` claim; the scripts kept minting
`roles: ["admin"]`, which got 403, so no self-check could file an issue (and alert) after that.
Found by the end-to-end platform-health alert test on 2026-11-25.
"""

from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path

import jwt
import pytest
from fastapi import HTTPException

from control_center.core.auth import require_permission
from control_center.core.jwt_verify import JWT_SECRET

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
CHECKS = ["check_cron_health", "check_disk_space", "check_domain_health", "check_platform_health",
          "check_redis_aof_autofix", "check_tes_runnable"]


def _load(name):
    spec = importlib.util.spec_from_file_location(f"_selfcheck_{name}", SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("name", CHECKS)
def test_token_passes_the_known_issues_write_permission(name, monkeypatch):
    monkeypatch.setenv("AUTH_SECRET_KEY", JWT_SECRET)
    header = _load(name)._admin_headers()["Authorization"]
    payload = require_permission("platform.manage_content")(authorization=header)
    assert payload["permissions"] == ["platform.manage_content"]        # least privilege, nothing else
    assert payload["type"] == "access"
    assert 0 < payload["exp"] - time.time() <= 300                       # short-lived


def test_the_old_roles_only_token_is_what_got_403():
    old = jwt.encode({"sub": "x-check", "roles": ["admin"]}, JWT_SECRET, algorithm="HS256")
    with pytest.raises(HTTPException) as e:
        require_permission("platform.manage_content")(authorization=f"Bearer {old}")
    assert e.value.status_code == 403


def test_every_check_script_is_covered():
    minting = sorted(p.stem for p in SCRIPTS.glob("check_*.py") if "jwt.encode(" in p.read_text())
    assert minting == sorted(CHECKS)


LOOKUPS = ["check_cron_health", "check_disk_space", "check_domain_health", "check_platform_health",
           "check_tes_runnable"]


@pytest.mark.parametrize("name", LOOKUPS)
def test_open_issue_lookup_is_authenticated(name, monkeypatch):
    """Anonymous GET /known-issues returns only public issues, so an unauthenticated lookup never
    finds the open issue: a new issue (and alert) every run and no auto-resolve (2026-11-25)."""
    from unittest.mock import MagicMock, patch

    monkeypatch.setenv("AUTH_SECRET_KEY", JWT_SECRET)
    module = _load(name)
    resp = MagicMock()
    resp.json.return_value = {"issues": []}
    with patch.object(module.requests, "get", return_value=resp) as get:
        if name == "check_tes_runnable":
            module._existing_open_issue()
        else:
            module._existing_open_issue("[marker]")
    header = get.call_args.kwargs["headers"]["Authorization"]
    assert require_permission("platform.manage_content")(authorization=header)["sub"]


def test_cron_jobs_read_uses_only_manage_infra(monkeypatch):
    """GET /cron/jobs (platform.manage_infra) got no token: 401 on every run since 2026-11-23."""
    from unittest.mock import MagicMock, patch

    monkeypatch.setenv("AUTH_SECRET_KEY", JWT_SECRET)
    module = _load("check_cron_health")
    resp = MagicMock()
    resp.json.return_value = {"jobs": []}
    with patch.object(module.requests, "get", return_value=resp) as get:
        assert module._fetch_jobs() == []
    assert get.call_args.args[0].endswith("/cron/jobs")
    header = get.call_args.kwargs["headers"]["Authorization"]
    payload = require_permission("platform.manage_infra")(authorization=header)
    assert payload["permissions"] == ["platform.manage_infra"]          # nothing broader
    with pytest.raises(HTTPException) as e:                              # and not the alert permission
        require_permission("platform.manage_content")(authorization=header)
    assert e.value.status_code == 403


def test_no_self_check_calls_control_center_without_a_token():
    """Every requests.* call to CONTROL_CENTER_URL in a check_*.py script passes headers=."""
    import re

    for path in sorted(SCRIPTS.glob("check_*.py")):
        src = path.read_text()
        for m in re.finditer(r"requests\.(get|post|put|delete|patch)\(", src):
            i, depth = m.end(), 1
            while depth:
                depth += {"(": 1, ")": -1}.get(src[i], 0)
                i += 1
            call = src[m.start():i]
            if "CONTROL_CENTER_URL" in call:
                assert "headers=" in call, f"{path.name}: {call.splitlines()[0]}"

