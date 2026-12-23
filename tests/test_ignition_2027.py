"""Ignition 2027: year-based compatibility lines, its own built-ins, and module refusal."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from ignition_stack.architectures import ArchOptions, build_architecture
from ignition_stack.catalog.builtins import builtin_catalog_for
from ignition_stack.catalog.registry import RegistryEntry
from ignition_stack.catalog.resolver import satisfies
from ignition_stack.cli import app
from ignition_stack.config import ProjectConfig
from ignition_stack.ignition_version import ignition_line_of, image_version, is_prerelease, with_image_version
from ignition_stack.services.resolver import ResolveError, resolve
from ignition_stack.wizard import applicable_steps, walk
from tests.test_wizard_back_nav import ScriptedPrompter

V2027 = "2027.2.0-beta4"
ONLY_2027 = {"beckhoff-ads-driver", "catalyst-agent", "catalyst-core", "enterprise-historian"}

runner = CliRunner()


def _create(tmp_path: Path, *args: str, name: str = "demo"):
    return runner.invoke(app, ["create", name, "-o", str(tmp_path), *args], env={"XDG_CONFIG_HOME": str(tmp_path / "cfg"), "XDG_CACHE_HOME": str(tmp_path / "cache")})


def _entry(line: str, floor: str) -> RegistryEntry:
    return RegistryEntry(
        name="charts",
        module_identifier="com.x.charts",
        module_version="1.0.0",
        min_ignition_version=floor,
        ignition_line=line,
        sha256="0" * 64,
        install_path="/usr/local/bin/ignition/user-lib/modules/x.modl",
        source="x",
    )


# --- versions ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("version", "line"),
    [("8.1.49", "8.1"), ("8.3.11", "8.3"), ("2027.2.0", "2027"), ("2027.2.0-beta4", "2027"), ("2027.8.1", "2027"), ("2028.2.0", "2028"), ("latest", "latest")],
)
def test_line_is_the_minor_for_8x_and_the_year_from_2027(version: str, line: str) -> None:
    assert ignition_line_of(version) == line


@pytest.mark.parametrize(
    ("image", "version"),
    [
        ("inductiveautomation/ignition:8.3.11", "8.3.11"),
        ("inductiveautomation/ignition", "latest"),
        ("registry:5000/ignition", "latest"),
        ("registry:5000/ignition:2027.2.0@sha256:abc", "2027.2.0"),
    ],
)
def test_image_version(image: str, version: str) -> None:
    assert image_version(image) == version


def test_with_image_version_keeps_the_registry() -> None:
    assert with_image_version("registry:5000/ia/ignition:8.3.11@sha256:abc", V2027) == f"registry:5000/ia/ignition:{V2027}"


def test_prerelease() -> None:
    assert is_prerelease(V2027)
    assert not is_prerelease("2027.2.0")


@pytest.mark.parametrize(
    ("entry", "gateway", "loads"),
    [
        (_entry("8.3", "8.3.0"), V2027, False),
        (_entry("2027", "2027.2.0"), "8.3.11", False),
        (_entry("2027", "2027.2.0"), V2027, True),
        (_entry("2027", "2027.2.0"), "2027.8.0", True),
        (_entry("2027", "2027.8.0"), "2027.2.0", False),
        # Recorded by a release that took "2027.2" for the line.
        (_entry("2027.2", "2027.2.0"), V2027, True),
    ],
)
def test_module_compatibility_across_lines(entry: RegistryEntry, gateway: str, loads: bool) -> None:
    assert satisfies(entry, gateway) is loads


# --- built-in modules ---------------------------------------------------------


def test_2027_adds_built_ins_that_8_3_does_not_ship() -> None:
    assert builtin_catalog_for("2027").slugs - builtin_catalog_for("8.3").slugs == ONLY_2027


def test_whitelist_lists_only_what_the_line_ships(tmp_path: Path) -> None:
    for name, version in (("old", "8.3.11"), ("new", V2027)):
        result = _create(tmp_path, "--arch", "basic", "--ignition-version", version, "--disable-builtin", "vision", name=name)
        assert result.exit_code == 0, result.output
    old, new = ((tmp_path / n / "docker-compose.yaml").read_text(encoding="utf-8") for n in ("old", "new"))
    assert "com.inductiveautomation.catalyst.core" not in old
    assert "com.inductiveautomation.catalyst.core" in new
    assert "com.inductiveautomation.vision" not in new


def test_disabling_a_2027_module_on_8_3_is_refused(tmp_path: Path) -> None:
    result = _create(tmp_path, "--arch", "basic", "--disable-builtin", "catalyst-core")
    assert result.exit_code == 2
    assert "catalyst-core" in result.output
    assert not (tmp_path / "demo").exists()


# --- create -------------------------------------------------------------------


def test_create_2027_stack(tmp_path: Path) -> None:
    result = _create(tmp_path, "--arch", "basic", "--ignition-version", V2027)
    assert result.exit_code == 0, result.output
    assert "prerelease" in result.output
    project = tmp_path / "demo"
    assert f"IGNITION_IMAGE=inductiveautomation/ignition:{V2027}\n" in (project / ".env").read_text(encoding="utf-8")
    assert "Ignition 2027 gateway" in (project / "docker-compose.yaml").read_text(encoding="utf-8")


@pytest.mark.parametrize("version", ["latest", "2027", "9.1.0", "8.1.49"])
def test_unsupported_version_exits_2(tmp_path: Path, version: str) -> None:
    result = _create(tmp_path, "--arch", "basic", "--ignition-version", version)
    assert result.exit_code == 2
    assert "unsupported --ignition-version" in result.output


def test_from_file_version_override(tmp_path: Path) -> None:
    saved = tmp_path / "saved.yaml"
    saved.write_text("name: demo\nignition_image: registry:5000/ignition:8.3.11\n", encoding="utf-8")
    result = _create(tmp_path, "-f", str(saved), "--ignition-version", V2027, "--dry-run")
    assert result.exit_code == 0, result.output
    assert yaml.safe_load(result.output)["ignition_image"] == f"registry:5000/ignition:{V2027}"


# --- modules without a 2027 build ---------------------------------------------


def test_iiot_is_refused_on_2027(tmp_path: Path) -> None:
    result = _create(tmp_path, "--arch", "basic", "--iiot", "--ignition-version", V2027)
    assert result.exit_code == 2
    assert "mqtt-engine" in result.output
    assert not (tmp_path / "demo").exists()


def test_iiot_still_works_on_any_8_3_patch() -> None:
    resolve(build_architecture("basic", "demo", ArchOptions(iiot=True, ignition_version="8.3.99")))


def test_mcp_dropin_is_refused_on_2027() -> None:
    config = ProjectConfig(name="demo", ignition_image=f"inductiveautomation/ignition:{V2027}", services=["n8n"], mcp_dropin=True)
    with pytest.raises(ResolveError, match="mcp-module"):
        resolve(config)


def test_custom_tag_is_not_checked() -> None:
    config = build_architecture("basic", "demo", ArchOptions(iiot=True))
    config.ignition_image = "registry.local/ignition:latest"
    resolve(config)


def test_registry_module_pinned_for_8_3_is_refused_when_moved_to_2027(make_modl, tmp_path: Path) -> None:
    env = {"XDG_CONFIG_HOME": str(tmp_path / "cfg"), "XDG_CACHE_HOME": str(tmp_path / "cache")}
    modl = make_modl(identifier="com.x.charts", name="Charts", required_ignition="8.3.0")
    assert runner.invoke(app, ["modules", "add", str(modl)], env=env).exit_code == 0
    assert _create(tmp_path, "--arch", "basic", "--module", "charts").exit_code == 0

    record = tmp_path / "demo" / ".ignition-stack" / "config.json"
    result = _create(tmp_path, "-f", str(record), "--ignition-version", V2027, name="moved")
    assert result.exit_code == 2
    assert "charts" in result.output


# --- wizard -------------------------------------------------------------------


def test_wizard_skips_iiot_on_2027_and_uses_its_modules() -> None:
    names = [s.name for s in applicable_steps({"architecture": "basic", "_ignition_version": V2027})]
    assert "iiot" not in names
    assert "iiot" in [s.name for s in applicable_steps({"architecture": "basic", "_ignition_version": "8.3.11"})]

    # architecture, database, edge role, redundancy, customize modules?, exposure, add a service?, summary
    prompter = ScriptedPrompter(["basic", "postgres", "none", False, False, "ports", False, "generate"])
    outcome = walk("demo", prompter, V2027)
    assert outcome.config.ignition_version == V2027
    assert set(outcome.options.disable_builtins) >= ONLY_2027
