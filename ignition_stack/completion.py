"""Shell-completion callbacks for dynamic CLI values.

Typer re-invokes the program on every ``<TAB>``, so these callbacks must be
cheap and must never raise - an exception here would surface as noise on the
user's shell line. They read only the in-memory architecture registry and the
local bundled ``modules.yaml``; they never touch the network.

Each callback takes the partial value the user has typed and returns the
matching candidates. Returning ``(value, help)`` tuples gives the richer
two-column completion menu that zsh and fish render.
"""

from __future__ import annotations

from ignition_stack.architectures import list_architectures


def complete_architecture(incomplete: str) -> list[tuple[str, str]]:
    """Architecture slugs (with their one-line summary) matching the typed prefix."""
    return [(a.slug, a.summary) for a in list_architectures() if a.slug.startswith(incomplete)]


# The Ignition Edge role names the architectures recognise. These are the string
# literals the architecture builders match ``edge_role`` against (see
# architectures/*.py); duplicated here as the completion vocabulary because
# there is no single registry of role names. 'none' is the sentinel that
# disables an architecture's default Edge role.
EDGE_ROLE_VALUES = ("frontend", "backend", "hub", "spoke", "gateway", "none")


def complete_edge_role(incomplete: str) -> list[str]:
    """Edge role names matching the typed prefix."""
    return [role for role in EDGE_ROLE_VALUES if role.startswith(incomplete)]


# Reverse-proxy modes the CLI accepts. Mirrors ReverseProxyConfig.mode:
# 'external' joins a proxy the user runs; 'scaffold' also lays down the
# etknorr/traefik-reverse-proxy README. Kept here as the completion vocabulary
# since the Literal lives in the pydantic model, not a runtime registry.
REVERSE_PROXY_VALUES = ("external", "scaffold")


def complete_reverse_proxy(incomplete: str) -> list[str]:
    """Reverse-proxy mode names matching the typed prefix."""
    return [mode for mode in REVERSE_PROXY_VALUES if mode.startswith(incomplete)]


def complete_iiot_broker(incomplete: str) -> list[tuple[str, str]]:
    """MQTT broker slugs (with summary) the IIoT overlay can wire to.

    Reads the bundled service catalog and offers only ``mqtt-broker`` kinds, the
    slugs ``--iiot-broker`` accepts. Degrades to no suggestions on any error so a
    TAB never breaks the shell line.
    """
    try:
        from ignition_stack.services.loader import load_all_services

        catalog = load_all_services()
    except Exception:
        return []
    return [(slug, m.summary) for slug, m in sorted(catalog.items()) if m.kind == "mqtt-broker" and slug.startswith(incomplete)]


# Roles `init --redundant` can pair. Only the singleton workhorse roles are
# eligible (a scale-out 'backend', a hub-and-spoke 'hub', a basic 'gateway');
# replicated 'frontend'/'spoke' tiers are rejected by the architecture builder,
# so they are intentionally absent here.
REDUNDANT_ROLE_VALUES = ("backend", "hub", "gateway")


def complete_redundant_role(incomplete: str) -> list[str]:
    """Redundancy-eligible role names matching the typed prefix."""
    return [role for role in REDUNDANT_ROLE_VALUES if role.startswith(incomplete)]


# Serialization formats `init --dry-run --output-format` accepts. Mirrors the
# `Format` literal in config/io.py; kept here as the completion vocabulary.
OUTPUT_FORMAT_VALUES = ("yaml", "json")


def complete_output_format(incomplete: str) -> list[str]:
    """Config dump format names matching the typed prefix."""
    return [fmt for fmt in OUTPUT_FORMAT_VALUES if fmt.startswith(incomplete)]


def complete_module_name(incomplete: str) -> list[str]:
    """Catalog entry slugs from the bundled catalog matching the typed prefix."""
    try:
        from ignition_stack.catalog.loader import load_catalog

        entries = load_catalog(None).entries
    except Exception:
        # Completion runs on every keystroke-with-TAB; a missing or malformed
        # catalog must degrade to "no suggestions", never break the shell line.
        return []
    return [entry.name for entry in entries if entry.name.startswith(incomplete)]


def complete_ignition_version(incomplete: str) -> list[str]:
    """The version each supported Ignition line was verified on."""
    try:
        from ignition_stack.catalog.builtins import default_builtin_catalog

        versions = default_builtin_catalog().ignition_versions.values()
    except Exception:
        return []
    return [v for v in versions if v.startswith(incomplete)]


def complete_disable_builtin(incomplete: str) -> list[tuple[str, str]]:
    """Built-in module slugs (with display name) matching the typed prefix.

    Reads the bundled built-in catalog; degrades to no suggestions on any error
    so a TAB never breaks the shell line.
    """
    try:
        from ignition_stack.catalog.builtins import default_builtin_catalog

        modules = default_builtin_catalog().modules
    except Exception:
        return []
    return [(m.slug, m.name) for m in modules if m.slug.startswith(incomplete)]


def complete_registry_module(incomplete: str) -> list[str]:
    """User-registry module slugs matching the typed prefix (for `create --module`).

    Reads the global registry; degrades to no suggestions on any error so a TAB
    never breaks the shell line.
    """
    try:
        from ignition_stack.catalog.registry import RegistryStore

        names = {e.name for e in RegistryStore().load().entries}
    except Exception:
        return []
    return sorted(n for n in names if n.startswith(incomplete))
