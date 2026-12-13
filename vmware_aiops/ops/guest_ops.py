"""Guest Operations: execute commands and transfer files inside VMs.

Requires VMware Tools running inside the guest OS.
Uses the GuestOperationsManager API (VIX-like, over SOAP).
"""

from __future__ import annotations

import logging
import os
import shlex
import stat
import tempfile
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from pyVmomi import vim

from vmware_policy import sanitize
from vmware_policy.hostpaths import check_host_path

from vmware_aiops.connection import get_verify_ssl
from vmware_aiops.ops.inventory import find_vm_by_name, require_instance_uuid
from vmware_aiops.ops.vm_lifecycle import VMNotFoundError

if TYPE_CHECKING:
    from pyVmomi.vim import ServiceInstance

logger = logging.getLogger(__name__)

_POLL_INTERVAL = 2  # seconds
_EXEC_TIMEOUT = 300  # seconds
_HTTP_TIMEOUT = 300  # seconds — file-transfer urlopen must never hang the MCP server

# Guest OS family constants (vm.guest.guestFamily)
_FAMILY_WINDOWS = "windowsGuest"
_FAMILY_LINUX = "linuxGuest"


class GuestOpsError(Exception):
    """Raised when a guest operation fails."""


def _require_vm_with_tools(
    si: ServiceInstance, vm_name: str, *, expect_instance_uuid: str | None = None
) -> vim.VirtualMachine:
    """Find VM and verify VMware Tools is running.

    With ``expect_instance_uuid`` (what a preview measured), a different VM
    under the same name raises VMChangedError.
    """
    vm = find_vm_by_name(si, vm_name)
    if vm is None:
        raise VMNotFoundError(
            f"VM '{vm_name}' not found. Run list_virtual_machines (vmware-monitor skill, "
            f"filter by name e.g. '{vm_name[:3]}*') to see available VMs and copy an "
            f"exact name — vSphere VM names are case-sensitive."
        )
    require_instance_uuid(vm, vm_name, expect_instance_uuid)
    if vm.runtime.powerState != vim.VirtualMachine.PowerState.poweredOn:
        raise GuestOpsError(
            f"VM '{vm_name}' is not powered on. Guest operations need a running guest: "
            f"run power_on_vm (CLI: vmware-aiops vm power-on '{vm_name}'), wait for the "
            f"guest to boot, then retry."
        )
    tools_status = vm.guest.toolsRunningStatus if vm.guest else None
    if tools_status != "guestToolsRunning":
        raise GuestOpsError(
            f"VMware Tools not running on '{vm_name}' (status: {tools_status}). "
            f"Install or start VMware Tools inside the guest, then check the new status "
            f"with get_vm_info (CLI: vmware-monitor vm info '{vm_name}') before retrying."
        )
    return vm


def _detect_shell(vm: vim.VirtualMachine) -> tuple[str, str]:
    """Detect guest OS shell from guestFamily. Returns (program_path, shell_flag)."""
    family = vm.guest.guestFamily if vm.guest else None
    if family == _FAMILY_WINDOWS:
        return ("C:\\Windows\\System32\\cmd.exe", "/c")
    return ("/bin/sh", "-c")


def _guest_auth(username: str, password: str) -> vim.vm.guest.NamePasswordAuthentication:
    """Build guest authentication spec."""
    auth = vim.vm.guest.NamePasswordAuthentication()
    auth.username = username
    auth.password = password
    auth.interactiveSession = False
    return auth


def guest_exec(
    si: ServiceInstance,
    vm_name: str,
    command: str,
    username: str,
    password: str,
    arguments: str = "",
    working_directory: str | None = None,
    timeout: int = _EXEC_TIMEOUT,
    *,
    expect_instance_uuid: str | None = None,
) -> dict:
    """Execute a command inside a VM via VMware Tools.

    Args:
        si: vSphere ServiceInstance.
        vm_name: Target VM name.
        command: Full path to the program (e.g. "/bin/bash", "C:\\Windows\\System32\\cmd.exe").
        username: Guest OS username.
        password: Guest OS password.
        arguments: Command arguments (e.g. "-c 'ls -la /tmp'").
        working_directory: Working directory inside the guest (optional).
        timeout: Max wait time in seconds (default 300).

    Returns:
        dict with keys: exit_code, stdout, stderr, timed_out.
    """
    vm = _require_vm_with_tools(si, vm_name, expect_instance_uuid=expect_instance_uuid)
    content = si.RetrieveContent()
    gom = content.guestOperationsManager
    pm = gom.processManager

    auth = _guest_auth(username, password)

    # Build process spec
    spec = vim.vm.guest.ProcessManager.ProgramSpec()
    spec.programPath = command
    spec.arguments = arguments
    if working_directory:
        spec.workingDirectory = working_directory

    # Start the process
    pid = pm.StartProgramInGuest(vm, auth, spec)
    logger.info("Started process PID %d in VM '%s': %s %s", pid, vm_name, command, arguments)

    # Poll for completion
    start = time.time()
    timed_out = False
    while True:
        elapsed = time.time() - start
        if elapsed > timeout:
            timed_out = True
            break

        processes = pm.ListProcessesInGuest(vm, auth, pids=[pid])
        if not processes:
            break
        proc = processes[0]
        if proc.exitCode is not None:
            # Process finished
            return {
                "exit_code": proc.exitCode,
                "stdout": "",
                "stderr": "",
                "timed_out": False,
                "command": f"{command} {arguments}".strip(),
                "pid": pid,
            }
        time.sleep(_POLL_INTERVAL)

    if timed_out:
        return {
            "exit_code": -1,
            "stdout": "",
            "stderr": f"Process timed out after {timeout}s",
            "timed_out": True,
            "command": f"{command} {arguments}".strip(),
            "pid": pid,
        }

    return {
        "exit_code": -1,
        "stdout": "",
        "stderr": "Process disappeared unexpectedly",
        "timed_out": False,
        "command": f"{command} {arguments}".strip(),
        "pid": pid,
    }


def guest_exec_with_output(
    si: ServiceInstance,
    vm_name: str,
    command: str,
    username: str,
    password: str,
    timeout: int = _EXEC_TIMEOUT,
    *,
    expect_instance_uuid: str | None = None,
) -> dict:
    """Execute a shell command inside a VM and capture stdout + stderr.

    Automatically detects guest OS (Linux/Windows) and uses the appropriate
    shell. Captures output by redirecting to a temp file, downloading it,
    then cleaning up.

    Args:
        si: vSphere ServiceInstance.
        vm_name: Target VM name.
        command: Shell command to run (e.g. "df -h" or "dir C:\\").
        username: Guest OS username.
        password: Guest OS password.
        timeout: Max wait time in seconds (default 300).

    Returns:
        dict with keys: exit_code, stdout, stderr, timed_out, command, os_family.
    """
    vm = _require_vm_with_tools(si, vm_name, expect_instance_uuid=expect_instance_uuid)
    family = vm.guest.guestFamily if vm.guest else None
    program, flag = _detect_shell(vm)

    # Temp file paths inside the guest
    run_id = uuid.uuid4().hex[:8]
    if family == _FAMILY_WINDOWS:
        tmp_out = f"C:\\Windows\\Temp\\vmops_{run_id}.txt"
        # Windows cmd.exe: redirect target doesn't need POSIX quoting.
        # The entire /c argument is passed as a single double-quoted string.
        wrapped = f"{command} > {tmp_out} 2>&1"
        shell_arg = f"{flag} \"{wrapped}\""
    else:
        tmp_out = f"/tmp/.vmops_{run_id}.txt"  # nosec B108 — path is inside the remote guest VM, not the local FS; name is uuid-randomized
        # POSIX: quote the redirect destination to guard against special chars,
        # then quote the whole wrapped string as a single shell argument.
        wrapped = f"{command} > {shlex.quote(tmp_out)} 2>&1"
        shell_arg = f"{flag} {shlex.quote(wrapped)}"

    # Run command with output redirection
    result = guest_exec(
        si, vm_name, program, username, password,
        arguments=shell_arg,
        timeout=timeout,
    )
    exit_code = result["exit_code"]
    timed_out = result["timed_out"]

    # Download the output file.  ``guest_download`` refuses an existing local
    # destination (overwrite=False), so the path must not be created ahead of
    # the transfer: a NamedTemporaryFile here made the guard reject every
    # capture, and the swallowed exception returned an empty stdout for every
    # command.  ``TemporaryDirectory`` yields a path that does not exist yet and
    # removes it afterwards.
    stdout = ""
    stderr = ""
    with tempfile.TemporaryDirectory(prefix="vmops-guest-out-") as local_dir:
        local_tmp = str(Path(local_dir) / "guest_output.txt")
        try:
            guest_download(si, vm_name, tmp_out, local_tmp, username, password)
            with open(local_tmp, "r", encoding="utf-8", errors="replace") as f:
                stdout = f.read()
        except Exception:
            # Not silent: an empty stdout with exit_code 0 reads as "the command
            # printed nothing", which is indistinguishable from a failed capture.
            stderr = ("Could not retrieve output file from guest. Check VMware Tools, "
                      "guest file permissions and transfer connectivity. The command may "
                      "already have run; do not automatically retry it.")
            logger.warning("Could not retrieve output file from guest; transfer details withheld")
        finally:
            # Best-effort cleanup of temp file in guest
            try:
                if family == _FAMILY_WINDOWS:
                    guest_exec(si, vm_name, "C:\\Windows\\System32\\cmd.exe",
                               username, password, arguments=f"/c del {tmp_out}")
                else:
                    guest_exec(si, vm_name, "/bin/sh", username, password,
                               arguments=f"-c 'rm -f {tmp_out}'")
            except Exception:
                pass

    return {
        "exit_code": exit_code,
        "stdout": sanitize(stdout.strip(), max_len=5000),
        "stderr": stderr,
        "timed_out": timed_out,
        "command": command,
        "os_family": family or "unknown",
    }


def guest_provision(
    si: "ServiceInstance",
    vm_name: str,
    username: str,
    password: str,
    steps: list[dict],
    timeout: int = 300,
    *,
    expect_instance_uuid: str | None = None,
) -> dict:
    """Provision a VM by running a sequence of guest operations.

    ``expect_instance_uuid`` (what a preview measured) is checked before every
    step, so a VM recreated under the same name mid-run stops the run there.

    Each step is a dict with a ``type`` key:

    - ``{"type": "exec", "command": "apt-get install -y nginx"}``
      Run a shell command (uses guest_exec_with_output).

    - ``{"type": "upload", "local_path": "/tmp/id_rsa.pub", "guest_path": "/root/.ssh/authorized_keys"}``
      Upload a local file into the guest.

    - ``{"type": "service", "name": "nginx", "action": "start"}``
      Start/stop/restart/enable a systemd service (Linux only).

    Steps are executed in order. Execution stops on the first failure
    (non-zero exit code or exception).

    Args:
        si: vSphere ServiceInstance.
        vm_name: Target VM name.
        username: Guest OS username.
        password: Guest OS password.
        steps: List of step dicts (see above).
        timeout: Per-step timeout in seconds (default 300).

    Returns:
        dict with keys:
          - success (bool)
          - completed_steps (int)
          - total_steps (int)
          - results (list of per-step dicts)
          - error (str or None)
    """
    results = []
    for i, step in enumerate(steps):
        step_type = step.get("type")
        step_result: dict = {"step": i + 1, "type": step_type, "success": False}
        try:
            if step_type == "exec":
                command = step["command"]
                step_result["command"] = command
                out = guest_exec_with_output(si, vm_name, command, username, password, timeout=timeout,
                                             expect_instance_uuid=expect_instance_uuid)
                step_result["exit_code"] = out["exit_code"]
                step_result["stdout"] = out["stdout"]
                step_result["timed_out"] = out["timed_out"]
                step_result["success"] = out["exit_code"] == 0 and not out["timed_out"]

            elif step_type == "upload":
                local_path = step["local_path"]
                guest_path = step["guest_path"]
                step_result["local_path"] = local_path
                step_result["guest_path"] = guest_path
                msg = guest_upload(si, vm_name, local_path, guest_path, username, password,
                                   expect_instance_uuid=expect_instance_uuid)
                step_result["message"] = msg
                step_result["success"] = True

            elif step_type == "service":
                name = step["name"]
                action = step.get("action", "start")
                step_result["service"] = name
                step_result["action"] = action
                command = f"systemctl {action} {name}"
                out = guest_exec_with_output(si, vm_name, command, username, password, timeout=timeout,
                                             expect_instance_uuid=expect_instance_uuid)
                step_result["exit_code"] = out["exit_code"]
                step_result["stdout"] = out["stdout"]
                step_result["success"] = out["exit_code"] == 0

            else:
                step_result["error"] = f"Unknown step type: '{step_type}'"
                results.append(step_result)
                return {
                    "success": False,
                    "completed_steps": i,
                    "total_steps": len(steps),
                    "results": results,
                    "error": f"Step {i + 1}: unknown type '{step_type}'",
                }

        except Exception as exc:
            step_result["error"] = str(exc)
            results.append(step_result)
            return {
                "success": False,
                "completed_steps": i,
                "total_steps": len(steps),
                "results": results,
                "error": f"Step {i + 1} ({step_type}) failed: {exc}",
            }

        results.append(step_result)
        if not step_result["success"]:
            return {
                "success": False,
                "completed_steps": i,
                "total_steps": len(steps),
                "results": results,
                "error": f"Step {i + 1} ({step_type}) failed with exit_code={step_result.get('exit_code')}",
            }

    return {
        "success": True,
        "completed_steps": len(steps),
        "total_steps": len(steps),
        "results": results,
        "error": None,
    }


def guest_upload(
    si: ServiceInstance,
    vm_name: str,
    local_path: str,
    guest_path: str,
    username: str,
    password: str,
    overwrite: bool = True,
    *,
    expect_instance_uuid: str | None = None,
) -> str:
    """Upload a file from the local machine to a VM via VMware Tools.

    Args:
        si: vSphere ServiceInstance.
        vm_name: Target VM name.
        local_path: Local file path to upload.
        guest_path: Destination path inside the guest.
        username: Guest OS username.
        password: Guest OS password.
        overwrite: Overwrite if file exists (default True).

    Returns:
        Success message string.
    """
    import urllib.request
    import ssl

    vm = _require_vm_with_tools(si, vm_name, expect_instance_uuid=expect_instance_uuid)
    content = si.RetrieveContent()
    gom = content.guestOperationsManager
    fm = gom.fileManager

    auth = _guest_auth(username, password)

    # Never this server's own config, tokens or audit log (HLD §18 step 0).
    check_host_path(local_path)
    # Read local file — must be an existing regular file (not a dir/device/fifo).
    local = Path(local_path).expanduser()
    if not local.is_file():
        raise ValueError(
            f"Local upload source is not an existing regular file: {local}. "
            f"This path is read on the machine running vmware-aiops, not inside the "
            f"guest. Check it exists, then pass an absolute path to --local."
        )
    if not os.access(local, os.R_OK):
        raise PermissionError(
            f"Cannot read local upload source: {local}. Grant read permission "
            f"(chmod +r) to the user running vmware-aiops, or pass a readable "
            f"path to --local."
        )
    file_data = _read_upload_source(local)

    file_size = len(file_data)

    # Create file attributes
    file_attr = vim.vm.guest.FileManager.FileAttributes()

    # Initiate file transfer (get upload URL)
    transfer_url = fm.InitiateFileTransferToGuest(
        vm, auth, guest_path, file_attr, file_size, overwrite
    )

    # Upload via HTTPS PUT
    # The URL returned may use the vCenter/ESXi hostname; honour target SSL config.
    verify_ssl = get_verify_ssl(si)
    ctx = ssl.create_default_context()
    if not verify_ssl:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # nosec B501 — only when target.verify_ssl=false

    req = urllib.request.Request(transfer_url, data=file_data, method="PUT")
    req.add_header("Content-Type", "application/octet-stream")
    req.add_header("Content-Length", str(file_size))

    with urllib.request.urlopen(  # nosec B310 — URL from vSphere API
        req, context=ctx, timeout=_HTTP_TIMEOUT
    ):
        pass

    logger.info(
        "Uploaded %d bytes to '%s:%s'", file_size, vm_name, guest_path
    )
    return f"Uploaded {file_size} bytes to {guest_path} on VM '{vm_name}'"


def _read_upload_source(local: Path) -> bytes:
    """Read the upload source without following a link swapped in after the checks.

    ``O_NOFOLLOW`` refuses a final symlink and ``O_NONBLOCK`` keeps a FIFO from
    blocking the worker; anything but a regular file is refused after opening.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(local, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(
                f"Local upload source is not a regular file: {local}. Pass a regular file."
            )
        if st.st_nlink > 1:  # another path shares it, possibly a protected one
            raise ValueError(
                f"Local upload source is a hard link: {local}. Copy the file and upload the copy."
            )
        with os.fdopen(fd, "rb") as f:
            fd = -1
            return f.read()
    finally:
        if fd != -1:
            os.close(fd)


def _write_download(local: Path, data: bytes, *, overwrite: bool) -> None:
    """Write a downloaded file without following a link swapped in after the checks.

    ``O_NOFOLLOW`` refuses a final symlink; ``O_EXCL`` keeps the no-overwrite
    promise even if a file appeared meanwhile; and a destination that is not a
    single regular file (a hard link shares its inode with another path, which
    may be a protected one) is refused before anything is truncated.
    """
    # O_NONBLOCK: an existing FIFO must not block the worker in open().
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    if not overwrite:
        flags |= os.O_EXCL
    fd = os.open(local, flags, 0o666)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink > 1:
            raise ValueError(
                "Choose a new local path: the destination is a hard link or not a regular "
                f"file, so writing it would change another file too. Path: {local}"
            )
        os.ftruncate(fd, 0)
        with os.fdopen(fd, "wb") as f:
            fd = -1
            f.write(data)
    finally:
        if fd != -1:
            os.close(fd)


def _check_download_destination(local_path: str, overwrite: bool) -> None:
    """Refuse a download destination that is not free to write.

    Three refusals, all raised before the transfer begins:

    * a **symlink**, always — the write would land wherever the link points,
      which is not the path the caller named. Consenting to replace a path is
      not consenting to replace something else, so ``overwrite`` does not open
      this one;
    * a **directory**, always — nothing this function can write replaces a
      directory, and ``open(dir, "wb")`` raises ``IsADirectoryError``, which
      ``_safe_error`` reduces to a bare class name that teaches the agent
      nothing;
    * an **existing file**, unless ``overwrite``. The caller is typically an
      agent, and the destination may be a path a model produced rather than one
      a human chose; a tool that replaces any writable file on the strength of
      that is a hazard regardless of how it is annotated. ``cp -n`` and
      ``curl --no-clobber`` make the same default, and the symlink guard above
      (which predates this) already refuses rather than clobbers.

    Each message leads with the remedy and ends with the path. That order is
    load-bearing: ``_safe_error`` runs ``sanitize(str(exc), 300)`` and the path
    is caller-supplied and unbounded, so a message that closed with its remedy
    would lose exactly the part the agent needs.
    """
    # Never this server's own config, tokens or audit log (HLD §18 step 0).
    check_host_path(local_path)
    local = Path(local_path).expanduser()
    if local.is_symlink():
        raise ValueError(
            "Refusing to write a download through a symlink. Pass a destination "
            "that is a regular file or does not exist yet, or remove the symlink "
            f"first, then retry. Destination: {local_path}"
        )
    if local.is_dir():
        raise ValueError(
            "Refusing to write a download over a directory. Pass a destination "
            "file path, including the file name, rather than the directory to "
            f"put it in. Destination: {local_path}"
        )
    if local.exists() and not overwrite:
        raise ValueError(
            "Refusing to overwrite an existing local file. Pass overwrite=true "
            "(CLI: --overwrite) to replace it deliberately, or choose a "
            f"destination that does not exist yet. Destination: {local_path}"
        )


def guest_download(
    si: ServiceInstance,
    vm_name: str,
    guest_path: str,
    local_path: str,
    username: str,
    password: str,
    overwrite: bool = False,
) -> str:
    """Download a file from a VM to the local machine via VMware Tools.

    Args:
        si: vSphere ServiceInstance.
        vm_name: Target VM name.
        guest_path: File path inside the guest to download.
        local_path: Local destination path.
        username: Guest OS username.
        password: Guest OS password.
        overwrite: Replace ``local_path`` if it already exists. Off by default:
            the caller is usually an agent and the destination may be a path a
            model invented, so silently replacing whatever is there is not a
            reasonable default. Never opens a symlink or a directory.

    Returns:
        Success message string.
    """
    import urllib.request
    import ssl

    # Checked before anything is transferred: refusing afterwards would have
    # paid for the guest read and the HTTPS GET to then throw the bytes away.
    _check_download_destination(local_path, overwrite=overwrite)

    vm = _require_vm_with_tools(si, vm_name)
    content = si.RetrieveContent()
    gom = content.guestOperationsManager
    fm = gom.fileManager

    auth = _guest_auth(username, password)

    # Initiate file transfer from guest (get download URL)
    transfer_info = fm.InitiateFileTransferFromGuest(vm, auth, guest_path)

    # Download via HTTPS GET
    # Honour target SSL config carried on the ServiceInstance.
    verify_ssl = get_verify_ssl(si)
    ctx = ssl.create_default_context()
    if not verify_ssl:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # nosec B501 — only when target.verify_ssl=false

    with urllib.request.urlopen(  # nosec B310 — URL from vSphere API
        transfer_info.url, context=ctx, timeout=_HTTP_TIMEOUT
    ) as resp:
        file_data = resp.read()

    local = Path(local_path).expanduser()
    local.parent.mkdir(parents=True, exist_ok=True)
    # The transfer took time: check again, then write without following a link.
    check_host_path(local_path)
    _write_download(local, file_data, overwrite=overwrite)

    logger.info(
        "Downloaded %d bytes from '%s:%s' to '%s'",
        len(file_data), vm_name, guest_path, local_path,
    )
    return (
        f"Downloaded {len(file_data)} bytes from {guest_path} "
        f"on VM '{vm_name}' to {local_path}"
    )
