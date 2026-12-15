"""Validate HCL access metadata against the independent documented API contract.

Source (reviewed 2026-12-15):
https://developer.broadcom.com/xapis/vsphere-automation-api/latest/api/esx/settings/clusters/cluster/software/reports/hardware-compatibility/get/
The required identifier is VcIntegrity.HardwareCompatibility.Read, without lifecycle.
This test checks declared access metadata; it does not certify live RBAC or upgrade success.
"""
import pytest

from vmware_aiops.access_requirements import REQUIREMENTS


@pytest.mark.parametrize('tool', ['create_esxi_upgrade_draft', 'apply_esxi_upgrade'])
def test_hcl_uses_the_documented_privilege_identifier(tool):
    privileges = REQUIREMENTS[tool]
    assert 'VcIntegrity.HardwareCompatibility.Read' in privileges
    assert 'VcIntegrity.lifecycleHardwareCompatibility.Read' not in privileges
