import os
import sys
from dataclasses import dataclass
from itertools import groupby
from typing import TextIO

import typer


type _Color = str | tuple[int, int, int]

_WIDTH = 64
_PANEL_WIDTH = 56
_LABEL_WIDTH = 15
_ANSI_TERMINALS = frozenset({
    "alacritty", "ansi", "foot", "gnome", "kitty", "konsole", "linux", "rxvt", "screen", "tmux", "vte", "wezterm", "xterm",
})
_WORDMARK = (
    "##   ##  ##    ##  ######    #####   ###### ",
    "##   ##  ###  ###  ##   ##  ##   ##  ##   ##",
    "##   ##  ########  ##   ##  ##   ##  ##   ##",
    "##   ##  ## ## ##  ######   ##   ##  ##   ##",
    "##   ##  ##    ##  ##   ##  ##   ##  ##   ##",
    "##   ##  ##    ##  ##   ##  ##   ##  ##   ##",
    " #####   ##    ##  ######    #####   ###### ",
)


@dataclass(frozen=True)
class _Palette:
    title: tuple[_Color, ...]
    shadow: _Color
    accent: _Color
    link: _Color
    online: _Color


_NEON = _Palette(
    title=((137, 237, 255), (124, 220, 255), (119, 204, 255), (130, 185, 255),
           (148, 166, 255), (169, 151, 255), (191, 142, 255)),
    shadow=(81, 77, 157), accent=(164, 151, 246), link=(131, 224, 255), online=(122, 232, 183),
)
_ANSI = _Palette(
    title=("bright_cyan", "bright_cyan", "cyan", "bright_blue", "bright_blue", "bright_magenta", "bright_magenta"),
    shadow="blue", accent="bright_magenta", link="bright_cyan", online="bright_green",
)


def _paint_letters(face: str, shadow: str, *, ink: _Color, shade: _Color) -> str:
    glyphs = ("█" if front == "#" else "░" if back == "#" else " " for front, back in zip(face, shadow, strict=True))
    return "".join(
        typer.style("".join(run), fg=ink) if glyph == "█" else
        typer.style("".join(run), fg=shade) if glyph == "░" else
        "".join(run)
        for glyph, run in groupby(glyphs)
    ).rstrip()


def _wordmark(palette: _Palette) -> tuple[str, ...]:
    width = max(map(len, _WORDMARK))
    art = tuple(row.ljust(width) for row in _WORDMARK)
    empty = " " * width
    return tuple(
        _paint_letters(face + "  ", "  " + shadow, ink=ink, shade=palette.shadow)
        for face, shadow, ink in zip((*art, empty), (empty, *art), (*palette.title, palette.shadow), strict=True)
    )


@dataclass(frozen=True)
class LocalAddresses:
    workspace: str
    api_origin: str
    mcp_origin: str

    @property
    def mcp(self) -> str:
        return f"{self.mcp_origin}/mcp"

    def routes(self) -> tuple[tuple[str, str], ...]:
        return (
            ("Agent MCP", self.mcp),
            ("REST API docs", f"{self.api_origin}/api/me/docs"),
            ("API health", f"{self.api_origin}/api/system/health"),
            ("MCP health", f"{self.mcp_origin}/system/health"),
        )


class LocalBootScreen:
    def __init__(self, output: TextIO, *, styled: bool, truecolor: bool) -> None:
        self._output = output
        self._styled = styled
        self._palette = _NEON if truecolor else _ANSI

    @property
    def styled(self) -> bool:
        return self._styled

    def starting(self) -> None:
        if not self.styled:
            self._line("Starting Umbod in Local mode...")
            return
        badge = " ✦  Welcome to Umbod   /   LOCAL MODE "
        rail = "─" * len(badge)
        self._line(typer.style(f"  ╭{rail}╮", fg=self._palette.accent))
        self._line(typer.style(f"  │{badge}│", fg=self._palette.accent, bold=True))
        self._line(typer.style(f"  ╰{rail}╯", fg=self._palette.accent))
        self._line("")
        for row in _wordmark(self._palette):
            self._line(f"  {row}")

    def ready(self, addresses: LocalAddresses) -> None:
        if not self.styled:
            self._line(f"Umbod is ready at {addresses.workspace}")
            self._line(f"Local MCP endpoint: {addresses.mcp}")
            for label, url in addresses.routes()[1:]:
                self._line(f"{label}: {url}")
            self._line("  WEB   https://umbod.ai")
            self._line("  CODE  https://github.com/computerlovetech/umbod")
            self._line("        Like Umbod? Leave a star on GitHub.")
            return
        self._line("")
        self._section("● ONLINE", color=self._palette.online)
        workspace_url = typer.style(addresses.workspace, fg=self._palette.link, bold=True, underline=True)
        self._link_row("Workspace", workspace_url)
        for label, url in addresses.routes():
            self._link_row(label, url)
        self._project_links()

    def _section(self, title: str, *, color: _Color) -> None:
        heading = typer.style(title, fg=color, bold=True)
        rail = typer.style("─" * (_PANEL_WIDTH - len(title) - 2), fg=self._palette.shadow)
        self._line(f"  {heading}  {rail}")

    def _link_row(self, label: str, url: str) -> None:
        self._line(f"  {typer.style(f'{label:<{_LABEL_WIDTH}}', bold=True)} {url}")

    def _project_links(self) -> None:
        self._section("PROJECT", color=self._palette.accent)
        self._link_row("Website", "https://umbod.ai")
        self._link_row("GitHub", "https://github.com/computerlovetech/umbod")
        star = "☆  Leave a star on GitHub"
        stop = "Ctrl+C to stop"
        gap = " " * (_PANEL_WIDTH - len(star) - len(stop))
        self._line(f"  {typer.style(star, fg=self._palette.accent, bold=True)}{gap}{stop}")

    def _line(self, text: str) -> None:
        typer.echo(text, file=self._output, color=self.styled)


def _fits_terminal(output: TextIO) -> bool:
    try:
        columns = os.get_terminal_size(output.fileno()).columns
    except OSError:
        return False
    return columns >= _WIDTH


def _supports_wordmark(output: TextIO) -> bool:
    try:
        "╭╮╰╯─│✦█░●☆".encode(output.encoding or "ascii")
    except UnicodeEncodeError:
        return False
    return True


def terminal_boot_screen(*, container: bool) -> LocalBootScreen:
    styled = (
        not container
        and sys.stdout.isatty()
        and sys.stderr.isatty()
        and os.environ.get("TERM", "").partition("-")[0] in _ANSI_TERMINALS
        and "NO_COLOR" not in os.environ
        and _fits_terminal(sys.stdout)
        and _supports_wordmark(sys.stdout)
    )
    truecolor = os.environ.get("COLORTERM", "").lower() in {"truecolor", "24bit"}
    return LocalBootScreen(sys.stdout, styled=styled, truecolor=truecolor)
