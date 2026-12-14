"""Small vSphere Automation REST client (session auth, JSON, no silent retries).

vLCM exists only on the vSphere Automation API; pyVmomi (SOAP) has no writable
counterpart for images, drafts, commits or remediation. This client carries the
family's REST error contract: HTTP failures become authored exceptions here, so
an ops module never has to special-case ``raise_for_status`` and no raw vCenter
body reaches an agent.

Retry policy is the safety-critical part:
* a stale session (401) is re-established once and the request replayed —
  vCenter rejected it before executing anything;
* transport errors and 5xx are **never** retried here. A 500 on ``POST …/drafts``
  or ``apply`` may have taken effect, and replaying it could create a second
  draft or start a second remediation.

Session id is held in memory only; it is never logged, returned, or put in an
error string.
"""

from __future__ import annotations

import ssl
import threading
from typing import Any

import httpx

from vmware_aiops.config import TargetConfig

_SESSION_PATH = "/api/session"
_SESSION_HEADER = "vmware-api-session-id"
_VERSION_PATH = "/api/appliance/system/version"
_DEFAULT_TIMEOUT = 30.0


class RestError(ValueError):
    """Base class: a vSphere Automation call failed with an authored message.

    ``ValueError`` puts it on ``_safe_error``'s teaching-text allowlist (the same
    path ``ConfigError`` takes), while the raw upstream body does not travel.
    """


class RestAuthError(RestError):
    """Credential or privilege failure (401/403, or a non-API endpoint)."""


class RestNotFoundError(RestError):
    """A resource or endpoint does not exist (404)."""


class RestConflictError(RestError):
    """vCenter refused because another operation is in progress (409)."""


class RestNotReadyError(RestError):
    """vCenter answered 5xx or the connection failed — likely busy, rebooting."""


class RestPayloadError(RestError):
    """vCenter answered 2xx with a body this tool cannot interpret.

    Raised instead of coercing an unrecognised shape to an empty list or dict:
    "no items" and "cannot read the items" must never read the same downstream
    (形态 #1). The message names the path and the type it saw, never the body.
    """


class _SessionExpiredError(Exception):
    """Internal: 401 on an authenticated request; replay after one re-login."""


def _base_url(target: TargetConfig) -> str:
    return f"https://{target.host}:{target.port}"


def _verify(target: TargetConfig) -> bool | ssl.SSLContext:
    """Match pyVmomi's trust posture (system CA), not httpx's bundled certifi.

    The SOAP path verifies against the system store (where hub-installed roots
    live); using httpx's default here would make the same target work over SOAP
    and fail over REST with CERTIFICATE_VERIFY_FAILED.
    """
    if not target.verify_ssl:
        return False
    return ssl.create_default_context()


def _auth_hint(path: str) -> str:
    return (
        f"vCenter refused the REST request to {path}. The target's account needs "
        "vLCM privileges (VcIntegrity.lifecycleSoftwareSpecification, "
        "lifecycleSoftwareRemediation, HardwareCompatibility, lifecycleSettings). "
        "Run 'vmware-aiops access-info' to see what each tool needs, then check the "
        "target's username/password and role."
    )


def _translate(status: int, path: str, resp: httpx.Response) -> RestError:
    if path == _SESSION_PATH and status in (400, 405, 501):
        return RestAuthError(
            f"vCenter REST call to {path} failed ({status}). This endpoint does not "
            "offer the vSphere Automation REST API — an ESXi host does not. Use a "
            "vCenter target."
        )
    if 500 <= status < 600:
        return RestNotReadyError(
            f"vCenter answered {status} for {path}. It may be busy, mid-patch or "
            "restarting; a 5xx on a write may still have executed, so check vCenter "
            "before retrying."
        )
    if status in (401, 403):
        return RestAuthError(f"{_auth_hint(path)} (HTTP {status}).")
    if status == 404:
        hint = (
            " If this path used a cluster display name, the REST API wants its MoID "
            "(e.g. domain-c8); 'vmware-aiops summary' lists cluster names, and the "
            "tool resolves the MoID for you."
            if "/clusters/" in path
            else ""
        )
        return RestNotFoundError(
            f"vCenter has no resource at {path} (404). Check the id and the "
            f"vCenter version; vLCM endpoints are not present on ESXi-only or "
            f"older targets.{hint}"
        )
    if status == 409:
        return RestConflictError(
            f"vCenter answered 409: another operation is in progress for {path}."
            " Wait for it to finish, then retry."
        )
    return RestError(
        f"vCenter REST call to {path} failed (HTTP {status}). "
        "Inspect vSphere Client for details."
    )


class VsphereRest:
    """Per-target REST session; safe to create per tool call.

    ``transport`` is injectable for tests. Production callers use the default
    transport and cache one instance per target (see ``rest.targets.rest_for``).
    """

    def __init__(
        self,
        target: TargetConfig,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = _DEFAULT_TIMEOUT,
    ) -> None:
        if target.type != "vcenter":
            raise RestAuthError(
                f"Target '{target.name}' is an ESXi host. vLCM calls need a vCenter: "
                "ESXi offers neither the vSphere Automation API nor cluster image "
                "management. Point the request at a vCenter target."
            )
        self._target = target
        self._base = _base_url(target)
        self._verify = _verify(target)
        self._transport = transport
        self._timeout = timeout
        self._session_id: str | None = None
        self._lock = threading.Lock()
        self._version: str | None | object = _UNPROBED

    # -- session -----------------------------------------------------------

    def _client(self) -> httpx.Client:
        return httpx.Client(
            base_url=self._base,
            verify=self._verify,
            timeout=httpx.Timeout(self._timeout, connect=min(10.0, self._timeout)),
            transport=self._transport,
            # vCenter is reached directly, on the LAN or the appliance itself.
            # httpx honours HTTPS_PROXY/HTTP_PROXY by default, so an operator who
            # exports a proxy for internet access would send vCenter calls
            # through it — failing on a lab host the pyVmomi path reaches just
            # fine (found live: ConnectError on a reachable 192.168.1.116).
            trust_env=False,
        )

    def _login(self) -> str:
        auth = httpx.BasicAuth(self._target.username, self._target.password)
        try:
            with self._client() as client:
                resp = client.post(_SESSION_PATH, auth=auth)
        except httpx.TimeoutException as exc:
            raise RestNotReadyError(
                f"Could not reach the configured vCenter's REST API "
                f"({type(exc).__name__}). Verify the host is up and run "
                "'vmware-aiops doctor'."
            ) from exc
        except httpx.TransportError as exc:
            raise RestNotReadyError(
                f"Could not reach the configured vCenter's REST API "
                f"({type(exc).__name__}). Verify the host is up and run "
                "'vmware-aiops doctor'."
            ) from exc
        # 201 Created is what a real vCenter answers when it creates the session
        # (verified live on 8.0.3); 200 is accepted for compatibility.
        if resp.status_code not in (200, 201):
            raise _translate(resp.status_code, _SESSION_PATH, resp)
        try:
            token = resp.json()
        except ValueError as exc:
            raise RestAuthError(
                "The vCenter session bootstrap returned a non-JSON body. A reverse "
                "proxy or login page in front of vCenter answers this way; point the "
                "target at vCenter's own address, then run 'vmware-aiops doctor'."
            ) from exc
        if not isinstance(token, str) or not token:
            raise RestAuthError(
                "The vCenter session bootstrap returned no session id."
            )
        self._session_id = token
        return token

    def _ensure_session(self) -> str:
        with self._lock:
            if self._session_id is None:
                return self._login()
            return self._session_id

    def close(self) -> None:
        """Best-effort logout. Never raises: it runs on exit paths too."""
        sid = self._session_id
        self._session_id = None
        if not sid:
            return
        try:
            with self._client() as client:
                client.delete(_SESSION_PATH, headers={_SESSION_HEADER: sid})
        except Exception:  # noqa: BLE001 — logout is not worth an exception
            pass

    def __enter__(self) -> VsphereRest:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    # -- requests ----------------------------------------------------------

    def _once(
        self,
        method: str,
        path: str,
        token: str,
        *,
        params: dict[str, Any] | None,
        body: Any,
        timeout: float | None,
    ) -> Any:
        try:
            with self._client() as client:
                resp = client.request(
                    method,
                    path,
                    params=params,
                    json=body,
                    headers={_SESSION_HEADER: token},
                    timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT,
                )
        except httpx.TimeoutException as exc:
            raise RestNotReadyError(
                f"vCenter REST {method} {path} timed out ({type(exc).__name__}). "
                "This is not proof the call failed; check vCenter before retrying a write."
            ) from exc
        except httpx.TransportError as exc:
            raise RestNotReadyError(
                f"vCenter REST {method} {path} could not complete "
                f"({type(exc).__name__}). Check vCenter before retrying a write."
            ) from exc
        if resp.status_code == 401:
            raise _SessionExpiredError()
        if resp.status_code >= 400:
            raise _translate(resp.status_code, path, resp)
        if resp.status_code == 204 or not resp.content:
            return None
        try:
            return resp.json()
        except ValueError as exc:
            raise RestError(
                f"vCenter REST {method} {path} returned a non-JSON body (HTTP "
                f"{resp.status_code})."
            ) from exc

    def request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: Any = None,
        timeout: float | None = None,
    ) -> Any:
        token = self._ensure_session()
        try:
            return self._once(method, path, token, params=params, body=body, timeout=timeout)
        except _SessionExpiredError:
            with self._lock:
                token = self._login()
            return self._once(method, path, token, params=params, body=body, timeout=timeout)

    def get_json(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        return self.request_json("GET", path, params=params)

    def post_json(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: Any = None,
        timeout: float | None = None,
    ) -> Any:
        return self.request_json("POST", path, params=params, body=body, timeout=timeout)

    def put_json(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: Any = None,
    ) -> Any:
        return self.request_json("PUT", path, params=params, body=body)

    def patch_json(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: Any = None,
    ) -> Any:
        return self.request_json("PATCH", path, params=params, body=body)

    def delete_json(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        return self.request_json("DELETE", path, params=params)

    # -- version -----------------------------------------------------------

    def product_version(self) -> str | None:
        """Best-effort vCenter version; ``None`` when it cannot be read.

        Never raises and caches the failure too: a version gate that cannot read
        the appliance must not turn a 404 into "too old" without evidence.
        """
        if self._version is not _UNPROBED:
            return self._version  # type: ignore[return-value]
        self._version = None
        try:
            data = self.get_json(_VERSION_PATH)
        except Exception:  # noqa: BLE001 — unreadable is a supported answer
            return None
        if isinstance(data, dict):
            value = data.get("version")
            if isinstance(value, str) and value.strip():
                self._version = value.strip()
        return self._version  # type: ignore[return-value]


_UNPROBED = object()
