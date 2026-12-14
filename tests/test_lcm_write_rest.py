"""The write wrappers pin the exact wire shape apply depends on.

Every body and query parameter here was taken from the vSphere Automation API
reference and is still unverified on a live 8.0.3 appliance. These tests do not
prove the server accepts them; they prove the tool sends what the document says
and nothing else, so the live probe (or the first real upgrade) fails on vCenter
and not on a typing mistake in a field name.
"""

from __future__ import annotations

import httpx
import pytest

from vmware_aiops.config import TargetConfig
from vmware_aiops.rest import lcm
from vmware_aiops.rest.client import RestNotReadyError, VsphereRest

TARGET = TargetConfig(
    name="lab-vc",
    host="vc.example.test",
    config_username="svc-aiops",
    verify_ssl=False,
)

BASE = "/api/esx/settings/clusters/domain-c8"


@pytest.fixture(autouse=True)
def _test_password(monkeypatch):
    monkeypatch.setenv("VMWARE_LAB_VC_PASSWORD", "test-only")


class _Server:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.routes: dict[tuple[str, str], object] = {}
        self.sessions = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = (request.method, request.url.path)
        if key == ("POST", "/api/session"):
            self.sessions += 1
            return httpx.Response(201, json=f"session-{self.sessions}")
        handler = self.routes.get(key)
        if handler is not None:
            if callable(handler):
                return handler(request)
            return httpx.Response(200, json=handler)
        return httpx.Response(404, json={"messages": [{"default_message": "no route"}]})

    def writes(self) -> list[str]:
        return [f"{r.method} {r.url.path}" for r in self.requests if r.method != "GET"]


def _rest(server: _Server) -> VsphereRest:
    return VsphereRest(TARGET, transport=httpx.MockTransport(server))


def test_create_draft_returns_the_id_from_the_documented_body():
    server = _Server()
    server.routes[("POST", f"{BASE}/software/drafts")] = {"draft": "d-1"}
    rest = _rest(server)

    assert lcm.create_draft(rest, "domain-c8") == "d-1"
    assert server.writes() == ["POST /api/session", f"POST {BASE}/software/drafts"]


def test_create_draft_also_accepts_a_bare_id():
    """The 8.0 reference has returned a plain string for other action endpoints."""
    server = _Server()
    server.routes[("POST", f"{BASE}/software/drafts")] = "d-2"
    rest = _rest(server)

    assert lcm.create_draft(rest, "domain-c8") == "d-2"


def test_create_draft_returns_none_when_vcenter_gives_no_id():
    """None is the caller's signal to refuse: a draft it cannot name cannot be deleted."""
    server = _Server()
    server.routes[("POST", f"{BASE}/software/drafts")] = {}
    rest = _rest(server)

    assert lcm.create_draft(rest, "domain-c8") is None


def test_set_base_image_sends_only_the_version():
    server = _Server()
    server.routes[("PUT", f"{BASE}/software/drafts/d-1/software/base-image")] = {}
    rest = _rest(server)

    lcm.set_base_image(rest, "domain-c8", "d-1", "8.0.3-0.35.24280767")

    sent = server.requests[-1]
    assert sent.method == "PUT"
    assert sent.content == b'{"version":"8.0.3-0.35.24280767"}'


@pytest.mark.parametrize("action,function", [
    ("validate", lcm.validate_draft),
    ("scan", lcm.scan_draft),
    ("commit", lcm.commit_draft),
])
def test_draft_actions_use_the_query_contract(action, function):
    server = _Server()
    assert function is not None
    server.routes[("POST", f"{BASE}/software/drafts/d-1")] = {"task": "t-1"}
    rest = _rest(server)

    result = function(rest, "domain-c8", "d-1")

    assert result == "t-1"
    sent = server.requests[-1]
    assert sent.url.params["action"] == action
    assert sent.url.params["vmw-task"] == "true"


def test_apply_body_is_exactly_the_apply_spec():
    server = _Server()
    server.routes[("POST", f"{BASE}/software")] = {"task": "apply-1"}
    rest = _rest(server)

    task = lcm.apply_software(
        rest, "domain-c8", commit="c-1", hosts=["host-101", "host-102"], accept_eula=True
    )

    assert task == "apply-1"
    sent = server.requests[-1]
    assert sent.url.params["action"] == "apply"
    assert sent.url.params["vmw-task"] == "true"
    assert sent.content == (
        b'{"commit":"c-1","accept_eula":true,"hosts":["host-101","host-102"]}'
    )


def test_apply_without_hosts_leaves_the_field_absent():
    """Absent hosts means "the whole cluster"; an empty list would mean the opposite."""
    server = _Server()
    server.routes[("POST", f"{BASE}/software")] = "apply-2"
    rest = _rest(server)

    lcm.apply_software(rest, "domain-c8", commit="c-1", hosts=None, accept_eula=True)

    sent = server.requests[-1]
    assert b"hosts" not in sent.content
    assert b'"accept_eula":true' in sent.content


def test_delete_draft_uses_delete_on_its_own_path():
    server = _Server()
    server.routes[("DELETE", f"{BASE}/software/drafts/d-1")] = {}
    rest = _rest(server)

    lcm.delete_draft(rest, "domain-c8", "d-1")

    assert server.writes()[-1] == f"DELETE {BASE}/software/drafts/d-1"


def test_a_500_on_create_draft_is_not_retried():
    server = _Server()
    server.routes[("POST", f"{BASE}/software/drafts")] = lambda _r: httpx.Response(
        500, json={"messages": [{"default_message": "boom"}]}
    )
    rest = _rest(server)

    with pytest.raises(RestNotReadyError):
        lcm.create_draft(rest, "domain-c8")

    assert [w for w in server.writes() if "drafts" in w] == [f"POST {BASE}/software/drafts"]


def test_task_status_reads_both_documented_spellings():
    assert lcm.task_status({"status": "SUCCEEDED"}) == "SUCCEEDED"
    assert lcm.task_status({"state": " running "}) == "RUNNING"
    assert lcm.task_status({}) is None
