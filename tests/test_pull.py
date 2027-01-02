"""``ignition-stack pull``: what comes back from a gateway, and what must not."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from ignition_stack import pull as pull_module
from ignition_stack.architectures import ArchOptions, build_architecture
from ignition_stack.cli import app
from ignition_stack.compose import write_project
from ignition_stack.pull import GATEWAY_DATA_DIR, PullError, pull_project
from ignition_stack.record import read_record

SEED = "services/ignition"
CORE = "config/resources/core"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    target = tmp_path / "demo"
    write_project(build_architecture("basic", "demo", ArchOptions()), target)
    return target


class FakeGateways:
    """Stands in for ``docker compose cp``, serving data directories on disk."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def boot(self, service: str, seed: Path) -> Path:
        """A data directory that starts from the project's seed, as the bootstrap does."""
        data = self.root / service
        shutil.copytree(seed / "projects", data / "projects")
        shutil.copytree(seed / "config", data / "config")
        return data

    def copy(self, service: str, src: str, dst: Path) -> None:
        source = self.root / service / src.removeprefix(f"{GATEWAY_DATA_DIR}/")
        if not source.is_dir():
            raise PullError(f"no container for {service}")
        shutil.copytree(source, dst)


@pytest.fixture
def gateways(tmp_path: Path) -> FakeGateways:
    return FakeGateways(tmp_path / "containers")


def _resource(data: Path, rel: str, *, actor: str | None = None, content: str = "{}", manifest: str = "resource.json") -> None:
    directory = data / CORE / rel
    directory.mkdir(parents=True, exist_ok=True)
    attributes = {} if actor is None else {"lastModification": {"actor": actor}}
    (directory / manifest).write_text(json.dumps({"attributes": attributes}))
    (directory / "config.json").write_text(content)


def _run(project: Path, gateways: FakeGateways, **kwargs: bool):
    return pull_project(read_record(project), project, copy=gateways.copy, **kwargs)


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_unchanged_gateway_changes_nothing(project: Path, gateways: FakeGateways) -> None:
    gateways.boot("gateway", project / SEED)
    before = _tree(project)
    assert all(r.is_empty for r in _run(project, gateways))
    assert _tree(project) == before


def test_pulls_projects_and_user_config(project: Path, gateways: FakeGateways) -> None:
    data = gateways.boot("gateway", project / SEED)
    (data / "projects/line1").mkdir()
    (data / "projects/line1/project.json").write_text('{"title": "Line 1"}')
    (data / "projects/.resources").mkdir()
    (data / "projects/.resources/cache").write_text("x")
    _resource(data, "ignition/tag-provider/plant", actor="eric")
    _resource(data, "ignition/user-source/operators")  # made through the API: no actor
    _resource(data, "ignition/tag-definition/plant/Line 1", manifest="unary-resource.json")

    [result] = _run(project, gateways)

    assert (project / SEED / "projects/line1/project.json").read_text() == '{"title": "Line 1"}'
    assert (project / SEED / CORE / "ignition/tag-provider/plant/config.json").is_file()
    assert (project / SEED / CORE / "ignition/user-source/operators/config.json").is_file()
    assert (project / SEED / CORE / "ignition/tag-definition/plant/Line 1/config.json").is_file()
    assert not (project / SEED / "projects/.resources").exists()
    assert len(result.added) == 7
    assert not result.changed and not result.removed


@pytest.mark.parametrize(
    ("rel", "actor"),
    [
        ("ignition/cobranding", "default"),
        ("ignition/security-properties", "system-init"),
        ("com.inductiveautomation.perspective/themes/dark-cool", "theme-manager"),
        ("ignition/translations", "8.3-migration"),
        ("ignition/system-properties", "unknown"),
        ("ignition/store-and-forward-engine/db", "unknown"),
        ("ignition/database-driver/MySQL", None),
        ("ignition/quickstart", None),
        ("ignition/images/Builtin/icons/48/stop.png", None),
        ("ignition/tag-definition/System/Gateway/Database", None),
        # Each gateway has its own historian ID (Ignition 2027).
        ("com.inductiveautomation.historian.enterprise/system-uid", "system"),
        # Local credentials stay local even after someone edits them.
        ("ignition/user-source/default", "admin"),
        ("ignition/api-token/my-key", "admin"),
        ("ignition/opc-connection/Ignition OPC UA Server", "unknown"),
        ("com.inductiveautomation.opcua/one-time", "unknown"),
    ],
)
def test_leaves_gateway_owned_resources_behind(project: Path, gateways: FakeGateways, rel: str, actor: str | None) -> None:
    data = gateways.boot("gateway", project / SEED)
    _resource(data, rel, actor=actor)
    assert all(r.is_empty for r in _run(project, gateways))
    assert not (project / SEED / CORE / rel).exists()


@pytest.mark.parametrize("rel", ["ignition/system-properties", "ignition/database-driver/MySQL", "ignition/security-properties"])
def test_pulls_built_in_resources_once_edited(project: Path, gateways: FakeGateways, rel: str) -> None:
    data = gateways.boot("gateway", project / SEED)
    _resource(data, rel, actor="admin")
    _run(project, gateways)
    assert (project / SEED / CORE / rel / "config.json").is_file()


def test_removes_what_the_gateway_deleted(project: Path, gateways: FakeGateways) -> None:
    data = gateways.boot("gateway", project / SEED)
    old = project / SEED / "projects/old"
    old.mkdir()
    (old / "project.json").write_text("{}")
    shutil.rmtree(data / CORE / "ignition/database-connection")
    # Other collections are not the local gateway's to change.
    other = project / SEED / "config/resources/prod/config-mode.json"
    other.parent.mkdir()
    other.write_text("{}")

    [result] = _run(project, gateways)

    assert not old.exists()
    assert not (project / SEED / CORE / "ignition/database-connection").exists()
    assert (project / SEED / "projects/.gitkeep").is_file()
    assert other.is_file()
    assert len(result.removed) == 3


def test_keeps_a_project_file_the_filter_skips(project: Path, gateways: FakeGateways) -> None:
    """Someone who committed, say, cobranding by hand must not lose it."""
    _resource(project / SEED, "ignition/cobranding", actor="default", content='{"mine": true}')
    gateways.boot("gateway", project / SEED)
    _run(project, gateways)
    assert (project / SEED / CORE / "ignition/cobranding/config.json").read_text() == '{"mine": true}'


def test_dry_run_reports_without_writing(project: Path, gateways: FakeGateways) -> None:
    data = gateways.boot("gateway", project / SEED)
    (data / "projects/line1").mkdir()
    (data / "projects/line1/project.json").write_text("{}")
    (data / CORE / "config-mode.json").write_text("{}")
    before = _tree(project)
    [result] = _run(project, gateways, dry_run=True)
    assert result.added == [f"{SEED}/projects/line1/project.json"]
    assert result.changed == [f"{SEED}/{CORE}/config-mode.json"]
    assert _tree(project) == before


def test_multi_gateway_skips_the_redundant_backup(tmp_path: Path, gateways: FakeGateways) -> None:
    project = tmp_path / "so"
    write_project(build_architecture("scale-out", "so", ArchOptions(redundant_role="backend")), project)
    for name in ("frontend", "backend"):  # the backup has no container: asking for it would fail
        gateways.boot(name, project / "services" / name)
    assert [r.gateway for r in _run(project, gateways)] == ["frontend", "backend"]


def test_one_unreadable_gateway_leaves_the_project_untouched(tmp_path: Path, gateways: FakeGateways) -> None:
    project = tmp_path / "so"
    write_project(build_architecture("scale-out", "so", ArchOptions()), project)
    data = gateways.boot("frontend", project / "services/frontend")
    (data / CORE / "config-mode.json").write_text("{}")
    before = _tree(project)
    with pytest.raises(PullError):
        _run(project, gateways)
    assert _tree(project) == before


def test_cli_reports_a_stopped_stack(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_project_dir: Path):
        def copy(service: str, _src: str, _dst: Path) -> None:
            raise PullError(f"could not copy from '{service}'")

        return copy

    monkeypatch.setattr(pull_module, "_compose_copier", refuse)
    result = CliRunner().invoke(app, ["pull", str(project)])
    assert result.exit_code == 1
    assert "could not copy" in result.stdout


def test_cli_rejects_a_directory_without_a_record(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["pull", str(tmp_path)])
    assert result.exit_code == 2
