"""Static package metadata surfaced to CLI commands and documentation.

Purpose
-------
Expose the current project metadata as simple constants. The version is kept
in sync with ``pyproject.toml`` by the bump, commit and push pipelines, so
runtime code does not query packaging metadata.

Contents
--------
* Module-level constants describing the published package.
* :func:`print_info` rendering the constants for the CLI ``info`` command.

System Role
-----------
A top-level module outside the layered packages, imported by ``cli``,
``composition`` and ``config`` to present project information without invoking
packaging APIs.
"""

from __future__ import annotations

import sys

#: Distribution name declared in ``pyproject.toml``.
name = "lib_amazon_api"
#: Human-readable summary shown in CLI help output.
title = "Typed Python client for the whole Amazon Selling Partner API (SP-API), generated from Amazon's models"
#: Current release version pulled from ``pyproject.toml`` by automation.
version = "0.1.0"
#: Repository homepage presented to users.
homepage = "https://github.com/bitranox/lib_amazon_api"
#: Author attribution surfaced in CLI output.
author = "bitranox"
#: Contact email surfaced in CLI output.
author_email = "bitranox@gmail.com"
#: Console-script name published by the package.
shell_command = "lib_amazon_api"

#: Vendor identifier for lib_layered_config paths on Windows
LAYEREDCONF_VENDOR: str = "bitranox"
#: Application display name for lib_layered_config paths on Windows
LAYEREDCONF_APP: str = "lib_amazon_api"
#: Configuration slug for lib_layered_config Linux paths and environment variables
LAYEREDCONF_SLUG: str = "lib_amazon_api"


def print_info() -> None:
    """Print the summarised metadata block used by the CLI ``info`` command.

    Why
        Provides a single, auditable rendering function so documentation and
        CLI output always match the system design reference.

    Side Effects
        Writes to ``stdout``.

    Examples
    --------
    >>> print_info()  # doctest: +ELLIPSIS
    Info for lib_amazon_api:
    ...
    """

    fields = [
        ("name", name),
        ("title", title),
        ("version", version),
        ("homepage", homepage),
        ("author", author),
        ("author_email", author_email),
        ("shell_command", shell_command),
    ]
    pad = max(len(label) for label, _ in fields)
    lines = [f"Info for {name}:", ""]
    lines.extend(f"    {label.ljust(pad)} = {value}" for label, value in fields)
    sys.stdout.write("\n".join(lines) + "\n")


__all__ = ["print_info"]
