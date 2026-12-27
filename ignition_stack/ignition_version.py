"""Ignition version strings, image tags, and compatibility lines.

A *line* is the boundary third-party modules are built against. Ignition 8.x
puts a new boundary at every minor (``8.1`` and ``8.3`` ship separate module
artifacts). From 2027 the version is ``YEAR.MONTH.PATCH`` and the boundary is
the year, so ``2027.2.0`` and a later ``2027.x`` release share the line
``2027``.

This module imports nothing from the package so the config schema and the
catalogs can both use it.
"""

from __future__ import annotations

import re

# First major version numbered by year instead of 8.x.
_FIRST_YEAR_MAJOR = 2027

_VERSION_RE = re.compile(r"^\d+\.\d+(\.\d+)?(-[0-9A-Za-z.]+)?$")


def ignition_line_of(version: str) -> str:
    """The compatibility line of a version (``8.3.6`` -> ``8.3``, ``2027.2.0`` -> ``2027``).

    A string that is not a version (an image tag such as ``latest``) is returned
    unchanged, so it matches no known line.
    """
    parts = version.split(".")
    if parts[0].isdigit() and int(parts[0]) >= _FIRST_YEAR_MAJOR:
        return parts[0]
    if len(parts) < 2:
        return version
    return f"{parts[0]}.{parts[1]}"


def is_version(value: str) -> bool:
    """Whether ``value`` looks like an Ignition version (``8.3.6``, ``2027.2.0-beta4``)."""
    return _VERSION_RE.match(value) is not None


def is_prerelease(version: str) -> bool:
    """Whether ``version`` is a beta or release candidate (``2027.2.0-beta4``)."""
    return is_version(version) and "-" in version


def image_version(image: str) -> str:
    """The tag of an image reference, or ``latest`` when it carries none.

    Ignores a ``@sha256:`` digest, and does not mistake a registry port
    (``registry:5000/ignition``) for a tag.
    """
    name = image.split("@", 1)[0].rsplit("/", 1)[-1]
    _, _, tag = name.partition(":")
    return tag or "latest"


def with_image_version(image: str, version: str) -> str:
    """``image`` retagged to ``version``, keeping its registry and repository."""
    base = image.split("@", 1)[0]
    prefix, slash, name = base.rpartition("/")
    return f"{prefix}{slash}{name.partition(':')[0]}:{version}"
