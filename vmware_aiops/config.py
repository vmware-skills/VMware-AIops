"""Configuration management for VMware AIops.

Loads targets and settings from YAML config file + environment variables.
Passwords are NEVER stored in config files — always via environment variables.
"""

from __future__ import annotations

from vmware_policy.fsperms import check_secret_file

import base64
import binascii
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml
from dotenv import dotenv_values, load_dotenv, set_key

CONFIG_DIR = Path.home() / ".vmware-aiops"
CONFIG_FILE = CONFIG_DIR / "config.yaml"
ENV_FILE = CONFIG_DIR / ".env"

_log = logging.getLogger("vmware-aiops.config")

_PW_KEY_RE = re.compile(r"[A-Z][A-Z0-9_]*_PASSWORD")


def _is_b64_token(value: str) -> tuple[bool, str]:
    """Return ``(True, decoded)`` if ``value`` is a valid ``b64:`` token, else ``(False, "")``.

    Recognises already-encoded values (for idempotency) and decodes on read. A
    value that merely *starts with* ``b64:`` but is not valid base64 (e.g. a real
    password ``b64:hunter2``) is NOT a token — it is treated as plaintext, so such
    a password still round-trips correctly instead of being corrupted.
    """
    if not value.startswith("b64:"):
        return (False, "")
    try:
        return (True, base64.b64decode(value[4:], validate=True).decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return (False, "")


def _decode_secret(value: str) -> str:
    """Decode a ``b64:`` token; any other value passes through unchanged.

    Obfuscation to defeat casual grep — NOT encryption.
    """
    ok, decoded = _is_b64_token(value)
    return decoded if ok else value


def _autoencode_env_file(env_file: Path) -> None:
    """Rewrite plaintext ``*_PASSWORD`` values in .env to grep-safe ``b64:`` form.

    Values are read and written through python-dotenv's own parser/serializer
    (``dotenv_values`` + ``set_key``), so the stored value is exactly what
    ``load_dotenv`` would return — quoting, inline comments, and trailing
    whitespace are handled identically and the secret never drifts from the
    configured one. Idempotent (already-``b64:`` tokens are skipped); only
    ``*_PASSWORD`` keys are touched. Obfuscation, not encryption.
    """
    if not env_file.exists():
        return
    try:
        parsed = dotenv_values(env_file)
    except OSError:
        return

    changed = False
    for key, value in parsed.items():
        if not value or not _PW_KEY_RE.fullmatch(key) or _is_b64_token(value)[0]:
            continue
        encoded = "b64:" + base64.b64encode(value.encode("utf-8")).decode("ascii")
        try:
            set_key(str(env_file), key, encoded, quote_mode="never")
            changed = True
        except OSError as exc:
            _log.warning("Could not auto-encode %s in %s: %s", key, env_file, exc)

    if not changed:
        return
    try:
        os.chmod(env_file, 0o600)
    except OSError:
        pass
    _log.warning(
        "Auto-encoded plaintext password(s) in %s to b64: (grep-safe; "
        "obfuscation, not encryption).",
        env_file,
    )


# Auto-encode any plaintext passwords in .env, then load it into the environment
_autoencode_env_file(ENV_FILE)
load_dotenv(ENV_FILE)


def _check_env_permissions() -> None:
    """Warn if the .env file is readable by anyone but its owner.

    Delegates to ``vmware_policy.fsperms.check_secret_file`` so this hot path and
    ``doctor`` answer the same question the same way. They did not: doctor was
    moved to the three-state check while this stayed on a POSIX mode-bit test, so
    a single command on Windows printed both

        Security warning: <config dir>/.env has permissions 0o666 (should be 600).
        Run: chmod 600 ...                      <- here, red, and chmod is a no-op
        .env permissions | PASS | This platform does not express file
        permissions as POSIX mode bits ... run: icacls ...   <- doctor, green

    about the same file in the same run. The remedy printed here was the one that
    does nothing on the platform being warned about.

    ``unknown`` (a platform with no POSIX mode bits) is deliberately silent here:
    it is not a finding, and doctor is where a nuanced verdict belongs. Only an
    actually-too-open file warns.
    """
    check = check_secret_file(ENV_FILE)
    if check.verdict == "too_open":
        _log.warning("Security warning: %s", check.message)


_check_env_permissions()



class UnknownTargetError(KeyError):
    """A target name that is not in config.yaml. A KeyError, as callers expect,
    but its own type so the MCP hint can tell it from a programming slip."""

class ConfigError(OSError):
    """A configuration problem the operator can fix, safe to show an agent.

    Subclasses ``OSError`` so the CLI paths that already catch ``OSError`` keep
    working. The point of the narrow type is the MCP path: ``_safe_error``
    passes this through verbatim, and passing through bare ``OSError`` also
    passed through TLS, DNS and socket errors carrying hostnames and URLs.
    """


@dataclass(frozen=True)
class TargetConfig:
    """A vCenter or ESXi connection target."""

    name: str
    host: str
    config_username: str
    """Username as written in config.yaml. Read :attr:`username` instead — the
    env var overrides this, and the override is what actually gets used."""
    type: Literal["vcenter", "esxi"] = "vcenter"
    port: int = 443
    verify_ssl: bool = True
    environment: str = ""
    """Which environment this target is, e.g. production / staging / lab.

    An optional label. A ``deny`` rule may scope itself to an environment
    (for example, refusing a tool only where ``environment: production``); a
    target that declares none is simply not matched by such a rule and is
    never refused for lacking a label. See :mod:`vmware_policy.environment`.
    """

    @property
    def username(self) -> str:
        """Username for this target, env var winning over config.yaml.

        Resolved on every access, exactly like :attr:`password`. Reading it
        once at load time would split the pair the override exists to keep
        whole: a secret sidecar that rotates both halves mid-process would
        move the password and leave the username behind, and the login would
        use an account/password combination that was never issued together.
        """
        return os.environ.get(
            f"VMWARE_{self.name.upper().replace('-', '_')}_USERNAME",
            self.config_username,
        )

    @property
    def password(self) -> str:
        env_key = f"VMWARE_{self.name.upper().replace('-', '_')}_PASSWORD"
        pw = os.environ.get(env_key, "")
        if not pw:
            raise ConfigError(
                # Remedy before path, for the reason given in load_config:
                # this reaches an agent through sanitize(str(exc), 300) and the
                # unbounded part is the path, so anything after it is what a
                # long home directory removes.
                f"Password not found for target '{self.name}'. Run "
                f"'vmware-aiops init' to set it, then 'vmware-aiops doctor' to "
                f"verify. Or set {env_key} in the environment, or add "
                f"{env_key}=<password> to the .env file (chmod 600): {ENV_FILE}"
            )
        return _decode_secret(pw)


@dataclass(frozen=True)
class ScannerConfig:
    """Scanner daemon settings."""

    enabled: bool = True
    interval_minutes: int = 15
    log_types: tuple[str, ...] = ("vpxd", "hostd", "vmkernel")
    severity_threshold: str = "warning"
    lookback_hours: int = 1


@dataclass(frozen=True)
class NotifyConfig:
    """Notification settings."""

    log_file: str = str(CONFIG_DIR / "scan.log")
    webhook_url: str = ""
    webhook_timeout: int = 10


@dataclass(frozen=True)
class AppConfig:
    """Top-level application config."""

    targets: tuple[TargetConfig, ...] = ()
    scanner: ScannerConfig = field(default_factory=ScannerConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)

    def get_target(self, name: str) -> TargetConfig:
        for t in self.targets:
            if t.name == name:
                return t
        available = ", ".join(t.name for t in self.targets)
        raise UnknownTargetError(
            f"Target '{name}' not found. Available: {available}. "
            f"Pass target=<one of those names> (CLI: --target), or add the target to "
            f"{CONFIG_FILE} and re-run."
        )

    def environment_for(self, name: str | None) -> str:
        """Return the environment declared by ``name``, or by the default target.

        An empty name means "the caller omitted --target", which resolves to
        ``default_target`` — the same target the connection layer would use, so
        policy and connection never disagree about which host is in play.
        Returns "" when the target is unknown or declares nothing.
        """
        try:
            target = self.get_target(name) if name else self.default_target
        except (KeyError, ValueError):
            return ""
        return target.environment

    @property
    def default_target(self) -> TargetConfig:
        if not self.targets:
            raise ValueError(
                f"No targets configured in {CONFIG_FILE}. "
                f"Run 'vmware-aiops init' to create one, then 'vmware-aiops doctor' to verify."
            )
        return self.targets[0]


def resolve_config_path(config_path: Path | None = None) -> Path:
    """Which config file this skill will read: explicit arg, env var, default.

    The single place that precedence lives. Before 2026-08-30 it was written
    out three times and no two of them agreed: this function's job was done
    inline in ``load_config``, which ignored ``VMWARE_AIOPS_CONFIG`` entirely;
    the MCP server read the variable itself and passed the result down; and the
    doctor checked ``CONFIG_FILE``. So the agent's tools opened one file while
    the CLI and the doctor opened another, and the doctor reported that other
    one green. The variable is this skill's advertised ``primaryEnv``, so the
    CLI honouring it is the documented behaviour — ignoring it was the bug.
    Copies of a rule do not disagree loudly; they disagree slowly (形态 #6).
    """
    if config_path is not None:
        return Path(config_path).expanduser()
    env_override = os.environ.get("VMWARE_AIOPS_CONFIG")
    # MCP clients pass env values verbatim, and the setup guides' snippets say
    # "~/.vmware-…/config.yaml" — unexpanded, that path never exists.
    return Path(env_override).expanduser() if env_override else CONFIG_FILE


def load_config(config_path: Path | None = None) -> AppConfig:
    """Load config from YAML file, with env var overrides for passwords."""
    path = resolve_config_path(config_path)
    if not path.exists():
        # Remedy first, path once, at the end — and that ordering is
        # load-bearing. The MCP layer renders this through
        # sanitize(str(exc), 300); the path is unbounded and interpolating it
        # twice paid for it twice, so on a long home directory the tail — the
        # part telling you what to do — was the part that got cut. The family's
        # Windows test host (C:\Users\Administrator) is longer than the
        # developer's, which is exactly the population that lost it (形态 #3).
        raise FileNotFoundError(
            f"Config file not found. Run 'vmware-aiops init' to create it, or "
            f"copy config.example.yaml into place and edit it. Expected at: {path}"
        )

    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    if isinstance(raw, dict) and "read_only" in raw:
        _log.warning(
            "'read_only' in config is no longer honored (the skill-level read-only "
            "switch was removed in v1.8.7). To run this agent read-only, point it at "
            "a read-only vCenter/NSX service account (RBAC) — enforced at the "
            "platform. Remove the 'read_only' key to silence this warning."
        )

    # Diagnose structural mistakes at the same accesses that failed before.
    # Keep the existing falsey-document fallback and ignore unknown keys.
    remedy = "Run 'vmware-aiops init', or repair config.yaml using config.example.yaml."
    if not isinstance(raw, dict):
        raise ConfigError(f"Invalid configuration: expected a mapping. {remedy}")
    target_rows = raw.get("targets", [])
    try:
        iter(target_rows)
    except TypeError:
        raise ConfigError(
            f"Invalid configuration at targets: expected an iterable of target mappings. {remedy}"
        ) from None
    for index, row in enumerate(target_rows):
        if not isinstance(row, dict):
            raise ConfigError(
                f"Invalid configuration at targets[{index}]: expected a mapping. {remedy}"
            )
        for key in ("name", "host"):
            if key not in row:
                raise ConfigError(
                    f"Invalid configuration at targets[{index}]: missing '{key}'. {remedy}"
                )
    for section in ("scanner", "notify"):
        if section in raw and not isinstance(raw[section], dict):
            raise ConfigError(
                f"Invalid configuration at {section}: expected a mapping. {remedy}"
            )

    # `username` is a property on TargetConfig, resolved env-first at access
    # time like `password`. See TargetConfig.username for why late binding
    # matters here.
    targets = tuple(
        TargetConfig(
            name=t["name"],
            host=t["host"],
            config_username=t.get("username", "administrator@vsphere.local"),
            type=t.get("type", "vcenter"),
            port=t.get("port", 443),
            verify_ssl=t.get("verify_ssl", True),
            environment=str(t.get("environment", "") or "").strip(),
        )
        for t in target_rows
    )

    scanner_raw = raw.get("scanner", {})
    try:
        log_types = tuple(scanner_raw.get("log_types", ["vpxd", "hostd", "vmkernel"]))
    except TypeError:
        raise ConfigError(
            f"Invalid configuration at scanner.log_types: expected an iterable. {remedy}"
        ) from None
    scanner = ScannerConfig(
        enabled=scanner_raw.get("enabled", True),
        interval_minutes=scanner_raw.get("interval_minutes", 15),
        log_types=log_types,
        severity_threshold=scanner_raw.get("severity_threshold", "warning"),
        lookback_hours=scanner_raw.get("lookback_hours", 1),
    )

    notify_raw = raw.get("notify", {})
    notify = NotifyConfig(
        log_file=notify_raw.get("log_file", str(CONFIG_DIR / "scan.log")),
        webhook_url=notify_raw.get("webhook_url", ""),
        webhook_timeout=notify_raw.get("webhook_timeout", 10),
    )

    return AppConfig(
        targets=targets,
        scanner=scanner,
        notify=notify,
    )
