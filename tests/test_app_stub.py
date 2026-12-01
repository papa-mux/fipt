"""Тест логики app.py без настоящего Textual (заглушка) — но с реальным MpvClient и фейковым mpv.

Проверяется «клей»: очередь, диспетчеризация команд, перезапуск, сохранение состояния.
Отрисовка и клавиши Textual этим НЕ проверяются. Запуск: python3 tests/test_app_stub.py
"""
import asyncio
import importlib.util
import json
import os
import re
import stat
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
HOME = tempfile.mkdtemp()
os.environ["HOME"] = HOME           # настройки и очередь теста не должны трогать реальный ~/.config


def _install_stub() -> None:
    class _Meta(type):
        def __getattr__(cls, attr):                      # Input.Changed, OptionList.OptionSelected, ...
            if attr.startswith("__"):
                raise AttributeError(attr)
            return type(attr, (Stub,), {})

    class Stub(metaclass=_Meta):
        def __init_subclass__(cls, **kw):
            super().__init_subclass__()

        def __init__(self, *a, **k):
            pass

        def __class_getitem__(cls, item):
            return cls

    def make_module(name):
        mod = types.ModuleType(name)
        mod.__path__ = []
        mod.__getattr__ = lambda attr: (_ for _ in ()).throw(AttributeError(attr)) if attr.startswith("__") \
            else type(attr, (Stub,), {})
        return mod

    for n in ("textual", "textual.app", "textual.binding", "textual.containers", "textual.events",
              "textual.screen", "textual.widgets", "textual.widgets.option_list", "textual.theme",
              "textual.command", "textual.message", "textual.widget"):
        sys.modules[n] = make_module(n)

    class Binding(Stub):
        def __init__(self, key, action, description="", show=True, key_display=None, **k):
            self.key, self.action, self.description, self.show = key, action, description, show
            self.key_display = key_display

    class Option(Stub):
        def __init__(self, prompt, id=None):
            self.prompt = prompt

    sys.modules["textual"].on = lambda *a, **k: (lambda f: f)
    sys.modules["textual"].work = lambda *a, **k: (a[0] if a and callable(a[0]) else (lambda f: f))
    sys.modules["textual.binding"].Binding = Binding
    sys.modules["textual.widgets.option_list"].Option = Option
    if importlib.util.find_spec("rich") is None:
        class Text:
            def __init__(self, text="", **k):
                self.plain = text

            def append(self, s, style=None):
                self.plain += s
        rich, rich_text = make_module("rich"), types.ModuleType("rich.text")
        rich_text.Text = Text
        sys.modules["rich"], sys.modules["rich.text"] = rich, rich_text


_install_stub()
from fiptui import app as app_mod  # noqa: E402
from fiptui import mpv as M  # noqa: E402
from fiptui import iconset, queue_store, tags  # noqa: E402
from fiptui.settings import KEYBINDING_DEFAULTS  # noqa: E402
from fiptui.app import (  # noqa: E402
    CONTROLS, CONTROL_ACTIONS, DISC_ROTATION_SECONDS, MOBILE_BUTTON_ACTIONS, MOBILE_BUTTONS,
    MOBILE_ICONS, FiptApp, make_bindings)


class FakeMutagen:
    """Подставной mutagen: теги по имени файла. t3 — без тегов, t4 — «битый» файл."""
    calls = 0

    @classmethod
    def File(cls, path, easy=False):
        cls.calls += 1
        name = os.path.basename(path)
        if name == "t4.mp3":
            raise RuntimeError("corrupt")
        if name == "t3.mp3":
            return types.SimpleNamespace(tags=None)
        if name == "t2.mp3":
            return types.SimpleNamespace(tags={"title": ["Only Title"]})
        return types.SimpleNamespace(tags={"artist": [f"Artist {name[1]}"], "title": [f"Song {name[1]}"]})


def plain(x):
    return getattr(x, "plain", x)


class FakeLabel:
    def __init__(self):
        self.text = ""
        self.label = ""
        self.tooltip = ""

    def update(self, x):
        self.text = plain(x)


class FakeIcon:
    def __init__(self):
        self.lines, self.state, self.sets = (), "normal", 0

    def set_icon(self, lines, state="normal"):
        self.lines, self.state = tuple(lines), state
        self.sets += 1


class FakeLayout:
    def __init__(self):
        self.classes = set()

    def set_class(self, on, name):
        (self.classes.add if on else self.classes.discard)(name)

    def has_class(self, name):
        return name in self.classes


class FakeSeek:
    def __init__(self):
        self.progress = (None, None)

    def set_progress(self, pos, dur):
        self.progress = (pos, dur)


class FakeOptions:
    def __init__(self):
        self.options, self.highlighted, self.clears = [], None, 0

    def clear_options(self):
        self.options, self.highlighted = [], None
        self.clears += 1

    def add_options(self, opts):
        self.options += [plain(o.prompt) if hasattr(o, "prompt") else plain(o) for o in opts]

    def replace_option_prompt_at_index(self, i, prompt):
        self.options[i] = plain(prompt)

    def focus(self):
        pass


class FakeLog:
    def __init__(self):
        self.lines = []
        self.display = True

    def write(self, text):
        self.lines.append(text)

    def joined(self):
        return "".join(self.lines)


class AppUnderTest(FiptApp):
    """FiptApp без Textual: виджеты подменены, экраны записываются вместо показа."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.log_box = FakeLog()
        self.widgets = {"#now_title": FakeLabel(), "#now_sub": FakeLabel(), "#now_status": FakeLabel(),
                        "#seek": FakeSeek(), "#m_seek": FakeSeek(), "#queue": FakeOptions(),
                        "#main_layout": FakeLayout()}
        for wid in ("#m_shuffle", "#m_prev", "#m_toggle", "#m_next", "#m_repeat",
                    *(f"#{c[0]}" for c in CONTROLS)):
            self.widgets[wid] = FakeIcon()
        self.pushed, self.exited, self.workers = [], False, []
        self.screen_stack = [object()]
        self.title = self.sub_title = ""

    def query_one(self, selector, cls=None):
        return self.widgets.setdefault(selector, FakeLabel())

    def push_screen(self, screen, callback=None):
        self.pushed.append((screen, callback))

    def run_worker(self, coro, exclusive=False):
        task = asyncio.ensure_future(coro)
        self.workers.append(task)
        return task

    def exit(self):
        self.exited = True

    def apply_theme(self, name):
        pass

    async def run_action(self, action):
        m = re.fullmatch(r"(\w+)(?:\((-?\d+)\))?", action)
        fn = getattr(self, "action_" + m.group(1))
        res = fn(int(m.group(2))) if m.group(2) is not None else fn()
        if asyncio.iscoroutine(res):
            await res

    async def settle(self, cond=lambda: True, timeout=3.0):
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while loop.time() < end:
            await self._tick()
            if cond():
                return True
            await asyncio.sleep(0.02)
        return False


class AppTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp()
        self.binary = os.path.join(self.tmp, "mpv")
        with open(self.binary, "w") as f:
            f.write(f"#!/bin/sh\nexec {sys.executable} {os.path.join(HERE, 'fake_mpv.py')} \"$@\"\n")
        os.chmod(self.binary, os.stat(self.binary).st_mode | stat.S_IEXEC)
        self.music = os.path.join(self.tmp, "music")
        os.makedirs(self.music)
        self.files = [os.path.join(self.music, f"t{i}.mp3") for i in range(5)]
        for f in self.files:
            open(f, "w").close()
        for leftover in (queue_store.paths.QUEUE_PATH, queue_store.paths.SETTINGS_PATH):
            if os.path.exists(leftover):          # каждый тест стартует с чистыми настройками
                os.remove(leftover)
        self.app = AppUnderTest()
        self.app.settings["mpv_path"] = self.binary
        self.app.settings["music_dir"] = self.music
        self.q = self.app.widgets["#queue"]
        self.assertTrue(await self.app._start_player())

    async def asyncTearDown(self):
        await self.app.player.stop()

    def log(self):
        return self.app.log_box.joined()

    async def play_from(self, i):
        await self.app._handle_library(("play", self.files[i], self.music))
        self.assertTrue(await self.app.settle(lambda: self.app.player.props.get("playlist-pos") == i
                                              and len(self.q.options) == 5))

    # ---- старт ----
    async def test_idle_view(self):
        await self.app.settle()
        self.assertIn("O", self.app.widgets["#now_title"].text)       # подсказка «нажмите O»
        self.assertEqual(self.q.options, [])

    async def test_no_mpv_is_reported(self):
        app = AppUnderTest()
        app.settings["mpv_path"] = "no-such-mpv-xyz"
        self.assertFalse(await app._start_player())
        self.assertIn("no-such-mpv-xyz", app.log_box.joined())
        await app.settle()
        self.assertIn("mpv", app.widgets["#now_title"].text)           # «mpv не запущен»
        await app._cmd("stop")                                         # команда без плеера не роняет приложение
        self.assertIn("mpv", app.log_box.joined())

    # ---- библиотека ----
    async def test_play_file_queues_folder(self):
        await self.play_from(2)
        self.assertEqual([e["filename"] for e in self.app.player.props["playlist"]], self.files)
        self.assertTrue(self.q.options[2].startswith("▶"))
        self.assertFalse(self.q.options[1].startswith("▶"))
        self.assertEqual(self.q.highlighted, 2)                        # подсветка встала на играющий
        self.assertTrue(self.app.widgets["#now_title"].text.startswith("▶"))
        self.assertIn("3/5", self.app.widgets["#now_status"].text)
        self.assertEqual(self.app.settings["last_dir"], self.music)

    async def test_play_folder_off_plays_single(self):
        self.app.settings["play_folder"] = False
        await self.app._handle_library(("play", self.files[3], self.music))
        self.assertTrue(await self.app.settle(lambda: len(self.app.player.props.get("playlist", [])) == 1))

    async def test_add_appends_and_reopens_library(self):
        await self.play_from(0)
        before = len(self.app.pushed)
        extra = os.path.join(self.music, "sub")
        os.makedirs(extra)
        for n in ("b.mp3", "a.mp3"):
            open(os.path.join(extra, n), "w").close()
        await self.app._handle_library(("add", extra, self.music))
        self.assertTrue(await self.app.settle(lambda: len(self.q.options) == 7))
        self.assertTrue(self.q.options[5].endswith("a.mp3"))          # папка добавлена по порядку
        self.assertEqual(self.app.player.props["playlist-pos"], 0)     # текущий трек не перебит
        self.assertEqual(len(self.app.pushed), before + 1)             # библиотека открыта снова

    async def test_empty_folder_reports(self):
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty)
        await self.app._handle_library(("add", empty, self.tmp))
        self.assertIn(empty, self.log())

    async def test_url_prompt_and_apply(self):
        await self.app._handle_library(("url", "", self.music))
        self.assertTrue(self.app.pushed)                               # диалог ввода показан
        await self.app._apply_url("https://example.com/a.mp3")
        self.assertTrue(await self.app.settle(lambda: len(self.q.options) == 1))
        self.assertTrue(self.q.options[0].endswith("a.mp3"))
        await self.app._apply_url("definitely not a path")
        self.assertIn("definitely not a path", self.log())

    # ---- названия из тегов ----
    def use_mutagen(self):
        FakeMutagen.calls = 0
        sys.modules["mutagen"] = FakeMutagen
        self.addCleanup(sys.modules.pop, "mutagen", None)

    async def test_names_from_tags_update_in_place(self):
        self.use_mutagen()
        await self.play_from(0)
        self.assertTrue(await self.app.settle(lambda: self.q.options[1].endswith("Artist 1 — Song 1")))
        self.assertTrue(self.q.options[2].endswith("Only Title"))        # только название — без исполнителя
        self.assertTrue(self.q.options[3].endswith("t3.mp3"))            # тегов нет — имя файла
        self.assertTrue(self.q.options[4].endswith("t4.mp3"))            # битый файл не ломает очередь
        self.assertTrue(self.q.options[0].startswith("▶"))               # маркер играющего сохранился
        self.assertEqual(self.q.clears, 1)                               # обновление построчное, без пересборки
        self.assertEqual(FakeMutagen.calls, 5)
        await self.app.settle(lambda: False, timeout=0.2)
        self.assertEqual(FakeMutagen.calls, 5)                           # повторно не читаем

    async def test_tags_disabled_setting(self):
        self.use_mutagen()
        self.app.settings["titles_from_tags"] = False
        await self.play_from(0)
        await self.app.settle(lambda: False, timeout=0.3)
        self.assertTrue(self.q.options[1].endswith("t1.mp3"))
        self.assertEqual(FakeMutagen.calls, 0)
        self.app.apply_changes({"titles_from_tags": True})               # включили — имена подтянулись
        self.assertTrue(await self.app.settle(lambda: self.q.options[1].endswith("Artist 1 — Song 1")))

    async def test_without_mutagen_filenames_then_learn_from_playing(self):
        self.assertFalse(tags.available())
        await self.play_from(1)
        self.assertEqual(self.app.workers, [])                           # читать нечем — фонового чтения нет
        self.assertTrue(self.q.options[3].endswith("t3.mp3"))
        self.app._on_property("metadata", {"ARTIST": "Z", "title": "Learned"})   # mpv отдал теги играющего
        self.assertTrue(await self.app.settle(lambda: self.q.options[1].endswith("Z — Learned")))
        self.assertTrue(self.q.options[0].endswith("t0.mp3"))
        self.app._on_property("metadata", None)                          # теги пропали — имя не затираем
        await self.app.settle(lambda: False, timeout=0.1)
        self.assertTrue(self.q.options[1].endswith("Z — Learned"))

    async def test_mojibake_title_repaired_everywhere(self):
        await self.play_from(1)
        bad = "Чужой — Концерт".encode("utf-8").decode("latin-1")       # как на скриншоте пользователя
        self.app.player.props["media-title"] = bad
        self.app.player.props["metadata"] = {"title": bad, "album": bad}
        self.app._on_property("metadata", self.app.player.props["metadata"])
        self.assertTrue(await self.app.settle(lambda: self.q.options[1].endswith("Чужой — Концерт")))
        self.assertIn("Чужой — Концерт", self.app.widgets["#now_title"].text)
        self.assertEqual(self.app.widgets["#now_sub"].text, "Чужой — Концерт")
        self.assertIn("Чужой — Концерт", self.app.sub_title)
        self.assertNotIn("Ð", self.app.widgets["#now_title"].text + self.q.options[1])

    async def test_learn_url_title(self):
        await self.app._apply_url("https://example.com/watch?v=1")
        self.assertTrue(await self.app.settle(lambda: self.app.player.props.get("playlist-pos") == 0))
        self.app._on_property("metadata", {"title": "Video Title"})
        self.assertTrue(await self.app.settle(lambda: self.q.options[0].endswith("Video Title")))

    # ---- перемешивание ----
    async def test_shuffle_toggle_restores_order(self):
        await self.play_from(0)
        names = lambda: [e["filename"] for e in self.app.player.props["playlist"]]
        await self.app.action_shuffle()
        self.assertTrue(await self.app.settle(lambda: names() == self.files[::-1]))
        self.assertTrue(self.app._shuffled)
        self.assertTrue(await self.app.settle(lambda: "⇄" in self.app.widgets["#now_status"].text))
        self.assertIn(self.app._t("log_shuffled").strip(), self.log())
        await self.app.action_shuffle()                                  # второй раз — вернуть порядок
        self.assertTrue(await self.app.settle(lambda: names() == self.files))
        self.assertFalse(self.app._shuffled)
        self.assertTrue(await self.app.settle(lambda: "⇄" not in self.app.widgets["#now_status"].text))
        self.assertIn(self.app._t("log_unshuffled").strip(), self.log())

    async def test_unshuffle_failure_is_reported(self):
        await self.play_from(0)
        self.app._shuffled = True                                        # как будто перемешали давно / mpv не умеет
        await self.app.action_shuffle()
        self.assertFalse(self.app._shuffled)
        self.assertIn(self.app._t("log_unshuffle_failed").strip(), self.log())

    async def test_new_queue_resets_shuffle_flag(self):
        await self.play_from(0)
        await self.app.action_shuffle()
        self.assertTrue(self.app._shuffled)
        await self.app._handle_library(("play", self.files[1], self.music))
        self.assertFalse(self.app._shuffled)

    # ---- мобильная раскладка и иконки ----
    def mobile(self, name):
        return self.app.widgets[name]

    async def test_mobile_is_default_and_applies_class(self):
        self.assertEqual(self.app.settings["layout"], "mobile")
        self.app._apply_layout()
        self.assertIn("-mobile", self.mobile("#main_layout").classes)
        self.app.apply_changes({"layout": "classic"})
        self.assertNotIn("-mobile", self.mobile("#main_layout").classes)

    async def test_mobile_texts_and_time(self):
        await self.play_from(0)
        self.app.player.props["metadata"] = {"title": "Song", "artist": "Band"}
        self.app._view_dirty = True
        self.assertTrue(await self.app.settle(lambda: self.mobile("#m_title").text == "Song"))
        self.assertEqual(self.mobile("#m_artist").text, "Band")             # исполнитель отдельной строкой
        self.assertEqual(self.mobile("#m_pos").text, "0:00")
        self.assertEqual(self.mobile("#m_rem").text, "-2:00")               # оставшееся время со знаком минус
        self.assertIn("80%", self.mobile("#m_status").text)
        self.assertIn("1/5", self.mobile("#m_status").text)
        self.assertEqual(self.mobile("#m_seek").progress, (0.0, 120.0))

    async def test_mobile_idle_state(self):
        await self.app.settle()
        self.assertIn("O", self.mobile("#m_title").text)
        self.assertEqual(self.mobile("#m_rem").text, "--:--")
        self.assertEqual(self.mobile("#m_toggle").lines, iconset.get_icon("play", "braille", "l"))
        self.assertEqual(self.mobile("#m_seek").progress, (None, None))

    async def test_icons_follow_state(self):
        await self.play_from(0)
        toggle = lambda name: iconset.get_icon(name, "braille", "l")
        self.assertTrue(await self.app.settle(lambda: self.mobile("#m_toggle").lines == toggle("pause")))
        self.assertEqual(self.mobile("#m_prev").lines, iconset.get_icon("prev", "braille", "s"))
        self.assertEqual(self.mobile("#m_shuffle").state, "dim")
        self.assertEqual(self.mobile("#m_repeat").state, "dim")
        await self.app.action_toggle_pause()                                 # пауза -> иконка «play»
        self.assertTrue(await self.app.settle(lambda: self.mobile("#m_toggle").lines == toggle("play")))
        await self.app.action_shuffle()
        self.assertTrue(await self.app.settle(lambda: self.mobile("#m_shuffle").state == "active"))
        await self.app.action_cycle_repeat()
        self.assertTrue(await self.app.settle(lambda: self.mobile("#m_repeat").state == "active"))

    async def test_icons_not_reset_every_frame(self):
        await self.play_from(0)
        await self.app.settle(lambda: False, timeout=0.2)
        before = self.mobile("#m_next").sets
        for _ in range(5):
            self.app._view_dirty = True
            await self.app._tick()
        self.assertEqual(self.mobile("#m_next").sets, before)                # без изменений — не перерисовываем

    async def test_text_icons_fallback(self):
        await self.play_from(0)
        self.app.apply_changes({"icons": "text"})
        self.assertTrue(await self.app.settle(lambda: self.mobile("#m_prev").lines == ("|◀",)))
        self.assertEqual(self.mobile("#m_toggle").lines, ("❚❚",))

    async def test_toggle_queue(self):
        layout = self.mobile("#main_layout")
        self.app.action_toggle_queue()
        self.assertIn("-queue", layout.classes)
        self.app.action_toggle_queue()
        self.assertNotIn("-queue", layout.classes)
        self.app.apply_changes({"layout": "classic"})
        self.app.action_toggle_queue()                                      # в классической очередь и так видна
        self.assertNotIn("-queue", layout.classes)

    async def test_cycle_layout_persists(self):
        self.app.action_cycle_layout()
        self.assertEqual(self.app.settings["layout"], "classic")
        self.app.action_cycle_layout()
        self.assertEqual(self.app.settings["layout"], "mobile")
        with open(queue_store.paths.SETTINGS_PATH, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["layout"], "mobile")

    async def test_icon_buttons_and_small_buttons_dispatch(self):
        await self.play_from(0)
        ev = types.SimpleNamespace(action="next", stop=lambda: None)
        await self.app.on_icon_button_pressed(ev)
        self.assertTrue(await self.app.settle(lambda: self.app.player.props["playlist-pos"] == 1))
        press = lambda bid: types.SimpleNamespace(button=types.SimpleNamespace(id=bid))
        await self.app.on_button_pressed(press("m_volup"))
        self.assertTrue(await self.app.settle(lambda: self.app.player.props["volume"] == 85))
        await self.app.on_button_pressed(press("m_queue"))
        self.assertIn("-queue", self.mobile("#main_layout").classes)
        for _bid, _label, action, _tip in MOBILE_BUTTONS:                   # у каждой кнопки есть обработчик
            self.assertTrue(hasattr(self.app, "action_" + action.split("(")[0]), action)
        for _cid, action, name, size in MOBILE_ICONS:
            self.assertTrue(hasattr(self.app, "action_" + action), action)
            self.assertTrue(iconset.get_icon(name, "braille", size))

    async def test_mobile_log_line(self):
        self.app._log("log_queue_empty")
        self.assertEqual(self.mobile("#m_log").text, self.app._t("log_queue_empty").strip()[1:-1])
        self.app._log("log_paths", mpv="/x/mpv", music="/m", config="/c", sock="/s")
        self.assertNotIn("\n", self.mobile("#m_log").text)                   # многострочное — в одну строку

    # ---- управление ----
    async def test_next_prev_stop_at_edges_quietly(self):
        await self.play_from(0)
        await self.app.action_prev()                                   # на первом треке — «weak», без ошибки
        await self.app.action_next()
        self.assertTrue(await self.app.settle(lambda: self.app.player.props["playlist-pos"] == 1))
        self.assertNotIn("mpv error", self.log())

    async def test_seek_volume_speed_mute_pause(self):
        await self.play_from(0)
        p = self.app.player.props
        await self.app.run_action("seek(-1)")
        self.assertEqual(await self.app.player.get_property("last-seek"), [-5, "relative"])
        await self.app.on_seek_bar_seek(types.SimpleNamespace(fraction=0.25, stop=lambda: None))
        self.assertEqual(await self.app.player.get_property("last-seek"), [25.0, "absolute-percent"])
        await self.app.run_action("volume(1)")
        self.assertTrue(await self.app.settle(lambda: p["volume"] == 85))
        await self.app.run_action("speed(1)")
        self.assertTrue(await self.app.settle(lambda: p["speed"] == 1.1))
        await self.app.run_action("speed(0)")
        self.assertTrue(await self.app.settle(lambda: p["speed"] == 1.0))
        await self.app.action_mute()
        self.assertTrue(await self.app.settle(lambda: p["mute"] is True))
        self.assertTrue(await self.app.settle(lambda: "🔇" in self.app.widgets["#now_status"].text))
        await self.app.action_toggle_pause()
        self.assertTrue(await self.app.settle(lambda: p["pause"] is True))
        self.assertTrue(await self.app.settle(lambda: self.app.widgets["#now_title"].text.startswith("❚❚")))

    async def test_repeat_cycle_and_status(self):
        await self.play_from(0)
        p = self.app.player.props
        seen = []
        for _ in range(3):
            await self.app.action_cycle_repeat()
            await self.app.settle(lambda: False, timeout=0.15)
            from fiptui.mpv import repeat_mode
            seen.append(repeat_mode(p.get("loop-file"), p.get("loop-playlist")))
        self.assertEqual(seen, ["track", "playlist", "off"])

    async def test_selecting_option_plays_it(self):
        await self.play_from(0)
        ev = types.SimpleNamespace(option_list=types.SimpleNamespace(id="queue"), option_index=3, stop=lambda: None)
        await self.app.on_option_list_option_selected(ev)
        self.assertTrue(await self.app.settle(lambda: self.app.player.props["playlist-pos"] == 3))
        other = types.SimpleNamespace(option_list=types.SimpleNamespace(id="x"), option_index=1, stop=lambda: None)
        await self.app.on_option_list_option_selected(other)           # чужой список игнорируется
        await self.app.settle(lambda: False, timeout=0.15)
        self.assertEqual(self.app.player.props["playlist-pos"], 3)

    async def test_space_on_idle_queue_starts_from_resume_index(self):
        await self.app.player.enqueue(self.files)
        self.app._resume_index = 2
        self.assertTrue(await self.app.settle(lambda: len(self.q.options) == 5))
        self.assertIn("Space", make_bindings("en")[2].key_display)
        await self.app.action_toggle_pause()
        self.assertTrue(await self.app.settle(lambda: self.app.player.props["playlist-pos"] == 2))

    # ---- очередь ----
    async def test_remove_move_shuffle(self):
        await self.play_from(0)
        names = lambda: [e["filename"] for e in self.app.player.props["playlist"]]
        self.q.highlighted = 3
        await self.app.action_remove()
        self.assertTrue(await self.app.settle(lambda: len(self.q.options) == 4))
        self.assertNotIn(self.files[3], names())

        self.q.highlighted = 1
        await self.app.action_move(1)                                  # вниз
        self.assertTrue(await self.app.settle(lambda: names()[2] == self.files[1]))
        self.assertTrue(await self.app.settle(lambda: self.q.highlighted == 2))   # подсветка поехала за треком
        await self.app.action_move(-1)                                 # вверх
        self.assertTrue(await self.app.settle(lambda: names()[1] == self.files[1]))
        self.q.highlighted = 0
        await self.app.action_move(-1)                                 # за границей — ничего
        self.assertEqual(names()[0], self.files[0])

        await self.app.action_shuffle()
        self.assertTrue(await self.app.settle(lambda: names()[0] == self.files[4]))
        self.assertIn(self.app._t("log_shuffled").strip(), self.log())

    async def test_remove_keeps_highlight_position(self):
        await self.play_from(0)
        self.q.highlighted = 3
        await self.app.action_remove()
        self.assertTrue(await self.app.settle(lambda: len(self.q.options) == 4))
        self.assertEqual(self.q.highlighted, 3)                        # не прыгаем к текущему треку

    async def test_clear(self):
        await self.play_from(0)
        await self.app._do_clear(False)
        self.assertEqual(len(self.app.player.props["playlist"]), 5)
        await self.app._do_clear(True)
        self.assertTrue(await self.app.settle(lambda: self.q.options == []))
        self.assertTrue(await self.app.settle(lambda: "O" in self.app.widgets["#now_title"].text))

    async def test_tracks_applied(self):
        await self.play_from(0)
        await self.app._apply_tracks({"aid": 2, "sid": "no"})
        self.assertEqual(await self.app.player.get_property("aid"), 2)
        self.assertEqual(await self.app.player.get_property("sid"), "no")
        await self.app._apply_tracks(None)

    # ---- настройки, перезапуск, выход ----
    async def test_restart_keeps_queue_and_position(self):
        await self.play_from(3)
        old_sock = self.app.player.socket_path
        self.app.apply_changes({"mpv_args": "--some-flag"})
        self.assertTrue(self.app.workers)
        await asyncio.wait_for(self.app.workers[-1], 10)
        self.assertNotEqual(self.app.player.socket_path, old_sock)
        self.assertTrue(await self.app.settle(lambda: self.app.player.props.get("playlist-pos") == 3
                                              and len(self.q.options) == 5))
        self.assertEqual([e["filename"] for e in self.app.player.props["playlist"]], self.files)
        self.assertIn(self.app._t("log_restarting").strip(), self.log())
        self.assertIn(self.app._t("log_restarted").strip(), self.log())
        self.assertEqual(self.app.settings["mpv_args"], "--some-flag")

    async def test_non_restart_change_does_not_restart(self):
        await self.play_from(0)
        sock = self.app.player.socket_path
        self.app.apply_changes({"replaygain": "track", "seek_step": 10})
        await asyncio.wait_for(self.app.workers[-1], 5)
        self.assertEqual(self.app.player.socket_path, sock)
        self.assertEqual(await self.app.player.get_property("replaygain"), "track")
        await self.app.run_action("seek(1)")
        self.assertEqual(await self.app.player.get_property("last-seek"), [10, "relative"])

    async def test_unchanged_setting_schedules_nothing(self):
        n = len(self.app.workers)
        self.app.apply_changes({"mpv_args": self.app.settings["mpv_args"]})
        self.assertEqual(len(self.app.workers), n)

    async def test_language_switch_translates(self):
        self.app.apply_changes({"language": "en"})
        self.assertEqual(self.app.lang, "en")
        self.assertEqual(self.app.widgets["#open_library_btn"].label, "📁 Library")
        self.assertEqual(self.app.widgets["#ctl_toggle"].tooltip, "Play / pause (Space)")

    # ---- горячие клавиши ----
    def test_make_bindings_applies_overrides(self):
        from fiptui.app import make_bindings
        by_action = lambda bs: {(b.action, b.key) for b in bs}
        default = by_action(make_bindings("en"))
        self.assertIn(("quit", "q"), default)                          # алиас работает, пока клавишу не меняли
        self.assertIn(("volume(1)", "equals_sign"), default)
        custom = by_action(make_bindings("en", {"quit": "ctrl+x", "volume(1)": "plus,f9"}))
        self.assertIn(("quit", "ctrl+x"), custom)
        self.assertNotIn(("quit", "ctrl+q"), custom)
        self.assertNotIn(("quit", "q"), custom)                        # после переназначения алиасов нет
        self.assertTrue({("volume(1)", "plus"), ("volume(1)", "f9")} <= custom)
        self.assertEqual(make_bindings("en", {"quit": "ctrl+q"})[0].key_display, "^Q")

    async def test_rebuild_bindings_keeps_foreign_bindings(self):
        from textual.binding import Binding
        keep = Binding("ctrl+p", "command_palette", "", show=False)

        class Table:
            key_to_bindings = {"ctrl+p": [keep], "ctrl+q": [Binding("ctrl+q", "quit", "", show=False)],
                               "plus,equals_sign": [Binding("plus,equals_sign", "volume(1)", "", show=False)]}
        self.app._bindings = Table
        self.app.refresh_bindings = lambda: None
        self.app.settings["keybindings"] = dict(KEYBINDING_DEFAULTS, quit="ctrl+x")
        self.app._rebuild_bindings()
        table = Table.key_to_bindings
        self.assertEqual(table["ctrl+p"], [keep])                      # чужое не тронуто
        self.assertNotIn("ctrl+q", table)
        self.assertNotIn("plus,equals_sign", table)                    # составных ключей не остаётся
        self.assertEqual(table["ctrl+x"][0].action, "quit")
        self.assertEqual(table["plus"][0].action, "volume(1)")
        self.assertEqual(table["equals_sign"][0].action, "volume(1)")

    def test_keybindings_screen_validation(self):
        from fiptui.screens.keybindings import ACTIONS, build_keybindings
        labels = dict(ACTIONS)
        values = {a: "" for a in labels}
        result, err = build_keybindings(values, lambda a: labels[a], "en")
        self.assertEqual((err, result), ("", KEYBINDING_DEFAULTS))     # пусто = по умолчанию, алиасы сохраняются
        for bad, text in (("next", "ctrl+"), ("next", "foo+x")):
            r, err = build_keybindings({**values, bad: text}, lambda a: labels[a], "en")
            self.assertIsNone(r)
            self.assertIn(text, err)
        r, err = build_keybindings({**values, "next": "ctrl+p"}, lambda a: labels[a], "en")
        self.assertIsNone(r)
        r, err = build_keybindings({**values, "next": "q"}, lambda a: labels[a], "en")      # q занята алиасом выхода
        self.assertIsNone(r)
        self.assertIn("Conflict", err)
        r, err = build_keybindings({**values, "next": "F5, ы "}, lambda a: labels[a], "en")
        self.assertEqual(r["next"], "f5,ы")

    def test_keybindings_screen_has_no_shadowed_methods(self):
        # `_id` у виджета — атрибут Textual; метод с таким именем затирается в __init__ и роняет «Сохранить»
        import inspect
        from fiptui.screens.keybindings import KeybindingsScreen
        for name, member in inspect.getmembers(KeybindingsScreen, inspect.isfunction):
            self.assertNotIn(name, ("_id", "_classes", "_name", "_parent", "_nodes"), name)
        self.assertTrue(hasattr(KeybindingsScreen, "action_cancel"))

    def test_every_seekbar_style_is_defined(self):
        from fiptui.settings import CHOICES
        from fiptui.widgets import SEEK_STYLES
        self.assertEqual(set(SEEK_STYLES), set(CHOICES["seekbar"]))

    async def test_border_style_and_classic_icons(self):
        self.app.apply_changes({"queue_border": "heavy", "seekbar": "block"})      # не должно падать
        await self.play_from(0)
        toggle = lambda n: iconset.get_icon(n, "braille", "l")
        self.assertTrue(await self.app.settle(lambda: self.app.widgets["#ctl_toggle"].lines == toggle("pause")))
        self.assertEqual(self.app.widgets["#ctl_back"].lines, iconset.get_icon("back", "braille", "s"))
        self.assertEqual(self.app.widgets["#ctl_shuffle"].state, "dim")
        await self.app.action_shuffle()
        self.assertTrue(await self.app.settle(lambda: self.app.widgets["#ctl_shuffle"].state == "active"))

    # ---- MPRIS: действия хоста ----
    async def test_mpris_view_and_stop_keeps_queue(self):
        await self.play_from(1)
        self.assertTrue(await self.app.settle(lambda: self.app.mpris_view().status == "Playing"))
        n = len(self.app._queue_entries())
        await self.app.mpris_pause()
        self.assertTrue(await self.app.settle(lambda: self.app.mpris_view().status == "Paused"))
        await self.app.mpris_play()
        self.assertTrue(await self.app.settle(lambda: self.app.mpris_view().status == "Playing"))
        await self.app.mpris_stop()
        self.assertTrue(await self.app.settle(lambda: self.app.mpris_view().status == "Stopped"))
        self.assertEqual(len(self.app._queue_entries()), n)            # Stop не очищает очередь
        await self.app.mpris_play()                                    # и Play продолжает с того же места
        self.assertTrue(await self.app.settle(lambda: self.app.mpris_view().status == "Playing"))
        self.assertEqual(self.app.mpris_view().queue_pos, 1)

    async def test_mpris_art_url_follows_cover_and_setting(self):
        from fiptui import cover as covers
        original = covers.art_uri
        covers.art_uri = lambda _cover: "file:///tmp/fipt-cover-test.jpg"
        self.addCleanup(setattr, covers, "art_uri", original)
        self.app._cover = covers.Cover(key="test:1", source="fake", image=object())
        self.app.settings["mpris_art"] = True
        self.app._mpris_art_key = ""
        self.assertEqual(self.app.mpris_view().art_url, "file:///tmp/fipt-cover-test.jpg")
        self.app.settings["mpris_art"] = False
        self.assertEqual(self.app.mpris_view().art_url, "")

    async def test_disc_rotation_tracks_position_and_can_be_disabled(self):
        for style in ("disc", "ascii_disc", "kitty_disc", "sixel_disc"):
            with self.subTest(style=style):
                self.app.settings.update(cover=style, disc_rotate=True)
                self.app.player.props["time-pos"] = DISC_ROTATION_SECONDS / 2
                self.app._sync_disc_rotation(True, False)
                self.assertAlmostEqual(self.app._disc_angle, 180.0)
                self.app._sync_disc_rotation(True, True)               # пауза — диск стоит
                self.assertAlmostEqual(self.app._disc_angle, 180.0)
        self.app.settings["disc_rotate"] = False
        self.app._sync_disc_rotation(True, False)
        self.assertEqual(self.app._disc_angle, 0.0)

    async def test_disc_animates_between_mpv_updates_but_freezes_on_pause(self):
        await self.play_from(0)
        self.app.settings.update(cover="kitty_disc", disc_rotate=True)
        self.app.player.props["time-pos"] = 10.0
        clock = iter([100.0, 100.25, 100.25, 100.25])
        with mock.patch.object(app_mod, "time",
                               types.SimpleNamespace(monotonic=lambda: next(clock, 100.25))):
            self.app._tick_disc()                         # запомнили time-pos и его момент
            self.assertAlmostEqual(self.app._disc_angle, (10.0 / DISC_ROTATION_SECONDS * 360) % 360)
            self.app._tick_disc()                         # mpv ещё не присылал новое время
            self.assertAlmostEqual(self.app._disc_angle, (10.25 / DISC_ROTATION_SECONDS * 360) % 360)
        frozen = self.app._disc_angle
        self.app.player.props["pause"] = True
        self.app._tick_disc()
        self.assertEqual(self.app._disc_angle, frozen)
        self.app.settings["disc_rotate"] = False
        self.app._tick_disc()
        self.assertEqual(self.app._disc_angle, 0.0)

    async def test_text_disc_rotates_but_fps_is_capped(self):
        await self.play_from(0)
        for style in ("disc", "ascii_disc"):
            with self.subTest(style=style):
                self.app.settings.update(cover=style, disc_rotate=True, disc_fps=30)
                self.assertEqual(self.app._disc_fps(), app_mod.DISC_TEXT_FPS_MAX)
                self.app._disc_frame_time = 0.0
                self.app.player.props["time-pos"] = 10.0
                clock = iter([100.0, 100.1, 100.3])
                with mock.patch.object(app_mod, "time",
                                       types.SimpleNamespace(monotonic=lambda: next(clock, 100.3))):
                    self.app._tick_disc()
                    first = self.app._disc_angle
                    self.app._tick_disc()             # 1/30 c — для текста слишком рано
                    self.assertEqual(self.app._disc_angle, first)
                    self.app._tick_disc()             # прошло 0.3 c — кадр пора
                    self.assertNotEqual(self.app._disc_angle, first)
        self.app.settings.update(cover="kitty_disc", disc_rotate=True, disc_fps=30)
        self.assertEqual(self.app._disc_fps(), 30)

    async def test_disc_fps_throttles_frames(self):
        await self.play_from(0)
        self.app.settings.update(cover="kitty_disc", disc_rotate=True, disc_fps=2)
        self.app.player.props["time-pos"] = 0.0
        clock = iter([100.0, 100.1, 100.6])
        with mock.patch.object(app_mod, "time",
                               types.SimpleNamespace(monotonic=lambda: next(clock, 100.6))):
            self.app._tick_disc()
            first = self.app._disc_angle
            self.app._tick_disc()                     # слишком рано для следующего кадра
            self.assertEqual(self.app._disc_angle, first)
            self.app._tick_disc()                     # прошло 0.5 с — кадр пора
            self.assertAlmostEqual(self.app._disc_angle, (0.6 / DISC_ROTATION_SECONDS * 360) % 360)

    async def test_adaptive_theme_toggle(self):
        from fiptui import cover as covers
        original = covers.accent_color
        covers.accent_color = lambda _cover: "#ff8800"
        self.addCleanup(setattr, covers, "accent_color", original)
        self.app._cover = covers.Cover(key="test:2", source="fake", image=object())
        self.app.settings["adaptive_theme"] = True
        self.app._accent_key = ""
        self.app._apply_accent()
        self.assertEqual(self.app.adaptive_accent, "#ff8800")
        self.app.apply_changes({"adaptive_theme": False})
        self.assertIsNone(self.app.adaptive_accent)

    async def test_mpris_volume_shuffle_repeat(self):
        await self.play_from(0)
        await self.app.mpris_set_volume(999)
        self.assertTrue(await self.app.settle(lambda: self.app.player.props.get("volume") == 130))
        await self.app.mpris_set_repeat("track")
        self.assertTrue(await self.app.settle(lambda: self.app.mpris_view().repeat == "track"))
        await self.app.mpris_set_shuffle(True)
        self.assertTrue(self.app.mpris_view().shuffle)
        await self.app.mpris_set_shuffle(True)                         # повтор не переключает обратно
        self.assertTrue(self.app.mpris_view().shuffle)

    async def test_mpv_death_is_handled(self):
        await self.play_from(0)
        self.app.player._proc.kill()
        self.assertTrue(await self.app.settle(lambda: "mpv" in self.log() and not self.app.player.running))
        self.app.log_box.lines.clear()
        await self.app.action_next()
        self.assertTrue(self.log())                                    # пользователь видит причину
        await self.app.settle()
        self.assertIn("mpv", self.app.widgets["#now_title"].text)
        await self.app.action_restart_player()                         # восстановление из палитры
        self.assertTrue(self.app.player.running)

    async def test_quit_saves_state_and_restore_works(self):
        await self.play_from(2)
        self.assertTrue(await self.app.settle(lambda: self.app.player.props.get("volume") == 80.0))
        await self.app.player.set_property("volume", 61)
        await self.app.settle(lambda: self.app.player.props.get("volume") == 61)
        await self.app.action_quit()
        self.assertTrue(self.app.exited)
        self.assertFalse(self.app.player.running)
        with open(queue_store.paths.QUEUE_PATH, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved, {"files": self.files, "index": 2})
        with open(queue_store.paths.SETTINGS_PATH, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["volume"], 61)

        app2 = AppUnderTest()
        app2.settings["mpv_path"] = self.binary
        try:
            self.assertTrue(await app2._start_player())
            await app2._restore_queue()
            self.assertTrue(await app2.settle(lambda: len(app2.widgets["#queue"].options) == 5))
            self.assertEqual(app2._resume_index, 2)
            self.assertTrue(app2.player.props.get("idle-active"))      # восстановили, но не стартуем сами
        finally:
            await app2.player.stop()

    async def test_autosave_writes_only_on_change_and_never_empty(self):
        qpath = queue_store.paths.QUEUE_PATH
        self.app._autosave()                                          # очередь пуста — файл не трогаем
        self.assertFalse(os.path.exists(qpath))
        await self.play_from(3)
        self.app._autosave()
        with open(qpath, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"files": self.files, "index": 3})
        os.remove(qpath)
        self.app._autosave()                                          # ничего не менялось — второй раз не пишем
        self.assertFalse(os.path.exists(qpath))
        await self.app.action_next()
        self.assertTrue(await self.app.settle(lambda: self.app.player.props.get("playlist-pos") == 4))
        self.app._autosave()
        with open(qpath, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["index"], 4)

    async def test_volume_setting_applies_to_running_mpv(self):
        self.app.apply_changes({"volume": 33})
        self.assertTrue(await self.app.settle(lambda: self.app.player.props.get("volume") == 33))

    async def test_xf86_error_shown_when_called_from_app_thread(self):
        shown = []
        self.app._log_external_message = shown.append
        def same_thread(*_a, **_k):
            raise RuntimeError("call_from_thread must run in a different thread")
        self.app.call_from_thread = same_thread
        self.app._on_xf86_error("no display")
        self.assertEqual(shown, ["no display"])

    async def test_cover_and_log_hidden_by_class_not_inline_display(self):
        """Регрессия: inline `display = True` перебивал CSS-правило «прятать #m_cover при открытой очереди»
        и приложение намертво зависало (1fr внутри auto) при открытии очереди в мобильной раскладке."""
        class Probe:
            def __init__(self):
                self.classes = {}

            def set_class(self, on, name):
                self.classes[name] = bool(on)

            def __setattr__(self, key, value):
                if key == "display":
                    raise AssertionError("display нельзя ставить inline — только через класс")
                object.__setattr__(self, key, value)

            def refresh_image(self):
                pass

        probes = {w: Probe() for w in ("#cover", "#m_cover")}
        self.app.widgets.update(probes)
        self.app.log_box = Probe()
        self.app.settings.update(cover="off", show_log=False)
        self.app._apply_ui_settings()
        self.assertTrue(probes["#cover"].classes["-off"] and probes["#m_cover"].classes["-off"])
        self.assertTrue(self.app.log_box.classes["-off"])
        self.app.settings.update(cover="halfblock", show_log=True)
        self.app._apply_ui_settings()
        self.assertFalse(probes["#m_cover"].classes["-off"])
        self.assertFalse(self.app.log_box.classes["-off"])
        for rule in ("#cover.-off", "#m_cover.-off", "#log_box.-off"):
            self.assertIn(rule, FiptApp.CSS)

    async def test_lyric_position_uses_delay(self):
        self.app.settings["lyrics_delay"] = 300
        self.assertAlmostEqual(self.app._lyric_position(10.0), 9.7)
        self.assertEqual(self.app._lyric_position(0.1), 0.0)           # не уходим в минус
        self.assertIsNone(self.app._lyric_position(None))
        self.app.settings["lyrics_delay"] = -500                       # отрицательная — показывать раньше
        self.assertAlmostEqual(self.app._lyric_position(10.0), 10.5)

    async def test_cli_targets(self):
        sub = os.path.join(self.music, "x")
        os.makedirs(sub)
        open(os.path.join(sub, "z.ogg"), "w").close()
        app = AppUnderTest(targets=[sub, self.files[0], "https://a.b/c.mp3", "/missing/file.mp3"])
        app.settings["mpv_path"] = self.binary
        try:
            await app._start_player()
            await app._load_cli_targets()
            self.assertTrue(await app.settle(lambda: len(app.widgets["#queue"].options) == 3))
            self.assertIn("/missing/file.mp3", app.log_box.joined())
        finally:
            await app.player.stop()

    async def test_end_file_error_logged(self):
        await self.app.player.command("fake_end_error")
        self.assertTrue(await self.app.settle(lambda: "loading failed" in self.log()))

    async def test_paths_and_music_dir_validation(self):
        self.app._apply_paths({"music_dir": "/definitely/missing", "mpv_args": ""})
        self.assertIn("/definitely/missing", self.log())
        self.assertEqual(self.app.settings["music_dir"], self.music)   # неверная папка не принята
        self.app._apply_music_dir(self.tmp)
        self.assertEqual(self.app.settings["music_dir"], self.tmp)

    async def test_bindings_and_controls_consistent(self):
        keys = {b.action for b in make_bindings("en")}
        for _cid, action, _icon, _size, _tip in CONTROLS:
            self.assertTrue(hasattr(self.app, "action_" + action.split("(")[0]), action)
        self.assertEqual(len(CONTROL_ACTIONS), len(CONTROLS))
        for b in make_bindings("en"):                                  # у каждой привязки есть обработчик
            self.assertTrue(hasattr(self.app, "action_" + b.action.split("(")[0]), b.action)
        self.assertIn("toggle_pause", keys)


class CoverVisibilityTests(unittest.TestCase):
    """Картинка kitty рисуется поверх экрана в обход Textual: её надо убирать, когда обложку закрыли."""

    def setUp(self):
        from fiptui import widgets
        self.widgets = widgets
        self.writes = []
        self._orig_write = widgets.kitty_mod.write
        widgets.kitty_mod.write = lambda data: self.writes.append(data) or True
        self.main, self.modal = object(), object()
        self.cover = widgets.CoverArt()
        self.cover.screen = self.main
        self.cover.app = types.SimpleNamespace(screen=self.main)
        self.cover.region = types.SimpleNamespace(x=2, y=3, width=20, height=10)
        self.cover._cover = types.SimpleNamespace(key="k", image=object(), has_image=True)
        self.cover._active_protocol = lambda: "kitty"
        self.cover._png_bytes = lambda: b"png"

    def tearDown(self):
        self.widgets.kitty_mod.write = self._orig_write

    def test_drawn_in_front_of_text_when_visible(self):
        self.cover._draw_image()
        self.assertEqual(self.cover._proto, "kitty")
        self.assertIn(b"z=0", b"".join(self.writes))   # поверх фона Textual — иначе Zen мерцает

    def test_kitty_disc_redraw_is_atomic(self):
        self.cover._style = "kitty_disc"
        self.cover._rotation = 10
        self.cover._draw_image()
        self.writes.clear()
        self.cover._rotation = 20
        self.cover._draw_image()
        self.assertEqual(len(self.writes), 1)     # delete+transmit одной записью: без мигания
        self.assertIn(b"a=d", self.writes[0])
        self.assertIn(b"a=T", self.writes[0])

    def test_hidden_when_modal_on_top_and_back_after(self):
        self.cover._draw_image()
        self.writes.clear()
        self.cover.app.screen = self.modal                 # открыли окно настроек / библиотеку
        self.cover._tick_image()
        self.assertIsNone(self.cover._proto)
        self.assertIn(b"a=d", b"".join(self.writes))        # картинка удалена
        self.writes.clear()
        self.cover.app.screen = self.main                   # окно закрыли
        self.cover._tick_image()
        self.assertEqual(self.cover._proto, "kitty")
        self.assertIn(b"a=T", b"".join(self.writes))

    def test_sixel_is_not_resent_twice_after_a_fresh_frame(self):
        self.cover._active_protocol = lambda: "sixel"
        self.cover._sixel_bytes = lambda cols, rows: b"sixel-data"
        self.cover._draw_image()
        self.assertEqual(self.cover._proto, "sixel")
        self.writes.clear()
        self.cover._tick_image()
        self.assertEqual(self.writes, [])              # кадр только что записан, рефреш не нужен

    def _sixel_cover(self, style="sixel_disc"):
        self.cover._style = style
        self.cover._active_protocol = lambda: "sixel"
        self.cover._sixel_bytes = lambda cols, rows: b"sixel-data"
        self.cover._cover = types.SimpleNamespace(key="k", image=object(), has_image=True)
        self.cover.app = types.SimpleNamespace(screen=self.main, size=types.SimpleNamespace(height=40))
        self.cover.region = types.SimpleNamespace(x=2, y=3, width=40, height=20)

    def test_sixel_rotation_redraws_over_the_old_frame_without_blanking(self):
        """Раньше каждый кадр винила начинался с пробелов поверх картинки: видимое мигание."""
        self._sixel_cover()
        self.cover._draw_image()
        self.writes.clear()
        self.cover._rotation = 12
        self.cover._draw_image()
        self.assertEqual(len(self.writes), 1)
        self.assertIn(b"sixel-data", self.writes[0])
        self.assertNotIn(b"    ", self.writes[0])                # никакого стирания пробелами

    def test_sixel_box_change_clears_the_old_picture_first(self):
        self._sixel_cover()
        self.cover._draw_image()
        self.writes.clear()
        self.cover.region = types.SimpleNamespace(x=2, y=3, width=24, height=10)    # окно сузили
        self.cover._draw_image()
        joined = b"".join(self.writes)
        self.assertIn(b"    ", joined)                          # старая картинка стёрта
        self.assertIn(b"sixel-data", joined)
        self.assertLess(joined.index(b"    "), joined.index(b"sixel-data"))

    def test_sixel_picture_is_not_shrunk_to_a_corner(self):
        """У sixel пиксель физический: винил 400 px должен занимать всю область, а не 192 px в углу."""
        self._sixel_cover()
        self.cover._draw_image()
        x, y, cols, rows = self.cover._proto_box
        cell_w, cell_h = self.widgets.kitty_mod.cell_size()
        side = self.cover._sixel_side
        self.assertGreaterEqual(side, min(40 * cell_w, 20 * cell_h) - 1 if min(40 * cell_w, 20 * cell_h) <= self.widgets.sixel_mod._DISC_PX
                                else self.widgets.sixel_mod._DISC_PX)
        self.assertGreaterEqual(cols * cell_w, side)             # клетки покрывают картинку целиком
        self.assertLessEqual(x + cols, 2 + 40)                   # и остаются внутри виджета
        self.assertLessEqual(y + rows, 3 + 20)

    def test_sixel_keeps_last_screen_row_free(self):
        """Картинка до последней строки экрана прокручивает его после вывода."""
        self._sixel_cover("sixel")
        self.cover.app.size = types.SimpleNamespace(height=23)
        self.cover.region = types.SimpleNamespace(x=0, y=3, width=60, height=20)     # y + height == 23
        self.cover._draw_image()
        _x, y, _cols, rows = self.cover._proto_box
        self.assertLess(y + rows, 23)

    def test_sixel_is_resent_after_another_cover_cleared_the_screen(self):
        self._sixel_cover("sixel")
        self.cover._draw_image()
        for _ in range(2):                                        # после первой отрисовки Textual перерисовал клетки: два повтора
            self.cover._last_image_write -= 1.0
            self.cover._tick_image()
        self.cover._last_image_write -= 1.0                       # кадр уже не «только что записан»
        self.writes.clear()
        self.cover._tick_image()
        self.assertEqual(self.writes, [])                         # ничего не менялось: не шлём вслепую каждые 0.3 с
        self.widgets.CoverArt._epoch += 1                         # соседняя обложка затёрла область
        self.cover._tick_image()
        self.assertEqual(len(self.writes), 1)
        self.assertIn(b"sixel-data", self.writes[0])

    def test_sixel_heartbeat_when_idle_for_long(self):
        self._sixel_cover("sixel")
        self.cover._draw_image()
        self.cover._resend_boost = 0
        self.cover._last_image_write -= self.widgets._SIXEL_HEARTBEAT + 0.1
        self.writes.clear()
        self.cover._tick_image()
        self.assertEqual(len(self.writes), 1)                     # на случай тоста/окна, закрывших область

    def test_clear_bumps_epoch_and_uses_free_for_kitty(self):
        self.cover._draw_image()
        self.writes.clear()
        self.cover._clear_image()
        self.assertIn(b"d=I", b"".join(self.writes))             # данные картинки освобождены в терминале
        self._sixel_cover("sixel")
        self.cover._draw_image()
        before = self.widgets.CoverArt._epoch
        self.cover._clear_image(repaint=False)
        self.assertEqual(self.widgets.CoverArt._epoch, before + 1)

    def test_emit_prefers_the_textual_driver_writer(self):
        """Через writer-поток Textual картинка не вклинивается в середину его кадра."""
        sent = []
        self.cover.app = types.SimpleNamespace(screen=self.main, _driver=types.SimpleNamespace(write=sent.append))
        self.writes.clear()
        self.assertTrue(self.cover._emit(b"\x1b[1;1Hdata"))
        self.assertEqual(sent, ["\x1b[1;1Hdata"])
        self.assertEqual(self.writes, [])                         # напрямую в tty не писали

    def test_emit_falls_back_to_direct_write(self):
        self.cover.app = types.SimpleNamespace(screen=self.main, _driver=types.SimpleNamespace(write=lambda s: 1 / 0))
        self.assertTrue(self.cover._emit(b"abc"))
        self.assertEqual(self.writes, [b"abc"])

    def test_hidden_widget_has_no_image(self):
        self.cover._draw_image()
        self.cover.region = types.SimpleNamespace(x=0, y=0, width=0, height=0)   # display: none (очередь вместо обложки)
        self.cover._tick_image()
        self.assertIsNone(self.cover._proto)


if __name__ == "__main__":
    unittest.main()
