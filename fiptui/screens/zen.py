"""Zen-режим: большая обложка, текущий трек и синхронизированный текст."""
from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Label

from .. import lyrics as lyrics_mod
from ..i18n import tr
from ..media import format_time
from ..widgets import CoverArt, SeekBar, theme_color


class ZenScreen(ModalScreen):
    BINDINGS = [
        Binding("escape", "close", "Close", show=False),
        Binding("z", "close", "Close", show=False),
        Binding("space", "toggle", "Play/Pause", show=False),
        Binding("n", "next", "Next", show=False),
        Binding("p", "prev", "Prev", show=False),
        Binding("left", "seek_back", "Seek back", show=False),
        Binding("right", "seek_fwd", "Seek forward", show=False),
        Binding("minus", "volume_down", "Volume down", show=False),
        Binding("plus", "volume_up", "Volume up", show=False),
        Binding("equals_sign", "volume_up", "Volume up", show=False),
        Binding("m", "mute", "Mute", show=False),
        Binding("r", "repeat", "Repeat", show=False),
        Binding("x", "shuffle", "Shuffle", show=False),
    ]

    CSS = """
    ZenScreen { background: $background; }
    #zen_layout { width: 100%; height: 100%; padding: 0 1; }
    #zen_cover { width: 1fr; height: 1fr; min-height: 5; }
    #zen_title { width: 100%; text-align: center; text-style: bold; }
    #zen_artist { width: 100%; text-align: center; color: $text-muted; }
    #zen_meta { width: 100%; text-align: center; color: $text-muted; }
    #zen_lyrics { width: 100%; height: auto; max-height: 7; text-align: center;
                  content-align: center middle; color: $text; }
    #zen_seek { width: 100%; }
    #zen_times { height: 1; }
    #zen_pos { width: 1fr; }
    #zen_rem { width: 1fr; text-align: right; }
    #zen_hint { width: 100%; text-align: center; color: $text-muted; }
    """

    def __init__(self, lang: str) -> None:
        super().__init__()
        self._lang = lang

    def _t(self, key: str, **kw) -> str:
        return tr(self._lang, key, **kw)

    def compose(self) -> ComposeResult:
        with Vertical(id="zen_layout"):
            yield CoverArt(id="zen_cover")
            yield Label("", id="zen_title", markup=False)
            yield Label("", id="zen_artist", markup=False)
            yield Label("", id="zen_meta", markup=False)
            yield Label("", id="zen_lyrics", markup=False)
            yield SeekBar(id="zen_seek")
            with Horizontal(id="zen_times"):
                yield Label("", id="zen_pos", markup=False)
                yield Label("", id="zen_rem", markup=False)
            yield Label(self._t("zen_hint"), id="zen_hint", markup=False)

    def on_mount(self) -> None:
        self._refresh()
        self.set_interval(0.2, self._refresh)

    def _refresh(self) -> None:
        try:
            state = self.app.zen_state()  # type: ignore[attr-defined]
            art = self.query_one("#zen_cover", CoverArt)
            art.set_cover(state["cover"], state["cover_style"], state.get("cover_align", "center"))
            art.set_rotation(state.get("disc_angle", 0.0))
            self.query_one("#zen_title", Label).update(Text(state["title"]))
            self.query_one("#zen_artist", Label).update(Text(state["artist"]))
            self.query_one("#zen_meta", Label).update(Text(state["meta"]))
            self.query_one("#zen_lyrics", Label).update(self._lyrics_text(state))
            self.query_one("#zen_seek", SeekBar).set_progress(state["pos"], state["dur"])
            have_time = isinstance(state["pos"], (int, float)) and isinstance(state["dur"], (int, float))
            self.query_one("#zen_pos", Label).update(Text(format_time(state["pos"]) if have_time else "0:00"))
            self.query_one("#zen_rem", Label).update(
                Text("-" + format_time(max(state["dur"] - state["pos"], 0)) if have_time else "--:--"))
        except Exception:  # noqa: BLE001 — экран мог закрываться между тиками
            pass

    def _lyrics_text(self, state: dict) -> Text:
        found = state.get("lyrics")
        if not isinstance(found, lyrics_mod.Lyrics) or found.kind == "none":
            return Text(self._t("zen_no_lyrics"), style="dim")
        if found.kind == "instrumental":
            return Text(self._t("zen_instrumental"), style="dim")

        accent = theme_color(self, "fipt-active", theme_color(self, "primary", "#5ea1ff"))
        if found.kind == "plain":
            lines = list(found.lines[:7])
            return Text("\n".join(lines), justify="center", style="dim")

        index = found.active_index(state.get("lyric_pos", state.get("pos")))
        if index < 0:
            index = 0
        start = max(0, index - 2)
        end = min(len(found.lines), start + 5)
        start = max(0, end - 5)
        text = Text(justify="center")
        for i in range(start, end):
            _, line = found.lines[i]
            style = f"bold {accent}" if i == index else "dim"
            text.append(line + ("\n" if i < end - 1 else ""), style=style)
        return text

    # ---- действия ----
    def action_close(self) -> None:
        self.dismiss(None)

    async def action_toggle(self) -> None:
        await self.app.action_toggle_pause()  # type: ignore[attr-defined]

    async def action_next(self) -> None:
        await self.app.action_next()  # type: ignore[attr-defined]

    async def action_prev(self) -> None:
        await self.app.action_prev()  # type: ignore[attr-defined]

    async def action_seek_back(self) -> None:
        await self.app.action_seek(-1)  # type: ignore[attr-defined]

    async def action_seek_fwd(self) -> None:
        await self.app.action_seek(1)  # type: ignore[attr-defined]

    async def action_volume_down(self) -> None:
        await self.app.action_volume(-1)  # type: ignore[attr-defined]

    async def action_volume_up(self) -> None:
        await self.app.action_volume(1)  # type: ignore[attr-defined]

    async def action_mute(self) -> None:
        await self.app.action_mute()  # type: ignore[attr-defined]

    async def action_repeat(self) -> None:
        await self.app.action_cycle_repeat()  # type: ignore[attr-defined]

    async def action_shuffle(self) -> None:
        await self.app.action_shuffle()  # type: ignore[attr-defined]

    def on_seek_bar_seek(self, event: SeekBar.Seek) -> None:
        event.stop()
        self.app.run_worker(self.app.seek_fraction(event.fraction), exclusive=False)  # type: ignore[attr-defined]
