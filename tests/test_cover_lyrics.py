"""Тесты обложек, бейджа качества и текста песен (без Textual и mpv)."""
import io
import os
import stat
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock
from urllib.parse import unquote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from fiptui import cover, kitty, lyrics, media, settings, sixel  # noqa: E402


class QualityBadgeTests(unittest.TestCase):
    def test_flac_badge(self):
        tracks = [{"type": "audio", "selected": True, "codec": "flac",
                   "demux-samplerate": 96000, "demux-bitrate": 2304000}]
        self.assertEqual(media.quality_badge(tracks), "FLAC · 96 kHz · 2304 kbps")

    def test_empty_and_missing(self):
        self.assertEqual(media.quality_badge(None), "")
        self.assertEqual(media.quality_badge([]), "")
        self.assertEqual(media.quality_badge([{"type": "video"}]), "")

    def test_prefers_selected(self):
        tracks = [
            {"type": "audio", "codec": "aac", "demux-samplerate": 48000},
            {"type": "audio", "selected": True, "codec": "flac", "demux-samplerate": 44100},
        ]
        self.assertEqual(media.quality_badge(tracks), "FLAC · 44.1 kHz")


class LyricsTests(unittest.TestCase):
    def test_parse_lrc(self):
        found = lyrics.parse_lrc("[ar:x]\n[00:01.00]one\n[00:12.5][00:20]two\n[01:02]three\n")
        self.assertEqual(found, ((1.0, "one"), (12.5, "two"), (20.0, "two"), (62.0, "three")))

    def test_lrc_offset_tag(self):
        text = "[offset:+500]\n[00:01.00]one\n[00:10.00]two\n"
        self.assertEqual(lyrics.parse_lrc(text), ((0.5, "one"), (9.5, "two")))      # + — строки раньше
        self.assertEqual(lyrics.parse_lrc("[offset:-250]\n[00:01.00]one"), ((1.25, "one"),))
        self.assertEqual(lyrics.parse_lrc("[offset:+5000]\n[00:01.00]one"), ((0.0, "one"),))   # не меньше нуля

    def test_lyrics_delay_setting(self):
        base = settings.default_settings()
        self.assertEqual(base["lyrics_delay"], 300)
        self.assertEqual(settings.sanitize({"lyrics_delay": 99999}, base)["lyrics_delay"], 2000)
        self.assertEqual(settings.sanitize({"lyrics_delay": -5}, base)["lyrics_delay"], -5)

    def test_plain_and_active_line(self):
        self.assertEqual(lyrics.split_plain("[ar:x]\nhello\n\nworld"), ("hello", "world"))
        found = lyrics.Lyrics("synced", ((1.0, "a"), (3.0, "b"), (5.0, "c")))
        self.assertEqual(found.active_index(0), -1)
        self.assertEqual(found.active_index(1), 0)
        self.assertEqual(found.active_index(4.9), 1)
        self.assertEqual(found.active_index(99), 2)

    def test_sidecar_lrc(self):
        tmp = tempfile.mkdtemp()
        audio = os.path.join(tmp, "song.mp3")
        open(audio, "wb").close()
        with open(os.path.join(tmp, "song.lrc"), "w", encoding="utf-8") as f:
            f.write("[00:01.00]hello\n[00:02.00]world\n")
        found = lyrics.load(audio, online=False)
        self.assertEqual(found.kind, "synced")
        self.assertEqual(found.source, ".lrc")
        self.assertEqual(found.lines[1], (2.0, "world"))

    def test_missing_lyrics(self):
        self.assertEqual(lyrics.load("/no/such.mp3", online=False).kind, "none")

    def _online(self, fetch):
        """load(online=True) с подменённым запросом к lrclib и временным кэшем."""
        tmp = Path(tempfile.mkdtemp())
        with mock.patch.object(lyrics.paths, "CONFIG_DIR", tmp), \
                mock.patch.object(lyrics, "_fetch_lrclib", fetch):
            return tmp, lyrics.load("", "Song", "Artist", "", 100, online=True)

    def test_network_failure_is_not_cached(self):
        def down(*_a):
            raise lyrics._Unreachable("offline")
        tmp, found = self._online(down)
        self.assertEqual(found.kind, "none")
        self.assertFalse((tmp / "lyrics_cache").exists())          # «нет сети» не превращается в «текста нет»
        good = lyrics.Lyrics("plain", ("la",), "lrclib")
        with mock.patch.object(lyrics.paths, "CONFIG_DIR", tmp), \
                mock.patch.object(lyrics, "_fetch_lrclib", lambda *a: good):
            self.assertEqual(lyrics.load("", "Song", "Artist", "", 100, online=True), good)

    def test_not_found_is_cached(self):
        tmp, found = self._online(lambda *a: None)
        self.assertEqual(found.kind, "none")
        def boom(*_a):
            raise AssertionError("cache must be used")
        with mock.patch.object(lyrics.paths, "CONFIG_DIR", tmp), mock.patch.object(lyrics, "_fetch_lrclib", boom):
            self.assertEqual(lyrics.load("", "Song", "Artist", "", 100, online=True).kind, "none")

    def test_http_errors_are_classified(self):
        def fail(exc):
            def opener(*_a, **_k):
                raise exc
            return opener
        def http(code):
            return urllib.error.HTTPError("https://lrclib.net", code, "x", {}, io.BytesIO(b""))
        with mock.patch.object(lyrics.urllib.request, "urlopen", fail(http(404))):
            self.assertIsNone(lyrics._fetch_lrclib("Song", "", "", None))          # такого трека нет
        for exc in (http(500), http(429), urllib.error.URLError("offline"), TimeoutError()):
            with mock.patch.object(lyrics.urllib.request, "urlopen", fail(exc)):
                with self.assertRaises(lyrics._Unreachable):
                    lyrics._fetch_lrclib("Song", "", "", None)


class KittyTests(unittest.TestCase):
    def test_supported_detection(self):
        self.assertFalse(kitty.supported({}))
        self.assertTrue(kitty.supported({"KITTY_WINDOW_ID": "1"}))
        self.assertTrue(kitty.supported({"TERM": "xterm-kitty"}))
        self.assertTrue(kitty.supported({"TERM_PROGRAM": "WezTerm"}))
        self.assertFalse(kitty.supported({"TERM": "xterm-256color", "TERM_PROGRAM": "iTerm.app"}))

    def test_fit_square(self):
        self.assertEqual(kitty.fit_square(30, 8), (16, 8))
        self.assertEqual(kitty.fit_square(80, 20), (40, 20))
        self.assertEqual(kitty.fit_square(3, 1), (2, 1))
        self.assertEqual(kitty.fit_square(0, 0), (1, 1))
        # широкая клетка foot (12x20): квадрат занимает больше строк, чем при 8x16
        self.assertEqual(kitty.fit_square(40, 20, 12, 20), (33, 20))

    def test_cell_size_from_env(self):
        self.assertEqual(kitty.cell_size({"FIPT_CELL_W": "11", "FIPT_CELL_H": "22"}), (11, 22))

    def test_transmit_single_chunk(self):
        seq = kitty.transmit(b"PNGDATA", 10, 5, 42)
        self.assertTrue(seq.startswith(b"\x1b_G"))
        for token in (b"a=T", b"f=100", b"i=42", b"c=10", b"r=5", b"q=2"):
            self.assertIn(token, seq)
        self.assertNotIn(b"m=1", seq)
        self.assertTrue(seq.endswith(b"\x1b\\"))

    def test_transmit_chunks(self):
        seq = kitty.transmit(b"x" * 10000, 4, 2, 7)
        self.assertEqual(seq.count(b"\x1b_G"), 4)      # 13336 байт base64 -> 4 куска
        self.assertEqual(seq.count(b"m=1"), 3)

    def test_delete_and_move(self):
        seq = kitty.delete(42)
        for token in (b"a=d", b"d=i", b"i=42"):
            self.assertIn(token, seq)
        self.assertEqual(kitty.move_cursor(3, 7), b"\x1b[3;7H")

    def test_encode_png(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow не установлен")
        data = kitty.encode_png(Image.new("RGB", (40, 20), (1, 2, 3)))
        self.assertIsNotNone(data)
        self.assertTrue(data.startswith(b"\x89PNG"))
        disc = kitty.encode_png(Image.new("RGB", (40, 40), (220, 30, 20)), disc=True, rotation=90)
        self.assertIsNotNone(disc)
        with Image.open(io.BytesIO(disc)) as image:
            self.assertEqual(image.mode, "RGBA")
            self.assertEqual(image.getpixel((0, 0))[3], 0)     # угол прозрачный
            self.assertEqual(image.getpixel((20, 2))[3], 255)  # тело диска

    def test_not_supported_inside_multiplexer_unless_forced(self):
        # KITTY_WINDOW_ID наследуется в tmux, но картинки туда не доходят — обложка пропадала совсем
        self.assertFalse(kitty.supported({"KITTY_WINDOW_ID": "1", "TMUX": "/tmp/tmux-1000/default,1,0"}))
        self.assertFalse(kitty.supported({"TERM": "xterm-kitty", "STY": "123.pts-0.host"}))
        self.assertTrue(kitty.supported({"KITTY_WINDOW_ID": "1", "TMUX": "x", "FIPT_KITTY": "1"}))
        self.assertFalse(kitty.supported({"KITTY_WINDOW_ID": "1", "FIPT_KITTY": "0"}))

    def test_delete_can_free_image_data(self):
        self.assertIn(b"d=i", kitty.delete(5))                # замена кадра: данные оставляем
        self.assertIn(b"d=I", kitty.delete(5, free=True))     # обложку убрали совсем: освобождаем память терминала

    def test_encode_png_letterboxes_to_the_cell_box_aspect(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow не установлен")
        # область 33x15 клеток 10x22 px = 330x330... берём заведомо неквадратную: 10 клеток x 22 px против 5 x ...
        aspect = (21 * 10) / (10 * 22)                        # 210 x 220 px
        data = kitty.encode_png(Image.new("RGB", (80, 80), (200, 30, 20)), max_px=100, disc=True, aspect=aspect)
        with Image.open(io.BytesIO(data)) as image:
            self.assertEqual(image.mode, "RGBA")
            self.assertAlmostEqual(image.width / image.height, aspect, places=1)
            self.assertEqual(image.getpixel((0, 0))[3], 0)    # поля холста прозрачны
        square = kitty.encode_png(Image.new("RGB", (80, 80), (1, 2, 3)), max_px=64, aspect=1.0)
        with Image.open(io.BytesIO(square)) as image:
            self.assertEqual(image.size, (64, 64))            # почти квадрат — ничего не добавляем

    def test_write_finishes_partial_and_blocked_writes(self):
        payload = b"x" * 1000
        calls = []

        def fake_write(fd, view):
            calls.append(len(view))
            if len(calls) == 1:
                return 300                                    # записано не всё
            if len(calls) == 2:
                raise BlockingIOError()                       # tty неблокирующий и занят
            return len(view)

        stream = mock.Mock()
        stream.isatty.return_value = True
        stream.fileno.return_value = 1
        with mock.patch.object(kitty.sys, "__stdout__", stream), \
                mock.patch.object(kitty.os, "write", fake_write), \
                mock.patch.object(kitty.select, "select", lambda *a: ([], [], [])):
            self.assertTrue(kitty.write(payload))
        self.assertEqual(calls, [1000, 700, 700])             # досланы все 1000 байт, обрывка нет

    def test_write_gives_up_when_terminal_never_drains(self):
        stream = mock.Mock()
        stream.isatty.return_value = True
        stream.fileno.return_value = 1

        def blocked(fd, view):
            raise BlockingIOError()

        with mock.patch.object(kitty.sys, "__stdout__", stream), \
                mock.patch.object(kitty.os, "write", blocked), \
                mock.patch.object(kitty.select, "select", lambda *a: ([], [], [])):
            self.assertFalse(kitty.write(b"data", timeout=0.0))


class SixelTests(unittest.TestCase):
    def test_supported_detection(self):
        self.assertFalse(sixel.supported({}))
        self.assertTrue(sixel.supported({"TERM": "foot"}))
        self.assertTrue(sixel.supported({"TERM": "xterm-256color", "TERM_PROGRAM": "WezTerm"}))
        self.assertTrue(sixel.supported({"FIPT_SIXEL": "1"}))
        self.assertFalse(sixel.supported({"TERM": "xterm-256color", "TERM_PROGRAM": "iTerm.app"}))

    def test_target_pixels(self):
        self.assertEqual(sixel.target_pixels(16, 8), (128, 128))
        self.assertEqual(sixel.target_pixels(16, 8, 12, 20), (192, 160))
        width, height = sixel.target_pixels(200, 100)
        self.assertLessEqual(max(width, height), sixel._MAX_PX)

    def test_encode(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow не установлен")
        data = sixel.encode(Image.new("RGB", (20, 20), (1, 2, 3)), 16, 16)
        self.assertIsNotNone(data)
        # P2=1: пиксели без цвета прозрачны (иначе foot/xterm заливают их чёрным)
        self.assertTrue(data.startswith(b"\x1bP0;1;q"))
        self.assertTrue(data.endswith(b"\x1b\\"))
        for token in (b"#", b"-"):                            # `$` нужен только при нескольких цветах в полосе
            self.assertIn(token, data)
        two = Image.new("RGB", (20, 20), (250, 250, 250))
        two.paste((5, 5, 5), (0, 0, 10, 20))
        self.assertIn(b"$", sixel.encode(two, 16, 16, colors=4))
        disc = sixel.encode(Image.new("RGB", (40, 40), (220, 30, 20)), 32, 32,
                            disc=True, rotation=45)
        self.assertIsNotNone(disc)
        self.assertTrue(disc.startswith(b"\x1bP0;1;q"))

    @staticmethod
    def _decode(data):
        """Независимый мини-декодер sixel: (w, h, {(x, y): (r, g, b)}, тело)."""
        assert data.startswith(b"\x1bP") and data.endswith(b"\x1b\\")
        body = data[data.index(b"q") + 1:-2]
        pal, px, color, x, y, i, w, h = {}, {}, (0, 0, 0), 0, 0, 0, 0, 0

        def number():
            nonlocal i
            j = i
            while j < len(body) and 48 <= body[j] <= 57:
                j += 1
            value, i = int(body[i:j] or 0), j
            return value

        def paint(char, count):
            nonlocal x
            for _ in range(count):
                for dy in range(6):
                    if (char - 63) >> dy & 1:
                        px[(x, y + dy)] = color
                x += 1

        while i < len(body):
            c = body[i]
            if c == 0x22:
                i += 1
                vals = [number()]
                while i < len(body) and body[i] == 59:
                    i += 1
                    vals.append(number())
                w, h = vals[2], vals[3]
            elif c == 0x23:
                i += 1
                index = number()
                if i < len(body) and body[i] == 59:
                    vals = []
                    while i < len(body) and body[i] == 59:
                        i += 1
                        vals.append(number())
                    pal[index] = tuple(round(v * 255 / 100) for v in vals[1:4])
                color = pal.get(index, (0, 0, 0))
            elif c == 0x21:
                i += 1
                count = number()
                paint(body[i], count)
                i += 1
            elif c == 0x24:
                x, i = 0, i + 1
            elif c == 0x2d:
                x, y, i = 0, y + 6, i + 1
            elif 63 <= c <= 126:
                paint(c, 1)
                i += 1
            else:
                raise ValueError(f"лишний байт {c} на позиции {i}")
        return w, h, px, body

    def test_flat_image_roundtrip_fills_every_pixel(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow не установлен")
        image = Image.new("RGB", (60, 60), (200, 40, 40))
        for y in range(30):
            for x in range(60):
                image.putpixel((x, y), (30, 60, 220))
        w, h, px, body = self._decode(sixel.encode(image, 50, 40, colors=8))
        self.assertEqual((w, h), (50, 40))
        self.assertEqual(len(px), 50 * 40)                   # каждый пиксель напечатан
        self.assertFalse(body.endswith(b"-"))                # лишний `-` в конце мог прокрутить экран
        top, bottom = px[(25, 2)], px[(25, 37)]
        self.assertGreater(top[2], top[0])                   # сверху синий
        self.assertGreater(bottom[0], bottom[2])             # снизу красный

    def test_disc_is_round_transparent_outside_and_not_stretched(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow не установлен")
        image = Image.new("RGB", (120, 80), (220, 30, 20))   # неквадратная обложка
        size = 96
        w, h, px, _body = self._decode(sixel.encode(image, size, size, colors=16, disc=True, rotation=37))
        self.assertEqual((w, h), (size, size))
        self.assertNotIn((0, 0), px)                          # угол не печатается: виден фон терминала
        self.assertNotIn((size - 1, size - 1), px)
        self.assertNotIn((size // 2, size // 2), px)          # отверстие
        self.assertIn((size // 2, 4), px)
        hole = max(2, size // 16)
        missing = 0
        for y in range(size):
            for x in range(size):
                radius2 = (x + 0.5 - size / 2) ** 2 + (y + 0.5 - size / 2) ** 2
                if (hole + 2) ** 2 < radius2 < (size / 2 - 2) ** 2 and (x, y) not in px:
                    missing += 1
        self.assertEqual(missing, 0)                          # круг закрашен целиком, без дыр

    def test_prepared_frames_share_one_palette(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow не установлен")
        image = Image.new("RGB", (80, 80), (10, 200, 120))
        for x in range(80):
            for y in range(40):
                image.putpixel((x, y), (240, 90, 20))
        prep = sixel.prepare(image, 64, 64, colors=8, disc=True)
        self.assertIsNotNone(prep)
        first, second = sixel.encode_prepared(prep, 0), sixel.encode_prepared(prep, 60)
        header = lambda data: sorted(chunk for chunk in data.split(b"#") if b";2;" in chunk.split(b"$")[0][:20])
        self.assertTrue(header(first))
        self.assertEqual(header(first)[:1], header(second)[:1])   # цвета не «плывут» между кадрами винила
        self.assertNotEqual(first, second)

    def test_square_side_and_cells_match_physical_size(self):
        # sixel не масштабируется терминалом: 40x20 клеток 10x20 px — это 400x400 px, а не 192.
        self.assertEqual(sixel.square_side(40, 20, 10, 20, max_px=sixel._DISC_PX), 400)
        self.assertEqual(sixel.box_cells(400, 10, 20), (40, 20))
        self.assertEqual(sixel.box_cells(405, 10, 20), (41, 21))   # неполная клетка занимает целую
        # больше потолка — рисуем потолком, а клетки считаем по реальному размеру картинки (для центрирования)
        side = sixel.square_side(120, 60, 10, 20, max_px=sixel._MAX_PX)
        self.assertEqual(side, sixel._MAX_PX)
        self.assertEqual(sixel.box_cells(side, 10, 20), (80, 40))

    def test_place_restores_cursor(self):
        out = sixel.place(3, 4, b"DATA")
        self.assertEqual(out, b"\x1b7\x1b[5;4HDATA\x1b8")

    def test_rle_trims_and_repeats(self):
        self.assertEqual(sixel._rle(bytearray([1, 1, 1, 1, 1, 0, 0])), b"!5@")
        self.assertEqual(sixel._rle(bytearray([0, 0, 0, 0, 2])), b"!4?A")
        self.assertEqual(sixel._rle(bytearray([3, 3, 0])), b"BB")
        self.assertEqual(sixel._rle(bytearray([0, 0])), b"")

    def test_clear(self):
        data = sixel.clear(2, 3, 4, 2)
        self.assertIn(b"\x1b[4;3H", data)      # y+1, x+1
        self.assertIn(b"    ", data)


class CoverTests(unittest.TestCase):
    def test_render_alignment(self):
        found = cover.procedural("x")
        left = cover.render(found, 20, 6, "halfblock", "left").plain.splitlines()[0]
        center = cover.render(found, 20, 6, "halfblock", "center").plain.splitlines()[0]
        right = cover.render(found, 20, 6, "halfblock", "right").plain.splitlines()[0]
        self.assertFalse(left.startswith(" "))
        self.assertTrue(center.startswith(" "))
        self.assertFalse(right.endswith(" "))

    def test_rotate_pixels(self):
        pixels = [(x * 30, y * 10, 40) for y in range(8) for x in range(8)]   # cols=8, rows=4 -> 8x8
        self.assertEqual(cover.rotate_pixels(pixels, 8, 4, 0), pixels)
        rotated = cover.rotate_pixels(pixels, 8, 4, 90)
        self.assertNotEqual(rotated, pixels)
        self.assertEqual(len(rotated), len(pixels))
        self.assertEqual(cover.rotate_pixels(pixels, 8, 4, 360), pixels)

    def test_accent_color_from_pixels_without_pillow(self):
        class FakeImage:
            def getdata(self):
                return [(210, 25, 30)] * 200 + [(15, 15, 15)] * 200

        cover._ACCENT_CACHE.clear()
        self.addCleanup(cover._ACCENT_CACHE.clear)
        found = cover.accent_color(cover.Cover(key="fake:1", source="fake", image=FakeImage()))
        self.assertRegex(found or "", r"^#[0-9a-f]{6}$")
        r, g, b = (int(found[i:i + 2], 16) for i in (1, 3, 5))
        self.assertGreater(r, g)
        self.assertGreater(r, b)
        self.assertIsNone(cover.accent_color(cover.procedural("/x.mp3")))

    def test_art_uri_is_world_readable_jpeg(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow не установлен")
        tmp = tempfile.mkdtemp()
        cover._ART_CACHE.clear()
        self.addCleanup(cover._ART_CACHE.clear)
        image = Image.new("RGB", (32, 32), (180, 40, 20))
        with mock.patch.object(cover.tempfile, "gettempdir", lambda: tmp):
            uri = cover.art_uri(cover.Cover(key="/music/a.mp3:1:folder", source="folder", image=image))
            self.assertEqual(uri, cover.art_uri(cover.Cover(key="/music/a.mp3:1:folder", source="folder", image=image)))
        self.assertTrue(uri.startswith("file://"))
        self.assertIn("fipt-cover-", uri)
        path = unquote(uri.removeprefix("file://"))
        self.assertTrue(path.endswith(".jpg"))
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
        with Image.open(path) as written:
            self.assertEqual(written.size, (32, 32))

    def test_extra_cover_names(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow не установлен")
        tmp = tempfile.mkdtemp()
        audio = os.path.join(tmp, "a.mp3")
        with open(audio, "wb") as f:
            f.write(b"not audio")
        Image.new("RGB", (10, 10), (1, 2, 3)).save(os.path.join(tmp, "myart.png"))
        found = cover.load(audio, "myart.png")
        self.assertEqual(found.source, "folder")
        self.assertIn("myart.png", found.key)

    def test_procedural_render_shapes(self):
        found = cover.procedural("/music/a.mp3")
        self.assertEqual(found.source, "procedural")
        for style in ("halfblock", "ascii", "disc", "ascii_disc", "kitty_disc", "sixel_disc"):
            text = cover.render(found, 20, 6, style)
            self.assertTrue(text.plain.strip(), style)
        self.assertEqual(cover.render(found, 20, 6, "off").plain, "")

    def test_ascii_batches_styles(self):
        found = cover.procedural("/music/a.mp3")
        text = cover.render(found, 40, 20, "ascii")
        self.assertEqual(len(text.plain.splitlines()[0]), 40)
        self.assertLess(len(text.spans), 40 * 20)      # соседние клетки сливаются в один span

    def test_render_rows_match_text_render(self):
        """Быстрый путь (строки кусков) должен совпадать с Rich-текстом."""
        found = cover.procedural("/music/a.mp3")
        for style in ("halfblock", "ascii", "disc", "ascii_disc"):
            for angle in (0.0, 45.0, 123.0):
                rows = cover.render_rows(found, 40, 20, style, "center", angle)
                expected = cover.render(found, 40, 20, style, "center", angle)
                self.assertTrue(rows, style)
                self.assertEqual(len(rows), 20, style)
                for row in rows:
                    self.assertLessEqual(sum(len(part) for part, _ in row), 40, style)
                built = "\n".join("".join(part for part, _ in row) for row in rows)
                self.assertEqual(built.rstrip("\n"), expected.plain.rstrip("\n"), style)

    def test_vinyl_text_modes_use_fewer_spans(self):
        found = cover.procedural("/music/a.mp3")
        for style in ("disc", "ascii_disc"):
            text = cover.render(found, 40, 20, style, rotation=45)
            self.assertLess(len(text.spans), 400, style)   # цвет через клетку -> пары клеток сливаются

    def test_disc_styles(self):
        for style in ("disc", "ascii_disc", "kitty_disc", "sixel_disc"):
            self.assertTrue(cover.is_disc_style(style), style)
        for style in ("halfblock", "ascii", "kitty", "sixel", "auto", "off"):
            self.assertFalse(cover.is_disc_style(style), style)

    def test_folder_cover(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow не установлен")
        tmp = tempfile.mkdtemp()
        audio = os.path.join(tmp, "a.mp3")
        with open(audio, "wb") as f:
            f.write(b"not audio")
        Image.new("RGB", (30, 20), (10, 200, 50)).save(os.path.join(tmp, "folder.jpg"))
        found = cover.load(audio)
        self.assertEqual(found.source, "folder")
        self.assertTrue(found.has_image)
        self.assertIn("▀", cover.render(found, 20, 6, "halfblock").plain)

    @unittest.skipUnless(cover.available(), "нужен Pillow")
    def test_text_cover_rows_are_not_interleaved(self):
        """Регрессия: клетка брала два соседних пикселя, из-за чего обложка «двоилась»."""
        from PIL import Image
        image = Image.new("RGB", (40, 40), (255, 255, 255))
        for y in range(20, 40):
            for x in range(40):
                image.putpixel((x, y), (0, 0, 0))
        found = cover.Cover(key="split:1", source="folder", image=image)
        lines = cover.render(found, 40, 20, "ascii").plain.splitlines()
        self.assertTrue(lines[0].strip())          # верхняя половина белая
        self.assertNotIn(" ", lines[0])
        self.assertEqual(lines[-1].strip(), "")    # нижняя половина чёрная

    @unittest.skipUnless(cover.available(), "нужен Pillow")
    def test_real_image_renders_in_every_text_style(self):
        """Регрессия: текстовые стили не должны оставаться пустыми из-за Pillow API."""
        from PIL import Image
        image = Image.new("RGB", (64, 64), (210, 40, 30))
        found = cover.Cover(key="real:1", source="folder", image=image)
        for style in ("halfblock", "ascii", "disc", "ascii_disc"):
            text = cover.render(found, 30, 10, style)
            self.assertTrue(text.plain.strip(), style)
            self.assertGreater(sum(ch not in " \n" for ch in text.plain), 20, style)

    def test_no_track_cover_is_blank(self):
        for style in ("halfblock", "ascii", "disc", "kitty", "sixel", "auto"):
            self.assertEqual(
                cover.render(cover.Cover(key="idle", source="none"), 30, 10, style).plain,
                "", style)

    @unittest.skipUnless(cover.available(), "нужен Pillow")
    def test_broken_image_falls_back_to_procedural(self):
        class Broken:
            size = (100, 100)

            def crop(self, *_args):
                raise RuntimeError("bad image")

        found = cover.Cover(key="broken:1", source="embedded", image=Broken(), seed=7)
        text = cover.render(found, 30, 10, "halfblock")
        self.assertTrue(text.plain.strip())

    @unittest.skipUnless(cover.available(), "нужен Pillow")
    def test_grid_keeps_text_and_raster_sizes_in_sync(self):
        from PIL import Image
        found = cover.Cover(key="real:2", source="folder",
                            image=Image.new("RGB", (40, 40), (10, 120, 200)))
        grid = kitty.fit_square(80, 20)
        text = cover.render(found, 80, 20, "halfblock", grid=grid)
        rows = [line for line in text.plain.splitlines() if line.strip()]
        self.assertEqual(len(rows), grid[1])
        self.assertEqual(len(rows[0]), (80 - grid[0]) // 2 + grid[0])

    @unittest.skipUnless(cover.available(), "нужен Pillow")
    def test_big_cover_is_downscaled(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (3000, 2000), (10, 200, 30)).save(buf, "JPEG")
        img = cover._decode_image(buf.getvalue())
        self.assertEqual(img.mode, "RGB")
        self.assertLessEqual(max(img.size), cover._MAX_IMAGE_SIDE)
        self.assertAlmostEqual(img.size[0] / img.size[1], 1.5, places=1)           # пропорции сохранены
        buf = io.BytesIO()
        Image.new("RGBA", (200, 100), (1, 2, 3, 128)).save(buf, "PNG")
        self.assertEqual(cover._decode_image(buf.getvalue()).size, (200, 100))     # маленькие не трогаем

    def test_missing_file_is_procedural(self):
        self.assertEqual(cover.load("/no/such.mp3").source, "procedural")


class SettingsTests(unittest.TestCase):
    def test_cover_customization(self):
        base = settings.default_settings()
        clean = settings.sanitize({
            "cover": "sixel", "cover_align": "right", "cover_rows": 99,
            "cover_names": "", "show_quality": False,
        }, base)
        self.assertEqual(clean["cover"], "sixel")
        self.assertEqual(clean["cover_align"], "right")
        self.assertEqual(clean["cover_rows"], 30)      # INT_LIMITS
        self.assertEqual(clean["cover_names"], "")     # разрешено пустое
        self.assertFalse(clean["show_quality"])

    def test_bad_cover_values_rejected(self):
        base = settings.default_settings()
        clean = settings.sanitize({"cover": "bogus", "cover_align": "diagonal"}, base)
        self.assertEqual(clean["cover"], base["cover"])
        self.assertEqual(clean["cover_align"], base["cover_align"])


if __name__ == "__main__":
    unittest.main()
