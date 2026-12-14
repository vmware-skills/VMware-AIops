"""REST client contract: auth, error translation, and no retry that can duplicate a write.

The vLCM write path depends on this layer telling the truth about what vCenter
answered. These tests use an in-process transport, so they pin the HTTP shape
(header name, body, retry count) rather than a mocked SDK.
"""

from __future__ import annotations

import json

import httpx
import pytest

from vmware_aiops.config import TargetConfig
from vmware_aiops.rest.client import (
    RestAuthError,
    RestConflictError,
    RestNotFoundError,
    RestNotReadyError,
    VsphereRest,
)

TARGET = TargetConfig(
    name="lab-vc",
    host="vc.example.test",
    config_username="svc-aiops",
    verify_ssl=False,
)


@pytest.fixture(autouse=True)
def _test_password(monkeypatch):
    """TargetConfig resolves the password on every read; this is a test value."""
    monkeypatch.setenv("VMWARE_LAB_VC_PASSWORD", "test-only")


class _Server:
    """Mock vCenter REST: records requests, answers from a callable table."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.routes: dict[tuple[str, str], object] = {}
        self.sessions = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = (request.method, request.url.path)
        handler = self.routes.get(key)
        if handler is not None:
            if callable(handler):
                return handler(request)
            return httpx.Response(200, json=handler)
        if key == ("POST", "/api/session"):
            self.sessions += 1
            # A live vCenter answers 201 Created (verified on 8.0.3); 200 is
            # accepted too, and one test pins that.
            return httpx.Response(201, json=f"session-{self.sessions}")
        return httpx.Response(404, json={"messages": [{"default_message": "no route"}]})

    def paths(self) -> list[tuple[str, str]]:
        return [(r.method, r.url.path) for r in self.requests]


def _rest(server: _Server) -> VsphereRest:
    return VsphereRest(TARGET, transport=httpx.MockTransport(server))


def test_session_header_and_payload_are_the_documented_shape():
    server = _Server()
    server.routes[("GET", "/api/esx/settings/depot-content/base-images")] = [
        {"version": "8.0.3-24022510", "display_name": "ESXi 8.0.3"}
    ]
    rest = _rest(server)

    body = rest.get_json("/api/esx/settings/depot-content/base-images")

    assert body[0]["version"] == "8.0.3-24022510"
    assert server.paths()[0] == ("POST", "/api/session")
    assert server.requests[0].headers["authorization"].startswith("Basic ")
    follow = server.requests[1]
    assert follow.method == "GET"
    assert follow.headers["vmware-api-session-id"] == "session-1"


def test_expired_session_is_reauthenticated_once_for_a_read():
    server = _Server()
    state = {"calls": 0}

    def once_401(_request):
        state["calls"] += 1
        if state["calls"] == 1:
            return httpx.Response(401, json={"messages": [{"default_message": "expired"}]})
        return httpx.Response(200, json={"ok": True})

    server.routes[("GET", "/api/esx/settings/clusters/domain-c8/software")] = once_401
    rest = _rest(server)

    assert rest.get_json("/api/esx/settings/clusters/domain-c8/software") == {"ok": True}
    assert server.sessions == 2


def test_a_server_error_on_a_write_is_not_retried():
    """A 500 from a POST may have executed on the server; retrying could duplicate it."""
    server = _Server()

    def boom(_request):
        return httpx.Response(500, json={"messages": [{"default_message": "failed"}]})

    path = "/api/esx/settings/clusters/domain-c8/software/drafts"
    server.routes[("POST", path)] = boom
    rest = _rest(server)

    with pytest.raises(RestNotReadyError):
        rest.post_json(path, body={})

    writes = [p for p in server.paths() if p == ("POST", path)]
    assert len(writes) == 1, "a failed write was retried"


def test_403_becomes_a_permission_hint_without_the_raw_body():
    server = _Server()

    def denied(_request):
        return httpx.Response(
            403,
            json={"messages": [{"default_message": "privilege VcIntegrity... denied"}]},
        )

    path = "/api/esx/settings/clusters/domain-c8/software"
    server.routes[("POST", path)] = denied
    rest = _rest(server)

    with pytest.raises(RestAuthError) as caught:
        rest.post_json(path, params={"action": "apply"}, body={"accept_eula": True})

    text = str(caught.value)
    assert "403" in text
    assert "access-info" in text, "the remedy must name the diagnostic command"
    assert "session-1" not in text


def test_404_uses_fixed_guidance_instead_of_upstream_text():
    server = _Server()

    def missing(_request):
        return httpx.Response(
            404,
            json={"messages": [{"default_message": "Cluster domain-c8 not found."}]},
        )

    path = "/api/esx/settings/clusters/domain-c8/software"
    server.routes[("GET", path)] = missing
    rest = _rest(server)

    with pytest.raises(RestNotFoundError) as caught:
        rest.get_json(path)

    assert "Cluster domain-c8 not found." not in str(caught.value)
    assert "404" in str(caught.value)


def test_503_is_not_ready_not_an_auth_failure():
    server = _Server()
    server.routes[("GET", "/api/esx/settings/depots")] = lambda _r: httpx.Response(
        503, json={"messages": [{"default_message": "busy"}]}
    )
    rest = _rest(server)

    with pytest.raises(RestNotReadyError):
        rest.get_json("/api/esx/settings/depots")


def test_409_is_a_conflict_so_callers_can_say_a_task_is_running():
    server = _Server()
    server.routes[("POST", "/api/esx/settings/clusters/domain-c8/software")] = (
        lambda _r: httpx.Response(409, json={"messages": [{"default_message": "in progress"}]})
    )
    rest = _rest(server)

    with pytest.raises(RestConflictError):
        rest.post_json("/api/esx/settings/clusters/domain-c8/software", body={})


def test_non_json_session_bootstrap_names_the_proxy_case():
    server = _Server()

    def html(_request):
        return httpx.Response(200, text="<html>login</html>")

    server.routes[("POST", "/api/session")] = html
    rest = _rest(server)

    with pytest.raises(RestAuthError) as caught:
        rest.get_json("/api/esx/settings/depots")

    assert "proxy" in str(caught.value).lower() or "JSON" in str(caught.value)


def test_product_version_is_read_once_and_cached():
    server = _Server()
    server.routes[("GET", "/api/appliance/system/version")] = {"version": "8.0.3.0"}
    rest = _rest(server)

    assert rest.product_version() == "8.0.3.0"
    assert rest.product_version() == "8.0.3.0"
    assert [p for p in server.paths() if p == ("GET", "/api/appliance/system/version")] == [
        ("GET", "/api/appliance/system/version")
    ]


def test_a_200_session_bootstrap_is_also_accepted():
    server = _Server()
    server.routes[("POST", "/api/session")] = lambda _r: httpx.Response(200, json="legacy-1")
    server.routes[("GET", "/api/esx/settings/depots")] = []
    rest = _rest(server)

    assert rest.get_json("/api/esx/settings/depots") == []


def test_rest_ignores_the_proxy_environment(monkeypatch):
    """A proxy exported for internet access must not receive vCenter traffic.

    Found live: a reachable 192.168.1.116 answered ConnectError over REST while
    pyVmomi (which ignores proxy variables) logged in fine.
    """
    from vmware_aiops.rest import client as client_module

    captured: dict = {}
    real = client_module.httpx.Client

    def fake(**kwargs):
        captured.update(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(client_module.httpx, "Client", fake)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.test:3128")
    rest = _rest(_Server())

    rest._client()

    assert captured["trust_env"] is False


def test_query_params_are_encoded_and_json_round_trips():
    server = _Server()
    server.routes[("POST", "/api/esx/settings/clusters/domain-c8/software")] = {"task": "t1"}
    rest = _rest(server)

    out = rest.post_json(
        "/api/esx/settings/clusters/domain-c8/software",
        params={"action": "apply", "vmw-task": "true"},
        body={"commit": "c1", "accept_eula": True},
    )

    assert out == {"task": "t1"}
    sent = server.requests[-1]
    assert sent.url.params["action"] == "apply"
    assert json.loads(sent.content) == {"commit": "c1", "accept_eula": True}


def test_an_unrecognised_list_payload_is_not_an_empty_list():
    """`{}` from a 2xx means "cannot read", never "the depot holds nothing"."""
    from vmware_aiops.rest import lcm
    from vmware_aiops.rest.client import RestPayloadError

    server = _Server()
    path = "/api/esx/settings/depot-content/base-images"
    server.routes[("GET", path)] = {"unexpected": "shape"}
    rest = _rest(server)

    with pytest.raises(RestPayloadError) as caught:
        lcm.list_base_images(rest)

    assert path in str(caught.value)
    assert "unreadable" in str(caught.value)
    assert "dict" in str(caught.value)


def test_an_unrecognised_draft_list_shape_is_not_no_drafts():
    from vmware_aiops.rest import lcm
    from vmware_aiops.rest.client import RestPayloadError

    server = _Server()
    path = "/api/esx/settings/clusters/domain-c8/software/drafts"
    server.routes[("GET", path)] = "a bare string is not a list"
    rest = _rest(server)

    with pytest.raises(RestPayloadError):
        lcm.list_drafts(rest, "domain-c8")


def test_a_transport_failure_names_no_vcenter_host_or_port():
    """The agent gets the failure and the remedy, not the configured address."""
    server = _Server()

    def unreachable(_request):
        raise httpx.ConnectError("refused")

    server.routes[("POST", "/api/session")] = unreachable
    rest = _rest(server)

    with pytest.raises(RestNotReadyError) as caught:
        rest.get_json("/api/esx/settings/depots")

    text = str(caught.value)
    assert "vc.example.test" not in text
    assert "doctor" in text


def test_cached_sessions_are_closed_when_the_process_exits(monkeypatch):
    """A long-lived MCP server must not leave logged-in REST sessions behind."""
    import atexit
    import importlib

    from vmware_aiops.rest import targets

    recorded = []
    monkeypatch.setattr(atexit, "register", lambda fn, *a, **k: recorded.append(fn))
    importlib.reload(targets)

    assert targets.close_all in recorded


def test_stage_posts_hosts_to_the_software_stage_action():
    """Staging has its own action and no EULA field; the body must say so."""
    from vmware_aiops.rest import lcm

    server = _Server()
    server.routes[("POST", "/api/esx/settings/clusters/domain-c8/software")] = "stage-1"
    rest = _rest(server)

    task = lcm.stage_software(rest, "domain-c8", hosts=["host-101"])

    sent = server.requests[-1]
    assert sent.url.params["action"] == "stage"
    assert sent.url.params["vmw-task"] == "true"
    assert json.loads(sent.content) == {"hosts": ["host-101"]}
    assert task == "stage-1"


def test_enablement_check_posts_and_enable_puts_without_an_action_param():
    """Live docs: check is POST with action=check, enable is a bare PUT."""
    from vmware_aiops.rest import lcm

    server = _Server()
    server.routes[("POST", "/api/esx/settings/clusters/domain-c8/enablement/software")] = "check-1"
    server.routes[("PUT", "/api/esx/settings/clusters/domain-c8/enablement/software")] = "enable-1"
    rest = _rest(server)

    assert lcm.check_enablement(rest, "domain-c8") == "check-1"
    check = server.requests[-1]
    assert check.url.params["action"] == "check"
    assert check.url.params["vmw-task"] == "true"
    # CheckSpec marks checks_to_skip required; [] means "run every check".
    assert json.loads(check.content) == {"checks_to_skip": []}

    assert lcm.enable_software(rest, "domain-c8") == "enable-1"
    enable = server.requests[-1]
    assert enable.method == "PUT"
    assert "action" not in enable.url.params
    assert enable.url.params["vmw-task"] == "true"
    assert json.loads(enable.content) == {"skip_software_check": False}


@pytest.mark.parametrize('status', [400, 403, 404, 409, 500])
def test_upstream_error_text_is_never_forwarded(status, caplog):
    from vmware_aiops.rest.client import RestError
    marker = 'SYNTHETIC-TICKET-DO-NOT-OUTPUT'
    server = _Server()
    path = '/api/esx/settings/depots'
    server.routes[('GET', path)] = lambda _r: httpx.Response(status, json={
        'messages': [{'default_message': marker + ' https://example.test/?ticket=opaque'}]})
    with pytest.raises(RestError) as caught:
        _rest(server).get_json(path)
    assert marker not in str(caught.value)
    assert marker not in caplog.text


@pytest.mark.parametrize('payload,expected',
    [({}, []), ({'draft-1': {}, 'draft-2': {'owner': 'op'}}, ['draft-1', 'draft-2'])])
def test_documented_draft_map_preserves_identifiers(payload, expected):
    from vmware_aiops.rest import lcm
    server = _Server()
    server.routes[('GET', '/api/esx/settings/clusters/domain-c8/software/drafts')] = payload
    assert lcm.list_drafts(_rest(server), 'domain-c8') == expected


@pytest.mark.parametrize('payload', [{'d-1': None}, {'d-1': 'unknown'}, {'': {}}])
def test_malformed_draft_maps_remain_unreadable(payload):
    from vmware_aiops.rest import lcm
    from vmware_aiops.rest.client import RestPayloadError
    server = _Server()
    server.routes[('GET', '/api/esx/settings/clusters/domain-c8/software/drafts')] = payload
    with pytest.raises(RestPayloadError):
        lcm.list_drafts(_rest(server), 'domain-c8')


def test_401_translation_never_forwards_upstream_text():
    from vmware_aiops.rest.client import _translate
    text = str(_translate(401, '/api/example', httpx.Response(401, json={
        'messages': [{'default_message': 'SYNTHETIC-TICKET-DO-NOT-OUTPUT'}]})))
    assert 'SYNTHETIC-TICKET-DO-NOT-OUTPUT' not in text
    assert '401' in text and 'access-info' in text
