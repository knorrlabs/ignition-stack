"""Write the files that deploy a generated project with the Stoker operator.

`Stoker <https://github.com/knorrlabs/stoker-operator>`_ syncs gateway config
from Git into gateways on Kubernetes. A generated project already has the layout
Stoker wants (``services/<gateway>/projects`` and ``config/resources``); this
module adds what the cluster needs on top:

* ``stoker/``: a GatewaySync, one Helm values file per gateway, a git-ignored
  Secret, and a README with the exact commands.
* ``services/<gateway>/config/resources/<mode>/``: a deployment-mode collection
  that lets Stoker call the gateway API. The local stack runs in ``dev`` mode
  and never loads it.

Why the mode collection is needed, verified on Ignition 8.3.6 (the result also
works on 8.3.11 and 2027.2.0-beta4): an API key can't be granted ``Authenticated/Roles/*``, and the default gateway permissions accept
nothing else, so every key gets HTTP 403 until ``security-levels`` defines a
custom level and ``security-properties`` accepts it. Commissioning rewrites
those permissions, so the values file skips it, which in turn means nothing
creates an admin user. The collection therefore carries one.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

from jinja2 import Environment, PackageLoader, StrictUndefined
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from ignition_stack.config.schema import GatewayConfig, ProjectConfig
from ignition_stack.ignition_version import image_version
from ignition_stack.pull import service_dir_name, source_gateways

OUTPUT_DIR = "stoker"
SECRET_FILE = "secrets/gateway-secrets.yaml"
SECRET_NAME = "gateway-secrets"
TOKEN_NAME = "stoker"
SECURITY_LEVEL = "Stoker"
DEFAULT_MODE = "prod"

# Collections with a fixed meaning to Ignition or to the local stack.
_RESERVED_MODES = frozenset({"system", "external", "core", "local", "dev"})
_MODE_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_NAMESPACE_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


class StokerExportError(Exception):
    """Raised when the export can't run as asked. Nothing has been written."""


@dataclass(frozen=True)
class StokerOptions:
    repo: str
    ref: str = "main"
    # Directory of this project inside the repository; empty when it is the root.
    repo_path: str = ""
    namespace: str | None = None
    mode: str = DEFAULT_MODE
    force: bool = False


@dataclass
class StokerExport:
    # Rendered in full before the first write, so an error leaves the project untouched.
    written: dict[Path, str] = field(default_factory=dict)
    kept: list[Path] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Credentials:
    api_key: str
    admin_password: str


def export_stoker(config: ProjectConfig, project_dir: Path, options: StokerOptions) -> StokerExport:
    """Write ``stoker/`` and each gateway's deployment-mode collection.

    Credentials survive a re-run as long as the Secret file does, and so do mode
    resources, which are meant to be edited by hand.
    """
    project_dir = Path(project_dir).resolve()
    namespace = options.namespace or _k8s_name(config.name)
    repo_path = options.repo_path.replace("\\", "/").strip("/")
    _validate(options, namespace, repo_path)

    out = project_dir / OUTPUT_DIR
    if out.exists() and not options.force:
        raise StokerExportError(f"{OUTPUT_DIR}/ already exists; pass --force to rewrite it (credentials and your edits under config/resources/{options.mode}/ are kept)")

    gateways = source_gateways(config)
    for gw in gateways:
        core = project_dir / "services" / service_dir_name(config, gw) / "config" / "resources" / "core"
        if not core.is_dir():
            raise StokerExportError(f"{core} is missing; run this from a project that ignition-stack generated")

    credentials = _read_credentials(out / SECRET_FILE)
    fresh = credentials is None
    if credentials is None:
        credentials = _Credentials(api_key=f"{TOKEN_NAME}:{_b64(secrets.token_bytes(32))}", admin_password=secrets.token_urlsafe(24))

    result = StokerExport(notes=_notes(config))
    for gw in gateways:
        resources_dir = project_dir / "services" / service_dir_name(config, gw) / "config" / "resources"
        _write_mode_collection(resources_dir, options.mode, credentials, result, rewrite_credentials=fresh)

    name = _k8s_name(config.name)
    context: dict[str, Any] = {
        "project": config.name,
        "name": name,
        "namespace": namespace,
        "repo": options.repo,
        "ref": options.ref,
        "mode": options.mode,
        "secret_name": SECRET_NAME,
        "api_key": credentials.api_key,
        "admin_password": credentials.admin_password,
        "gateways": [_gateway_context(config, gw, name, repo_path) for gw in gateways],
        "image": _chart_image(config.ignition_image),
        "services": sorted(config.service_instances, key=lambda inst: inst.id),
        "notes": result.notes,
    }
    env = Environment(loader=PackageLoader("ignition_stack.templates", "stoker"), undefined=StrictUndefined, keep_trailing_newline=True, autoescape=False)
    result.written[out / ".gitignore"] = "secrets/\n"
    result.written[out / "gatewaysync.yaml"] = env.get_template("gatewaysync.yaml.j2").render(context)
    result.written[out / SECRET_FILE] = env.get_template("secret.yaml.j2").render(context)
    for gw_context in context["gateways"]:
        result.written[out / "values" / f"{gw_context['name']}.yaml"] = env.get_template("values.yaml.j2").render(context, gw=gw_context)
    result.written[out / "README.md"] = env.get_template("README.md.j2").render(context)
    _write_all(result.written)
    (out / SECRET_FILE).chmod(0o600)
    return result


def _validate(options: StokerOptions, namespace: str, repo_path: str) -> None:
    if not options.repo.strip():
        raise StokerExportError("the Git repository URL is empty")
    if not _NAMESPACE_RE.match(namespace):
        raise StokerExportError(f"invalid namespace '{namespace}': use lowercase letters, digits and hyphens")
    if not _MODE_RE.match(options.mode) or options.mode in _RESERVED_MODES:
        raise StokerExportError(f"invalid mode '{options.mode}': use a lowercase name other than {', '.join(sorted(_RESERVED_MODES))}")
    if ".." in repo_path.split("/"):
        raise StokerExportError("--repo-path can't contain '..'")


def _k8s_name(name: str) -> str:
    return name.replace("_", "-").strip("-")


def _chart_image(image: str) -> dict[str, str]:
    """``image`` as the chart's separate registry, repository and tag values."""
    name = image.split("@", 1)[0]
    registry, _, repository = name.partition("/")
    # Docker's rule: the first part is a registry only if it looks like a host.
    if not repository or not (set(registry) & {".", ":"} or registry == "localhost"):
        registry, repository = "docker.io", name
    path, slash, last = repository.rpartition("/")
    return {"registry": registry, "repository": path + slash + last.partition(":")[0], "tag": image_version(image)}


def _gateway_context(config: ProjectConfig, gw: GatewayConfig, name: str, repo_path: str) -> dict[str, str]:
    source = f"services/{service_dir_name(config, gw)}"
    release = f"{name}-{_k8s_name(gw.name)}" if config.is_multi_gateway else name
    # Helm's usual naming: the chart name is appended unless the release has it.
    fullname = release if "ignition" in release else f"{release}-ignition"
    return {
        "name": gw.name,
        "edition": gw.ignition_edition,
        "source": f"{repo_path}/{source}" if repo_path else source,
        "release": release,
        "pod": f"{fullname}-gateway-0",
    }


def _notes(config: ProjectConfig) -> list[str]:
    """Parts of the local stack that this export leaves out, as Markdown sentences."""
    notes: list[str] = []
    backups = [gw.name for gw in config.gateways if gw.redundancy is not None and gw.redundancy.mode != "master"]
    if backups:
        notes.append(
            f"Redundancy: `{'`, `'.join(backups)}` is left out and its master runs alone. The Helm chart has its own setup, see "
            "[Redundancy](https://charts.ia.io/docs/ignition-helm-chart/installation/redundancy)."
        )
    if any(gw.gan_outgoing for gw in config.gateways):
        notes.append(
            "Gateway Network security settings: the local stack sets these through environment variables. `pull` does copy the outgoing connections, "
            "but they point at local names, so give each target a Service of that name or change the host in Git, then approve the connection."
        )
    modules = sorted({slug for gw in config.gateways for slug in gw.modules})
    if modules:
        notes.append(f"Third-party modules: `{'`, `'.join(modules)}`. Stoker syncs config, not `.modl` files, so install them through the Helm chart.")
    if any(gw.disable_builtins for gw in config.gateways):
        notes.append("Disabled built-in modules: all built-in modules run on the cluster gateways.")
    if any(gw.env for gw in config.gateways):
        notes.append("Custom gateway environment variables.")
    return notes


# --- deployment-mode collection -------------------------------------------


def _write_mode_collection(resources_dir: Path, mode: str, credentials: _Credentials, result: StokerExport, *, rewrite_credentials: bool) -> None:
    core = resources_dir / "core" / "ignition"
    target = resources_dir / mode

    def put(rel: str, data: dict[str, Any], *, overwrite: bool = False) -> None:
        path = target / rel
        if path.exists() and not overwrite:
            result.kept.append(path)
            return
        result.written[path] = json.dumps(data, indent=2) + "\n"

    def put_resource(rel: str, files: dict[str, dict[str, Any]], description: str, *, overwrite: bool = False) -> None:
        for filename, data in files.items():
            put(f"ignition/{rel}/{filename}", data, overwrite=overwrite)
        put(f"ignition/{rel}/resource.json", _resource(description, sorted(files)), overwrite=overwrite)

    put("config-mode.json", {"title": mode.capitalize(), "description": "", "enabled": True, "inheritable": True, "parent": "core"})

    # A project that customised these keeps its settings; the export only adds to them.
    levels = _add_security_level(_base_config(core, "security-levels"))
    put_resource("security-levels", {"config.json": levels}, "Adds the level that the Stoker API key holds.")
    permissions = _grant_gateway_access(_base_config(core, "security-properties"))
    put_resource("security-properties", {"config.json": permissions}, "Lets the Stoker API key read and scan the gateway.")

    if not (core / "identity-provider" / "default").is_dir():
        put_resource("identity-provider/default", {"config.json": _template("identity-provider")}, "Logs users in against the default user source.")
    put_resource(
        "user-source/default",
        {"config.json": _template("user-source"), "users.json": _admin_users(credentials.admin_password)},
        "Holds the admin user.",
        overwrite=rewrite_credentials,
    )
    put_resource(f"api-token/{TOKEN_NAME}", {"config.json": _api_token(credentials.api_key)}, "API key for the Stoker agent.", overwrite=rewrite_credentials)


def _resource(description: str, files: list[str]) -> dict[str, Any]:
    return {
        "scope": "A",
        "description": description,
        "version": 1,
        "restricted": False,
        "overridable": True,
        "files": files,
        "attributes": {"enabled": True},
    }


def _template(name: str) -> dict[str, Any]:
    """A resource as Ignition 8.3 writes it on a fresh install."""
    return json.loads((resources.files("ignition_stack.templates") / "stoker" / "security" / f"{name}.json").read_text(encoding="utf-8"))


def _base_config(core: Path, name: str) -> dict[str, Any]:
    path = core / name / "config.json"
    if not path.is_file():
        return _template(name)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise StokerExportError(f"{path} is not valid JSON: {exc}") from exc


def _child(levels: list[dict[str, Any]], name: str) -> dict[str, Any]:
    """The level called ``name``, added to ``levels`` when it isn't there."""
    for level in levels:
        if level.get("name") == name:
            return level
    level: dict[str, Any] = {"children": [], "name": name}
    levels.append(level)
    return level


def _add_security_level(config: dict[str, Any]) -> dict[str, Any]:
    authenticated = _child(config.setdefault("securityLevels", []), "Authenticated")
    level = _child(authenticated.setdefault("children", []), SECURITY_LEVEL)
    level.setdefault("description", "Held by the API key that the Stoker agent uses.")
    return config


def _grant_gateway_access(config: dict[str, Any]) -> dict[str, Any]:
    for key in ("readPermissions", "writePermissions"):
        permission = config.setdefault(key, {"type": "AnyOf", "securityLevels": []})
        levels = permission.setdefault("securityLevels", [])
        if not levels:
            continue  # no levels listed means the permission is open already
        if permission.get("type") != "AnyOf":
            raise StokerExportError(f"security-properties {key} requires all of its security levels; change it to any-of so the Stoker API key can be added")
        authenticated = _child(levels, "Authenticated")
        _child(authenticated.setdefault("children", []), SECURITY_LEVEL)
    return config


def _api_token(api_key: str) -> dict[str, Any]:
    raw = api_key.split(":", 1)[1]
    digest = hashlib.sha256(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))).digest()
    return {
        "profile": {
            "secureChannelRequired": False,  # the agent calls the gateway over loopback
            "securityLevels": [{"children": [{"children": [], "name": SECURITY_LEVEL}], "name": "Authenticated"}],
            "timestamp": int(time.time() * 1000),
            "type": "basic-token",
        },
        "settings": {"tokenHash": _b64(digest)},
    }


def _admin_users(password: str) -> dict[str, Any]:
    # Ignition's internal user source stores "[SALT]sha256(password + SALT)".
    salt = secrets.token_hex(4).upper()
    digest = hashlib.sha256((password + salt).encode()).hexdigest()
    role = str(uuid.uuid4())
    # Ignition can't load a user without these dates, and then rejects the login.
    now = datetime.now(UTC).strftime("%Y%m%d.%H%M%S000+0000")
    dates = {"createdDate": now, "lastModifiedDate": now}
    return {
        "users": [
            {
                "uuid": str(uuid.uuid4()),
                "username": "admin",
                "schedule": "Always",
                "password": f"[{salt}]{digest}",
                "passwordDate": now,
                "passwordHistory": [],
                **dates,
                "roles": [role],
                "extraProps": [],
                "scheduleAdjustments": [],
                "contactInfos": [],
            }
        ],
        "roles": [{"uuid": role, "rolename": "Administrator", **dates}],
    }


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


# --- output -----------------------------------------------------------------


def _read_credentials(path: Path) -> _Credentials | None:
    if not path.is_file():
        return None
    try:
        data = YAML(typ="safe").load(path.read_text(encoding="utf-8"))["stringData"]
        credentials = _Credentials(api_key=data["apiKey"], admin_password=data["adminPassword"])
        _api_token(credentials.api_key)  # fails on a key that isn't name:base64
    except (YAMLError, KeyError, TypeError, IndexError, AttributeError, ValueError) as exc:
        raise StokerExportError(f"{path} can't be read; fix it, or delete it to generate new credentials") from exc
    return credentials


def _write_all(files: dict[Path, str]) -> None:
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
