"""Copy projects and gateway config from a running stack back into ``services/``.

``create`` seeds each gateway's data volume once, on first boot. Everything a
user builds afterwards in the Designer or the gateway web UI lives only in that
Docker volume, so it can't be committed or deployed. :func:`pull_project` is the
return trip: it copies each gateway's ``projects/`` and its ``core`` and ``dev``
resource collections over the seed tree they came from.

A booted gateway also writes hundreds of resources of its own (built-in icons,
themes, JDBC drivers, default settings) plus local credentials. Those stay out
of the project; :func:`_is_skipped` is the single place that decides.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from ignition_stack.config.schema import GatewayConfig, ProjectConfig

GATEWAY_DATA_DIR = "/usr/local/bin/ignition/data"
COLLECTIONS = ("core", "dev")

# ``lastModification.actor`` values a gateway stamps on resources it creates
# itself. Edits made by a person carry their username; resources created
# through the REST API carry no actor at all.
_GENERATED_ACTORS = frozenset({"default", "system-init", "theme-manager", "8.3-migration"})

# Resources the gateway creates without one of the actors above, keyed by path
# within the collection, with the actor they carry until someone edits them.
_GENERATED_PATHS: dict[str, str | None] = {
    "ignition/database-driver/MySQL": None,
    "ignition/database-driver/Oracle Database": None,
    "ignition/database-driver/SQLite": None,
    "ignition/quickstart": None,
    "ignition/store-and-forward-engine/*": "unknown",
    "ignition/system-properties": "unknown",
}

# Never pulled, whoever edited them: runtime state, the gateway's own identity,
# and credentials that belong to the local stack only (its admin login and API
# keys must not follow the project into another environment).
_NEVER_PULLED = (
    "com.inductiveautomation.historian.enterprise/system-uid",
    "com.inductiveautomation.opcua/one-time",
    "ignition/api-token",
    "ignition/images/Builtin",
    "ignition/opc-connection/Ignition OPC UA Server",
    "ignition/tag-*/System",
    "ignition/user-source/default",
    "ignition/user-source/opcua-module",
    "ignition/user-source/temp",
)

_RESOURCE_FILES = ("resource.json", "unary-resource.json")


class PullError(Exception):
    """Raised when a gateway's files can't be read. Nothing has been written."""


@dataclass
class GatewayPull:
    """What a pull changed (or would change) for one gateway, as project-relative paths."""

    gateway: str
    added: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not (self.added or self.changed or self.removed)


# (compose service, path in the container, destination directory) -> None
Copier = Callable[[str, str, Path], None]


def service_dir_name(config: ProjectConfig, gateway: GatewayConfig) -> str:
    """The gateway's directory under ``services/`` (single-gateway stacks use ``ignition``)."""
    return gateway.name if config.is_multi_gateway else "ignition"


def source_gateways(config: ProjectConfig) -> list[GatewayConfig]:
    """Gateways that own their config. A redundant backup mirrors its master, so it is left out."""
    return [gw for gw in config.gateways if gw.redundancy is None or gw.redundancy.mode == "master"]


def pull_project(config: ProjectConfig, project_dir: Path, *, dry_run: bool = False, copy: Copier | None = None) -> list[GatewayPull]:
    """Bring every gateway's projects and config back into ``project_dir``.

    All gateways are read before anything is written, so a stopped or missing
    container leaves the project untouched.
    """
    project_dir = Path(project_dir).resolve()
    copy = copy or _compose_copier(project_dir)
    results: list[GatewayPull] = []
    with tempfile.TemporaryDirectory(prefix="ignition-stack-pull-") as tmp:
        snapshots: list[tuple[GatewayConfig, dict[str, Path], set[str]]] = []
        for gw in source_gateways(config):
            root = Path(tmp) / gw.name
            root.mkdir()
            copy(gw.name, f"{GATEWAY_DATA_DIR}/projects", root / "projects")
            copy(gw.name, f"{GATEWAY_DATA_DIR}/config/resources", root / "resources")
            if not (root / "resources" / "core").is_dir():
                raise PullError(f"gateway '{gw.name}' has no core config collection yet; wait for it to finish starting")
            snapshots.append((gw, *_select(root)))
        for gw, files, skipped in snapshots:
            base = project_dir / "services" / service_dir_name(config, gw)
            results.append(_apply(gw.name, files, skipped, base, project_dir, dry_run=dry_run))
    return results


def _compose_copier(project_dir: Path) -> Copier:
    def copy(service: str, src: str, dst: Path) -> None:
        cmd = ["docker", "compose", "cp", f"{service}:{src}", str(dst)]
        try:
            proc = subprocess.run(cmd, cwd=project_dir, capture_output=True, text=True, check=False)
        except FileNotFoundError as exc:
            raise PullError("docker was not found on PATH") from exc
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()
            raise PullError(f"could not copy {src} from '{service}'; start the stack with `docker compose up -d` first.\n{detail}")

    return copy


def _select(root: Path) -> tuple[dict[str, Path], set[str]]:
    """Split a gateway snapshot into files to pull and paths the gateway owns.

    Keys are relative to the gateway's ``services/<dir>/`` directory.
    """
    files: dict[str, Path] = {}
    skipped: set[str] = set()

    projects = root / "projects"
    for path in _walk(projects):
        files[f"projects/{path.relative_to(projects).as_posix()}"] = path

    for collection in COLLECTIONS:
        base = root / "resources" / collection
        for path in _walk(base):
            rel = path.relative_to(base)
            key = f"config/resources/{collection}/{rel.as_posix()}"
            if _is_skipped(base, rel):
                skipped.add(key)
            else:
                files[key] = path
    return files, skipped


def _walk(base: Path) -> list[Path]:
    """Every file under ``base`` except the gateway's ``.resources`` caches."""
    if not base.is_dir():
        return []
    return sorted(p for p in base.rglob("*") if p.is_file() and ".resources" not in p.relative_to(base).parts)


def _is_skipped(base: Path, rel: Path) -> bool:
    """Whether the gateway, not the user, owns the resource this file belongs to."""
    parents = [PurePosixPath(p.as_posix()) for p in rel.parents if p != Path(".")]
    if any(_match(p, pattern) for p in parents for pattern in _NEVER_PULLED):
        return True

    resource = next((p for p in rel.parents if p != Path(".") and any((base / p / name).is_file() for name in _RESOURCE_FILES)), None)
    if resource is None:
        return False  # config-mode.json and other loose files
    actor = _actor(base / resource)
    if actor in _GENERATED_ACTORS:
        return True
    return any(_match(PurePosixPath(resource.as_posix()), pattern) and actor == generated_by for pattern, generated_by in _GENERATED_PATHS.items())


def _match(path: PurePosixPath, pattern: str) -> bool:
    return len(path.parts) == len(PurePosixPath(pattern).parts) and path.match(pattern)


def _actor(resource_dir: Path) -> str | None:
    for name in _RESOURCE_FILES:
        try:
            data = json.loads((resource_dir / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        attributes = data.get("attributes") or {}
        return (attributes.get("lastModification") or {}).get("actor")
    return None


def _apply(gateway: str, files: dict[str, Path], skipped: set[str], base: Path, project_dir: Path, *, dry_run: bool) -> GatewayPull:
    """Mirror ``files`` onto ``base`` within the pulled directories, recording each change."""
    result = GatewayPull(gateway)

    def shown(rel: str) -> str:
        return (base / rel).relative_to(project_dir).as_posix()

    for rel, src in sorted(files.items()):
        dst = base / rel
        content = src.read_bytes()
        if dst.is_file():
            if dst.read_bytes() == content:
                continue
            result.changed.append(shown(rel))
        else:
            result.added.append(shown(rel))
        if not dry_run:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(content)

    for root in ("projects", *(f"config/resources/{c}" for c in COLLECTIONS)):
        for path in _walk(base / root):
            rel = path.relative_to(base).as_posix()
            if rel in files or rel in skipped or path.name == ".gitkeep":
                continue
            result.removed.append(shown(rel))
            if not dry_run:
                path.unlink()
                _prune_empty(path.parent, base / root)
    return result


def _prune_empty(directory: Path, stop: Path) -> None:
    while directory != stop and not any(directory.iterdir()):
        directory.rmdir()
        directory = directory.parent
