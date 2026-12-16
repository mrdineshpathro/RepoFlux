"""Interactive ASCII branding banner for RepoFlux."""

from __future__ import annotations

import os
from typing import TextIO

from rich.console import Console
from rich.text import Text

from repoflux import (
    APP_NAME,
    DEVELOPER,
    EDITION,
    GITHUB_PROFILE,
    INSTAGRAM_URL,
    SUPPORT_URL,
    TAGLINE,
    get_version,
)
from repoflux.utils import is_interactive_tty

ASCII_LOGO = r"""
  ____                  _____ _
 |  _ \ ___ _ __   ___ |  ___| |_   ___  __
 | |_) / _ \ '_ \ / _ \| |_  | | | | \ \/ /
 |  _ <  __/ |_) | (_) |  _| | | |_| |>  <
 |_| \_\___| .__/ \___/|_|   |_|\__,_/_/\_\
           |_|
""".strip("\n")


def render_plain_banner(version: str | None = None) -> str:
    """Return the plain-text RepoFlux banner without ANSI escape sequences."""
    ver = version or get_version()
    return "\n".join(
        [
            ASCII_LOGO,
            "",
            "================================================",
            APP_NAME,
            f"Version {ver}",
            EDITION,
            "",
            TAGLINE,
            "================================================",
            "",
            f"Developer: {DEVELOPER}",
            "",
            "GitHub:",
            GITHUB_PROFILE,
            "",
            "Instagram:",
            INSTAGRAM_URL,
            "",
            "Support:",
            SUPPORT_URL,
            "",
            "================================================",
        ]
    )


def print_banner(
    console: Console | None = None,
    *,
    quiet: bool = False,
    no_color: bool = False,
    force: bool = False,
    stream: TextIO | None = None,
) -> None:
    """Display the branded ASCII banner on interactive terminals."""
    if quiet:
        return
    if not force and not is_interactive_tty():
        return

    ver = get_version()
    disable_color = no_color or bool(os.environ.get("NO_COLOR"))

    if disable_color:
        out = render_plain_banner(ver)
        if console is not None:
            console.print(out, highlight=False, markup=False)
        else:
            print(out, file=stream)
        return

    active_console = console or Console(file=stream, highlight=False)
    logo_lines = ASCII_LOGO.splitlines()
    palette = ["bold cyan", "cyan", "bold magenta", "magenta", "bold green", "green"]
    for idx, line in enumerate(logo_lines):
        active_console.print(Text(line, style=palette[idx % len(palette)]))

    active_console.print()
    active_console.print(
        Text("================================================", style="bold cyan")
    )
    active_console.print(Text(APP_NAME, style="bold white"))
    active_console.print(Text(f"Version {ver}", style="bold green"))
    active_console.print(Text(EDITION, style="cyan"))
    active_console.print()
    active_console.print(Text(TAGLINE, style="bold magenta"))
    active_console.print(
        Text("================================================", style="bold cyan")
    )
    active_console.print()
    active_console.print(Text(f"Developer: {DEVELOPER}", style="bold white"))
    active_console.print()
    active_console.print(Text("GitHub:", style="bold cyan"))
    active_console.print(Text(GITHUB_PROFILE, style="white"))
    active_console.print()
    active_console.print(Text("Instagram:", style="bold magenta"))
    active_console.print(Text(INSTAGRAM_URL, style="white"))
    active_console.print()
    active_console.print(Text("Support:", style="bold green"))
    active_console.print(Text(SUPPORT_URL, style="white"))
    active_console.print()
    active_console.print(
        Text("================================================", style="bold cyan")
    )
    active_console.print()
