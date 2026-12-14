"""vLCM commands: depot images, readiness, status, and the gated upgrade."""

from __future__ import annotations

import typer
from rich.markup import escape
from rich.table import Table
from vmware_policy import audited, guarded

from vmware_aiops.cli._common import (
    ConfigOption,
    DryRunOption,
    TargetOption,
    _double_confirm,
    _get_connection,
    _resolve_target,
    cli_errors,
    console,
)

lcm_app = typer.Typer(
    help=(
        "ESXi image upgrades via vLCM: depot images, readiness, status, "
        "prepare, push, enable-image-mode, apply."
    )
)


def _rest(target: str | None, config):
    """REST client for the target. ``config`` is either an AppConfig (the
    commands that connected first already loaded one) or a --config path."""
    from vmware_aiops.config import AppConfig, load_config
    from vmware_aiops.rest.targets import rest_for_name

    cfg = config if isinstance(config, AppConfig) else load_config(config)
    return rest_for_name(target, config=cfg)


def _flag(value) -> str:
    """Three-valued display: True/False/None must not read the same."""
    if value is True:
        return "[green]yes[/]"
    if value is False:
        return "[red]no[/]"
    return "[yellow]unknown[/]"


def _print_findings(result: dict) -> None:
    for blocker in result.get("blockers") or []:
        console.print(f"[red]  ✗ {escape(str(blocker))}[/]")
    for field in result.get("unmeasured") or []:
        console.print(f"[yellow]  ? {escape(str(field))} could not be read — treat it as unknown[/]")


@lcm_app.command("images")
@cli_errors
@audited("list_lcm_base_images")
def images_cmd(
    target: TargetOption = None,
    config: ConfigOption = None,
) -> None:
    """List ESXi base images in the vCenter lifecycle depot.

    An image that is not listed cannot be chosen for an upgrade. If the list is
    empty, sync the depot or import an offline bundle in vSphere Client.
    """
    from vmware_aiops.rest import lcm

    rest = _rest(target, config)
    rows = lcm.list_base_images(rest)
    version = rest.product_version()
    if not rows:
        console.print("[yellow]The depot lists no base images.[/] Sync the depot or import an "
                      "offline bundle in vSphere Client — this tool does not sync it.")
        return
    table = Table(title=f"Base images in the depot (vCenter {version or 'unknown version'})")
    table.add_column("Version")
    table.add_column("Name")
    table.add_column("Released")
    for row in rows[:100]:
        table.add_row(
            escape(str(row.get("version") or "-")),
            escape(str(row.get("display_name") or row.get("name") or "-")),
            escape(str(row.get("release_date") or "-")),
        )
    console.print(table)


@lcm_app.command("readiness")
@cli_errors
@audited("get_esxi_upgrade_readiness")
def readiness_cmd(
    cluster: str,
    image: str | None = typer.Option(
        None, "--image", help="Target base-image version, e.g. 9.0.2-24500000"
    ),
    target: TargetOption = None,
    config: ConfigOption = None,
) -> None:
    """Check whether a cluster can be upgraded, and what blocks it. Changes nothing."""
    from vmware_aiops.ops.lcm_readiness import measure_upgrade_readiness

    si, cfg = _get_connection(target, config)
    rest = _rest(target, cfg)
    result = measure_upgrade_readiness(
        cluster_name=cluster, image_version=image, si=si, rest=rest
    )
    console.print(f"\n[bold cyan]Cluster '{escape(str(result['cluster']))}' ({escape(str(result['cluster_id']))}):[/]")
    console.print(f"  image mode: {_flag(result['image_mode'])}")
    console.print(f"  current image: {escape(str(result['current_image'])) if result['current_image'] else '[dim]not reported[/]'}")
    console.print(f"  target image: {escape(str(result['target_image'])) if result['target_image'] else '[dim]none chosen[/]'}")
    console.print(f"  vCenter: {escape(str(result['vcenter_version'])) if result['vcenter_version'] else '[yellow]unknown[/]'}")

    if result["hosts"]:
        table = Table(title="Hosts")
        table.add_column("Host")
        table.add_column("Version")
        table.add_column("Build")
        table.add_column("Maintenance")
        table.add_column("Powered-on VMs")
        for host in result["hosts"]:
            table.add_row(
                escape(str(host["name"])) if host["name"] else "[yellow]unknown[/]",
                escape(str(host["version"])) if host["version"] else "[yellow]unknown[/]",
                escape(str(host["build"])) if host["build"] else "-",
                _flag(host["maintenance_mode"]),
                "unknown" if host["powered_on_vm_count"] is None else str(host["powered_on_vm_count"]),
            )
        console.print(table)

    avail = result["depot"]["available_versions"]
    if avail is not None:
        console.print(f"  depot versions: {escape(', '.join(avail)) or '(none)'}")

    _print_findings(result)
    if result["blockers"]:
        console.print(f"[red]{len(result['blockers'])} blocker(s): fix these before an upgrade.[/]")
    elif result["unmeasured"]:
        console.print("[yellow]Some fields could not be read; readiness is not a pass.[/]")
    else:
        console.print("[green]No blockers reported.[/]")
    console.print(f"[dim]{escape(str(result['note']))}[/]")


@lcm_app.command("status")
@cli_errors
@audited("get_esxi_upgrade_status")
def status_cmd(
    cluster: str,
    target: TargetOption = None,
    config: ConfigOption = None,
) -> None:
    """Where the cluster's software state stands now. Changes nothing."""
    from vmware_aiops.ops.lcm_status import measure_upgrade_status

    si, cfg = _get_connection(target, config)
    rest = _rest(target, cfg)
    result = measure_upgrade_status(cluster_name=cluster, si=si, rest=rest)

    style = {"compliant": "green", "not_compliant": "red"}.get(result["stage"], "yellow")
    console.print(f"\n[bold cyan]Cluster '{escape(str(result['cluster']))}' ({escape(str(result['cluster_id']))}):[/]")
    console.print(f"  stage: [{style}]{escape(str(result['stage']))}[/] — {escape(str(result['stage_note']))}")
    console.print(f"  image mode: {_flag(result['image_mode'])}")
    console.print(f"  desired image: {escape(str(result['desired_image'])) if result['desired_image'] else '[dim]not reported[/]'}")
    console.print(f"  hosts at desired image: {_flag(result['hosts_at_desired_image'])}")

    compliance = result["compliance"]
    if compliance:
        console.print(
            "  compliance: status={s} compliant={c} non_compliant={n} unavailable={u} "
            "incompatible={i} scan_time={t}".format(
                s=escape(str(compliance["status"])),
                c=compliance["compliant"] if compliance["compliant"] is not None else "unknown",
                n=compliance["non_compliant"] if compliance["non_compliant"] is not None else "unknown",
                u=compliance["unavailable"] if compliance["unavailable"] is not None else "unknown",
                i=compliance["incompatible"] if compliance["incompatible"] is not None else "unknown",
                t=escape(str(compliance["scan_time"] or "unknown")),
            )
        )
    else:
        console.print("  compliance: [yellow]not readable[/]")

    drafts = result["drafts"]
    if drafts:
        ids = ", ".join(escape(str(draft)) for draft in drafts["ids"])
        console.print(f"  drafts: {drafts['count']}" + (f" ({ids})" if ids else " [dim](none)[/]"))
    else:
        console.print("  drafts: [yellow]not readable[/]")
    console.print(f"  last apply: {escape(str(result['last_apply']['status']))}")

    for field in result["unmeasured"]:
        console.print(f"[yellow]  ? {escape(str(field))} could not be read — treat it as unknown[/]")
    console.print(f"[dim]{escape(str(result['note']))}[/]")


def _print_radius(radius: dict) -> None:
    """What a confirmed apply would touch, in the operator's terms."""
    console.print(
        f"\n[bold cyan]Cluster '{escape(str(radius.get('cluster')))}' → "
        f"{escape(str(radius.get('target_image')))}[/]"
    )
    if radius.get("current_image"):
        console.print(f"  current image: {escape(str(radius['current_image']))}")
    if radius.get("desired_image"):
        console.print(f"  desired image: {escape(str(radius['desired_image']))}")
    if radius.get("draft"):
        console.print(f"  draft: {escape(str(radius['draft']))}")
    if radius.get("selected_host_ids") is not None:
        console.print("  selected host IDs: " + escape(
            ", ".join(radius["selected_host_ids"]) or "(empty selection)"
        ))
    hosts = radius.get("hosts") or []
    if hosts:
        table = Table(title="Hosts this will remediate")
        table.add_column("Host")
        table.add_column("Version")
        table.add_column("Maintenance")
        table.add_column("Powered-on VMs")
        for host in hosts:
            table.add_row(
                escape(str(host.get("name"))),
                escape(str(host.get("version"))),
                _flag(host.get("maintenance_mode")),
                "unknown"
                if host.get("powered_on_vm_count") is None
                else str(host["powered_on_vm_count"]),
            )
        console.print(table)
    _print_findings(radius)
    if radius.get("irreversible"):
        console.print(f"[bold red]{escape(str(radius['irreversible']))}[/]")


@lcm_app.command("prepare")
@cli_errors
@guarded("create_esxi_upgrade_draft", risk_level="medium")
def prepare_cmd(
    cluster: str,
    image: str = typer.Option(
        ..., "--image", help="Exact base-image version, e.g. 8.0.3-0.35.24280767"
    ),
    target: TargetOption = None,
    config: ConfigOption = None,
) -> None:
    """Create and scan an upgrade draft. Changes no desired state."""
    from vmware_aiops.ops.lcm_mgmt import prepare_upgrade

    si, cfg = _get_connection(target, config)
    rest = _rest(target, cfg)
    result = prepare_upgrade(si, rest, cluster_name=cluster, image_version=image)
    if result["action"] == "noop":
        console.print(f"[green]{escape(str(result['hint']))}[/]")
        return
    console.print(
        f"[green]Prepared draft {escape(str(result['draft']))} at "
        f"{escape(str(result['target_image']))}.[/]"
    )
    console.print(f"  validate task: {escape(str(result['validate_task']))}")
    console.print(f"  scan task: {escape(str(result['scan_task']))}")
    console.print(f"[dim]{escape(str(result['note']))}[/]")


@lcm_app.command("push")
@cli_errors
@guarded("push_esxi_upgrade_image", risk_level="medium")
def push_cmd(
    cluster: str,
    image: str = typer.Option(
        ..., "--image", help="The image the cluster is already committed to"
    ),
    host: list[str] | None = typer.Option(
        None, "--host", help="Host moref to stage onto; repeat; omit for all hosts"
    ),
    dry_run: DryRunOption = False,
    target: TargetOption = None,
    config: ConfigOption = None,
) -> None:
    """Pre-download a committed image onto hosts. No maintenance mode, no reboot."""
    from vmware_aiops.ops.lcm_stage import push_upgrade_image

    si, cfg = _get_connection(target, config)
    rest = _rest(target, cfg)
    preview = push_upgrade_image(
        si, rest, cluster_name=cluster, image_version=image, hosts=host
    )
    radius = preview["blast_radius"]
    _print_radius(radius)
    if dry_run:
        console.print("[dim]Dry run: nothing was staged.[/]")
        return
    if radius.get("blockers") or radius.get("unmeasured"):
        message = (radius.get("blockers") or ["an unreadable field"])[0]
        console.print(f"[red]Refused: {escape(str(message))}[/]")
        raise typer.Exit(1)
    typer.confirm(
        f"Stage image '{image}' on the hosts of cluster '{cluster}'?", abort=True
    )
    result = push_upgrade_image(
        si, rest, cluster_name=cluster, image_version=image, confirm=True, hosts=host
    )
    console.print(
        f"[green]Staging task {escape(str(result['stage_task']))} started.[/]"
    )
    console.print(f"[dim]{escape(str(result['note']))}[/]")


def _print_conversion(radius: dict) -> None:
    """What enabling image mode would touch, in the operator's terms."""
    console.print(
        f"\n[bold cyan]Cluster '{escape(str(radius.get('cluster')))}' → image mode[/]"
    )
    console.print(f"  current mode: {_flag(radius.get('image_mode'))}")
    console.print(f"  hosts: {radius.get('host_count')}")
    for host in radius.get("hosts") or []:
        console.print(
            "    "
            f"{escape(str(host.get('name') or host.get('host_id') or 'unknown'))} "
            f"{escape(str(host.get('version') or 'unknown'))}"
        )
    _print_findings(radius)
    if radius.get("irreversible"):
        console.print(f"[bold red]{escape(str(radius['irreversible']))}[/]")


@lcm_app.command("enable-image-mode")
@cli_errors
@guarded("enable_lcm_image_mode", risk_level="high")
def enable_image_mode_cmd(
    cluster: str,
    dry_run: DryRunOption = False,
    target: TargetOption = None,
    config: ConfigOption = None,
) -> None:
    """Convert a baseline cluster to image mode (near-irreversible, asks twice)."""
    from vmware_aiops.ops.lcm_convert import enable_image_mode, measure_conversion

    si, cfg = _get_connection(target, config)
    rest = _rest(target, cfg)
    radius = measure_conversion(si, rest, cluster_name=cluster)
    _print_conversion(radius)
    if dry_run:
        console.print("[dim]Dry run: nothing was changed.[/]")
        return
    if radius.get("blockers") or radius.get("unmeasured"):
        message = (radius.get("blockers") or ["an unreadable field"])[0]
        console.print(f"[red]Refused: {escape(str(message))}[/]")
        raise typer.Exit(1)

    _double_confirm(
        "将集群切换到镜像管理模式", cluster, _resolve_target(target), resource_type="Cluster"
    )
    result = enable_image_mode(si, rest, cluster_name=cluster, confirm=True)
    console.print(f"[green]Image mode enabled on '{escape(str(result['cluster']))}'.[/]")
    console.print(f"  check task: {escape(str(result['check_task']))}")
    console.print(f"  enable task: {escape(str(result['enable_task']))}")
    for warning in result.get("check_warnings") or []:
        console.print(f"[yellow]  ! {escape(str(warning['message']))}[/]")
    console.print(f"[dim]{escape(str(result['note']))}[/]")


@lcm_app.command("apply")
@cli_errors
@guarded("apply_esxi_upgrade", risk_level="critical")
def apply_cmd(
    cluster: str,
    image: str = typer.Option(
        ..., "--image", help="The exact image the prepared draft targets"
    ),
    accept_eula: bool = typer.Option(
        False,
        "--accept-eula",
        help="Accept VMware's EULA. Required to start remediation; never assumed.",
    ),
    draft: str | None = typer.Option(
        None, "--draft", help="Draft id from 'lcm prepare'; omit if only one exists"
    ),
    host: list[str] | None = typer.Option(
        None, "--host", help="Host moref to remediate; repeat; omit for all hosts"
    ),
    dry_run: DryRunOption = False,
    target: TargetOption = None,
    config: ConfigOption = None,
) -> None:
    """Commit a prepared draft and remediate hosts (destructive, asks twice)."""
    from vmware_aiops.ops.lcm_mgmt import apply_upgrade, measure_apply_blast_radius

    si, cfg = _get_connection(target, config)
    rest = _rest(target, cfg)
    radius = measure_apply_blast_radius(
        si, rest, cluster_name=cluster, image_version=image, draft_id=draft, hosts=host
    )
    if host is not None and not host:
        radius["blockers"].append(
            "No --host value was given. Omit --host to remediate every host; an "
            "empty list would remediate none."
        )
    _print_radius(radius)
    if dry_run:
        console.print("[dim]Dry run: nothing was committed or remediated.[/]")
        return
    if not accept_eula:
        raise typer.BadParameter(
            "--accept-eula is required to start remediation. The EULA is never "
            "accepted on the operator's behalf."
        )
    if radius.get("blockers") or radius.get("unmeasured"):
        message = (radius.get("blockers") or ["an unreadable field"])[0]
        console.print(f"[red]Refused: {escape(str(message))}[/]")
        raise typer.Exit(1)

    _double_confirm(
        "升级", cluster, _resolve_target(target), resource_type="Cluster"
    )
    result = apply_upgrade(
        si,
        rest,
        cluster_name=cluster,
        image_version=image,
        confirm=True,
        accept_eula=True,
        draft_id=draft,
        hosts=host,
    )
    console.print(
        f"[green]Commit {escape(str(result['commit']))} applied; remediation task "
        f"{escape(str(result['apply_task']))} started.[/]"
    )
    console.print(f"[dim]{escape(str(result['note']))}[/]")
