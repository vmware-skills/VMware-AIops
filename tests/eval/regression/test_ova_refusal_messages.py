"""Regression tests: OVA upload refusals must reach the caller with their remedy.

``_upload_disk`` used to raise ``ValueError`` for three refusals, and the outer
``deploy_ova`` wrapper replaced every non-``DeployError`` with
``"OVA deploy of '<vm>' failed (ValueError); the import lease was aborted."``.
The authored remedy -- "do not retry this file", "re-download or re-export" --
was lost. Refusals must stay ``DeployError`` so they are re-raised unchanged,
and the non-HTTPS refusal must never echo the NFC URL because it embeds a
temporary ticket.
"""

from __future__ import annotations

import tarfile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from vmware_aiops.ops import ova_deploy
from vmware_aiops.ops.ova_deploy import DeployError


def _tar_context(member, extracted):
    tar_cm = MagicMock()
    tar = MagicMock()
    tar.getmember.return_value = member
    tar.extractfile.return_value = extracted
    tar_cm.__enter__.return_value = tar
    return tar_cm


def test_hostile_tar_member_refusal_keeps_its_remedy() -> None:
    """A path/tar-bomb refusal must name the file as unusable, not just ValueError."""
    member = SimpleNamespace(name="disk1.vmdk", size=20, type=tarfile.REGTYPE)
    tar_cm = _tar_context(member, MagicMock())

    with patch.object(ova_deploy.tarfile, "open", return_value=tar_cm), \
         patch.object(ova_deploy, "_safe_tar_member", return_value=False):
        with pytest.raises(DeployError) as excinfo:
            ova_deploy._upload_disk(
                MagicMock(), "/tmp/x.ova", "disk1.vmdk",
                "https://esxi/nfc/disk1", 20,
            )

    message = str(excinfo.value)
    assert "Unsafe tar member path: disk1.vmdk" in message
    assert "Do not retry with this file; obtain a re-exported OVA." in message


def test_truncated_or_corrupt_archive_refusal_keeps_its_remedy() -> None:
    """A truncated/corrupt archive must tell the user to re-download or re-export."""
    member = SimpleNamespace(name="disk1.vmdk", size=20, type=tarfile.REGTYPE)
    tar_cm = _tar_context(member, None)

    with patch.object(ova_deploy.tarfile, "open", return_value=tar_cm), \
         patch.object(ova_deploy, "_safe_tar_member", return_value=True):
        with pytest.raises(DeployError) as excinfo:
            ova_deploy._upload_disk(
                MagicMock(), "/tmp/x.ova", "disk1.vmdk",
                "https://esxi/nfc/disk1", 20,
            )

    message = str(excinfo.value)
    assert "Cannot extract disk1.vmdk from OVA" in message
    assert "Do not retry with this file; re-download or re-export the OVA" in message


def test_non_https_refusal_explains_fix_without_leaking_url_or_ticket() -> None:
    """Refusing a non-HTTPS URL must point at HTTPS config, never echo the URL."""
    url = (
        "http://esxi.example.internal:65000/nfc/ticket-abc123/disk1.vmdk"
        "?ticket=secret-ticket-xyz"
    )
    with pytest.raises(DeployError) as excinfo:
        ova_deploy._upload_disk(
            MagicMock(), "/tmp/x.ova", "disk1.vmdk", url, 20,
        )

    message = str(excinfo.value)
    assert "non-HTTPS" in message
    assert "vCenter/ESXi HTTPS" in message
    assert url not in message
    assert "esxi.example.internal" not in message
    assert "ticket-abc123" not in message
    assert "secret-ticket-xyz" not in message


def _fake_lease(device_urls):
    lease = MagicMock()
    lease.info.deviceUrl = device_urls
    return lease


def _deploy_against_lease(lease, tar_cm, disks):
    """Run the real deploy_ova upload path against a mocked lease."""
    import_spec_result = SimpleNamespace(
        error=None, warning=None, fileItem=[], importSpec=MagicMock(),
    )

    resource_pool = MagicMock()
    resource_pool.ImportVApp.return_value = lease

    content = MagicMock()
    content.ovfManager.CreateImportSpec.return_value = import_spec_result
    content.ovfManager.ParseDescriptor.return_value = SimpleNamespace(
        error=None, warning=None, network=[],
    )
    si = MagicMock()
    si.RetrieveContent.return_value = content

    dc = MagicMock()
    dc.vmFolder = MagicMock()
    cr = SimpleNamespace(resourcePool=resource_pool)

    with patch.object(ova_deploy, "find_datastore_by_name", return_value=MagicMock()), \
         patch.object(ova_deploy, "resolve_datacenter", return_value=dc), \
         patch.object(ova_deploy, "find_compute_resource", return_value=cr), \
         patch.object(ova_deploy, "_read_ovf_from_ova", return_value=("<ovf/>", disks)), \
         patch.object(ova_deploy, "get_verify_ssl", return_value=False), \
         patch.object(ova_deploy.tarfile, "open", return_value=tar_cm), \
         patch.object(ova_deploy, "_safe_tar_member", return_value=False):
        return ova_deploy.deploy_ova(si, "/tmp/x.ova", "vm1", "ds1")


def test_deploy_ova_does_not_wrap_a_hostile_member_refusal() -> None:
    """The deploy wrapper must not replace the authored refusal with '(ValueError)'."""
    lease = _fake_lease([
        SimpleNamespace(url="https://esxi/nfc/1", importKey="k1",
                        targetId="disk1.vmdk"),
    ])
    member = SimpleNamespace(name="disk1.vmdk", size=20, type=tarfile.REGTYPE)
    tar_cm = _tar_context(member, MagicMock())

    with pytest.raises(DeployError) as excinfo:
        _deploy_against_lease(lease, tar_cm, {"disk1.vmdk": 20})

    message = str(excinfo.value)
    assert "Unsafe tar member path: disk1.vmdk" in message
    assert "Do not retry with this file; obtain a re-exported OVA." in message
    assert "(ValueError)" not in message
    assert "the import lease was aborted" not in message


def test_abort_failure_keeps_refusal_and_marks_state_unconfirmed() -> None:
    """A failed abort must add uncertainty, not replace the authored refusal."""
    lease = _fake_lease([
        SimpleNamespace(url="https://esxi/nfc/1", importKey="k1",
                        targetId="disk1.vmdk"),
    ])
    lease.Abort.side_effect = RuntimeError("cleanup failed")
    member = SimpleNamespace(name="disk1.vmdk", size=20, type=tarfile.REGTYPE)
    tar_cm = _tar_context(member, MagicMock())

    with pytest.raises(DeployError) as excinfo:
        _deploy_against_lease(lease, tar_cm, {"disk1.vmdk": 20})

    message = str(excinfo.value)
    assert "Unsafe tar member path: disk1.vmdk" in message
    assert "state is unconfirmed" in message
    assert "cleanup failed" not in message
