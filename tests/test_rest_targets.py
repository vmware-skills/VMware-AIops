"""Per-target REST client cache: one session per connection, replaced safely."""

from __future__ import annotations

import pytest

from vmware_aiops.config import AppConfig, TargetConfig
from vmware_aiops.rest import targets as rest_targets
from vmware_aiops.rest.client import RestAuthError, VsphereRest


class _Spy:
    """Stands in for VsphereRest; records construction and close."""

    instances: list[_Spy] = []

    def __init__(self, target):
        self.target = target
        self.closed = False
        _Spy.instances.append(self)

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    _Spy.instances = []
    monkeypatch.setattr(rest_targets, "VsphereRest", _Spy)
    yield
    rest_targets.close_all()
    rest_targets._clients.clear()


def _target(name="home-vc", host="vc.example.test", type_="vcenter", port=443):
    return TargetConfig(name=name, host=host, config_username="svc-aiops", type=type_, port=port)


def test_the_same_target_reuses_one_client():
    target = _target()

    first = rest_targets.rest_for(target)
    second = rest_targets.rest_for(_target())

    assert first is second
    assert len(_Spy.instances) == 1


def test_a_different_target_gets_its_own_client():
    rest_targets.rest_for(_target(name="vc-a", host="a.example.test"))
    rest_targets.rest_for(_target(name="vc-b", host="b.example.test"))

    assert len(_Spy.instances) == 2


def test_a_renamed_connection_replaces_the_stale_client_and_closes_it():
    """Same name, different host: the cached session belongs to somewhere else."""
    old = rest_targets.rest_for(_target(host="old.example.test"))
    new = rest_targets.rest_for(_target(host="new.example.test"))

    assert new is not old
    assert old.closed is True


def test_the_port_is_part_of_the_connection_identity():
    rest_targets.rest_for(_target(port=443))
    rest_targets.rest_for(_target(port=8443))

    assert len(_Spy.instances) == 2


def test_rest_for_name_resolves_the_named_and_default_target():
    cfg = AppConfig(targets=(_target(name="first"), _target(name="second", host="b.example.test")))

    by_default = rest_targets.rest_for_name(None, config=cfg)
    by_name = rest_targets.rest_for_name("second", config=cfg)

    assert by_default.target.name == "first"
    assert by_name.target.name == "second"


def test_an_esxi_target_is_refused_by_the_real_client():
    with pytest.raises(RestAuthError) as caught:
        VsphereRest(_target(type_="esxi"))

    assert "vCenter" in str(caught.value)


def test_close_all_closes_every_client():
    first = rest_targets.rest_for(_target(name="a", host="a.example.test"))
    second = rest_targets.rest_for(_target(name="b", host="b.example.test"))

    rest_targets.close_all()

    assert first.closed and second.closed
    assert rest_targets._clients == {}


def test_a_different_trust_posture_is_a_different_client():
    rest_targets.rest_for(_target())
    rest_targets.rest_for(
        TargetConfig(name="home-vc", host="vc.example.test", config_username="svc-aiops", verify_ssl=False)
    )

    assert len(_Spy.instances) == 2
