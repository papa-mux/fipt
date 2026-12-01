"""Мелкие виджеты плеера: кнопка без фокуса, кликабельная полоса перемотки."""
from __future__ import annotations

import time

from rich.text import Text
from textual import events
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Button

from . import cover as cover_mod
from . import kitty as kitty_mod
from . import sixel as sixel_mod
from .media import bar_cells, click_fraction
from .themes import rich_color

try:  # в тестах Textual заменён заглушкой — тогда быстрый путь просто выключен
    from rich.segment import Segment as _Segment
    from textual.strip import Strip as _Strip
except Exception:  # noqa: BLE001
    _Segment = _Strip = None


def theme_color(widget, key: str, fallback: str) -> str:
    """Цвет из переменных темы Textual в виде '#rrggbb' (безопасно для Rich)."""
    try:
        accent = getattr(widget.app, "adaptive_accent", None)
        if accent and key in ("fipt-seek", "fipt-active"):
            return rich_color(accent, fallback)
        return rich_color(widget.app.get_css_variables().get(key), fallback)
    except Exception:  # noqa: BLE001
        return fallback


# Стили полосы перемотки: (заполнено, «бегунок» в конце заполненной части, пусто)
SEEK_STYLES = {
    "line": ("━", "●", "─"),
    "block": ("█", "", "░"),
    "dots": ("●", "", "·"),
    "thin": ("▬", "", "▭"),
}

# Кэш кадров винила: один оборот при шаге 6° — 60 кадров. Шаг 3° на слабом
# терминале означал вдвое больше перекодирований PNG/sixel за оборот.
DISC_STEP_DEGREES = 6.0
# Текстовый винил идёт с частотой до 6 FPS — 24 кадра на оборот ровно совпадают с шагом.
DISC_TEXT_STEP_DEGREES = 15.0
_TEXT_FRAME_CACHE = 60
# Готовые полоски винила: шаг 15° даёт ровно 24 кадра на оборот.
_STRIP_FRAME_CACHE = 24
_PNG_FRAME_CACHE = 60
_SIXEL_FRAME_CACHE = 60      # шаг 6° = 60 кадров: полный оборот должен целиком помещаться в кэш
_SIXEL_HEARTBEAT = 2.0       # как часто повторно слать sixel, если ничего не менялось (тост, всплывшее окно...)


def _cache_put(cache: dict, key, value, limit: int) -> None:
    if len(cache) >= limit:
        cache.pop(next(iter(cache)))
    cache[key] = value


class FlatButton(Button, can_focus=False):
    """Кнопка, не забирающая фокус: пробел/стрелки остаются у очереди и горячих клавиш."""


class SeekBar(Widget):
    """Полоса прогресса. Клик по ней перематывает трек."""

    DEFAULT_CSS = """
    SeekBar { height: 1; width: 1fr; }
    """

    class Seek(Message):
        """Пользователь кликнул по полосе: fraction — доля длительности (0..1)."""

        def __init__(self, fraction: float) -> None:
            super().__init__()
            self.fraction = fraction

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._pos = None
        self._dur = None

    def set_progress(self, position, duration) -> None:
        if (position, duration) != (self._pos, self._dur):
            self._pos, self._dur = position, duration
            self.refresh()

    def _colors(self) -> tuple[str, str]:
        hot = theme_color(self, "fipt-seek", theme_color(self, "primary", "#5ea1ff"))
        cold = theme_color(self, "foreground", "#a0a0a0")   # «пустая» часть — приглушённый текст
        return hot, cold

    def render(self) -> Text:
        width = self.size.width
        if width <= 0:
            return Text("")
        filled = bar_cells(width, self._pos, self._dur)
        full, head, empty = SEEK_STYLES.get(self._style(), SEEK_STYLES["line"])
        try:
            hot, cold = self._colors()
            text = Text(no_wrap=True, overflow="crop")
            text.append(full * max(0, filled - (1 if head else 0)), style=hot)
            if filled > 0 and head:
                text.append(head, style=hot)
            text.append(empty * (width - filled), style=f"dim {cold}")
            return text
        except Exception:  # noqa: BLE001  — сбой стиля не должен ронять всё приложение
            return Text(full * max(0, filled - 1) + (head if filled else "") + empty * (width - filled), no_wrap=True)

    def _style(self) -> str:
        try:
            return str(self.app.settings.get("seekbar", "line"))
        except Exception:  # noqa: BLE001
            return "line"

    def on_click(self, event: events.Click) -> None:
        if self._dur:
            self.post_message(self.Seek(click_fraction(event.x, self.size.width)))


class CoverArt(Widget, can_focus=False):
    """Обложка текущего трека: полублоки/ASCII/диск или растровая графика.

    Поддерживаются два растровых протокола: kitty и sixel (foot, wezterm, mlterm...).
    Картинка выводится escape-последовательностями поверх экрана, а в render()
    остаются пустые клетки-заполнители. Стиль `auto` сам выбирает лучший протокол.
    """

    DEFAULT_CSS = """
    CoverArt { width: 1fr; height: 1fr; }
    """

    # Растёт, когда любая обложка стёрла sixel-картинку пробелами: соседние виджеты могли пострадать
    # (стёртая область пересекается с их областью, например при открытии Zen) и должны перерисоваться.
    _epoch = 0

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._cover = None
        self._style = "halfblock"
        self._align = "center"
        self._cache_key = None
        self._text = Text("")
        self._render_size = (0, 0)
        self._render_align = None
        self._render_rotation = 0.0
        self._rotation = 0.0
        self._kitty_id = (id(self) & 0x7FFFFFFF) or 1
        self._proto = None                 # "kitty" | "sixel" | None
        self._proto_sig = None
        self._proto_box = None             # (x, y, cols, rows) последней картинки
        self._kitty_drawn = False
        self._frame_cache: dict[tuple, Text] = {}
        self._strip_cache: dict[tuple, list] = {}
        self._png_cache: dict[tuple, bytes] = {}
        self._sixel_cache: dict[tuple, bytes] = {}
        self._sixel_data = None            # последний показанный кадр (для sixel-рефреша)
        self._last_image_write = 0.0
        self._proto_failed: set[str] = set()
        self._proto_shape = None           # (cover.key, disc) картинки на экране: меняется форма — стираем старую
        self._sixel_prep = None            # sixel.Prepared: основа и палитра, общие для всех кадров винила
        self._sixel_prep_key = None
        self._sixel_side = 0
        self._sixel_grid = None            # (cols, rows) клеток, занятых sixel-картинкой
        self._png_aspect = None
        self._resend_boost = 0
        self._seen_epoch = 0

    def set_cover(self, cover, style: str = "halfblock", align: str = "center") -> None:
        key = (getattr(cover, "key", ""), style, align)
        if key != self._cache_key:
            self._cache_key = key
            self._cover = cover
            self._style = style
            self._align = align
            self._text = None
            self._frame_cache.clear()
            self._strip_cache.clear()
            self._png_cache.clear()
            self._sixel_cache.clear()
            self._sixel_prep = self._sixel_prep_key = None
            self._proto_sig = None
            self._proto_failed.clear()
            self.refresh(layout=True)
            self._schedule_image()

    def refresh_image(self) -> None:
        """Пересчитать растровую картинку (например, после смены раскладки)."""
        self._proto_sig = None
        self._schedule_image()

    def _is_disc(self) -> bool:
        return cover_mod.is_disc_style(self._style)

    def set_rotation(self, degrees: float) -> None:
        """Угол винила: текстовый стиль перерисовываем, растровый — заново отправляем."""
        text_disc = self._is_disc() and self._active_protocol() is None
        step = DISC_TEXT_STEP_DEGREES if text_disc else DISC_STEP_DEGREES
        degrees = round(degrees / step) * step
        degrees %= 360
        if degrees != self._rotation:
            self._rotation = degrees
            if self._is_disc():
                self._text = None
                self._proto_sig = None
                # Растровая картинка рисуется мимо Textual. Перерисовка клеток под ней на каждом кадре
                # стирала sixel (foot затирает картинку при записи в клетки) и мигала на каждом шаге.
                # Текстовому диску image-тик не нужен вовсе: лишний call_after_refresh на каждом кадре.
                if self._active_protocol() is None:
                    self.refresh()
                else:
                    self._schedule_image()

    def on_mount(self) -> None:
        self._schedule_image()
        # sixel не хранит картинку в отдельном слое — освежаем её нечасто.
        self.set_interval(0.3, self._tick_image)

    def on_resize(self, event) -> None:
        self._text = None
        self._proto_sig = None
        self.refresh()
        self._schedule_image()

    def on_unmount(self) -> None:
        self._clear_image()

    # ---- выбор протокола ----
    def _active_protocol(self) -> str | None:
        try:
            headless = bool(getattr(self.app, "is_headless", True))
        except Exception:  # noqa: BLE001 — виджет ещё не смонтирован
            headless = True
        if headless or self._cover is None or not getattr(self._cover, "has_image", False):
            return None
        style = self._style
        if style == "auto":
            for proto, available in (("kitty", kitty_mod.supported()),
                                     ("sixel", sixel_mod.supported())):
                if available and proto not in self._proto_failed:
                    return proto
            return None
        if style in ("kitty", "kitty_disc") and kitty_mod.supported() \
                and "kitty" not in self._proto_failed:
            return "kitty"
        if style in ("sixel", "sixel_disc") and sixel_mod.supported() \
                and "sixel" not in self._proto_failed:
            return "sixel"
        return None

    def _onscreen_region(self):
        """Где обложка реально видна, либо None.

        Картинка kitty/sixel рисуется поверх экрана в обход Textual, поэтому сама она не узнает,
        что её закрыли: окно настроек, библиотека, палитра команд, очередь вместо обложки.
        Рисуем только если наш экран сейчас верхний, а виджет попал в раскладку.
        """
        try:
            if self.screen is not self.app.screen:
                return None
            region = self.region          # у скрытого (display: none) виджета область пустая
        except Exception:  # noqa: BLE001 — виджет не смонтирован / приложение закрывается
            return None
        if region.width < 2 or region.height < 1:
            return None
        return region

    def _x_offset(self, width: int, cols: int) -> int:
        if self._align == "left":
            return 0
        if self._align == "right":
            return max(0, width - cols)
        return max(0, (width - cols) // 2)

    # ---- отрисовка ----
    def _schedule_image(self) -> None:
        try:
            self.call_after_refresh(self._draw_image)
        except Exception:  # noqa: BLE001 — виджет мог ещё не быть смонтирован
            pass

    def _emit(self, data: bytes) -> bool:
        """Отправить escape-последовательность в терминал.

        По возможности через writer-поток Textual: так картинка не может вклиниться в середину
        его кадра (оборванная DCS/APC портит вывод), а порядок записей сохраняется. Если драйвера
        нет или он не принимает такие данные — пишем напрямую в tty.
        """
        try:
            driver = getattr(self.app, "_driver", None)
            writer = getattr(driver, "write", None)
            if writer is not None and data.isascii():
                writer(data.decode("ascii"))
                return True
        except Exception:  # noqa: BLE001 — другая версия Textual: пишем сами
            pass
        return kitty_mod.write(data)

    def _screen_height(self) -> int | None:
        try:
            return int(self.app.size.height)
        except Exception:  # noqa: BLE001 — нет приложения (тесты) или оно закрывается
            return None

    def _sixel_geometry(self, region) -> tuple[int, int, int, int, int]:
        """(side_px, box_cols, box_rows, x, y) для sixel-картинки внутри области виджета.

        Размер считается от реальной клетки терминала. Квадрат вписывается в область и по центру
        (с учётом cover_align). Если картинка дошла бы до последней строки экрана, терминал после
        неё прокрутил бы экран, поэтому такую строку оставляем свободной.
        """
        width, height = region.width, region.height
        cell_w, cell_h = kitty_mod.cell_size()
        avail = height
        screen_h = self._screen_height()
        if screen_h and region.y + height >= screen_h and height > 1:
            avail = height - 1
        cols, rows = kitty_mod.fit_square(width, avail, cell_w, cell_h)
        cap = sixel_mod._DISC_PX if self._is_disc() else sixel_mod._MAX_PX
        side = sixel_mod.square_side(cols, rows, cell_w, cell_h, cap)
        box_cols, box_rows = sixel_mod.box_cells(side, cell_w, cell_h)
        box_cols, box_rows = min(box_cols, width), min(box_rows, avail)
        x = region.x + self._x_offset(width, box_cols)
        y = region.y + max(0, (avail - box_rows) // 2)
        return side, box_cols, box_rows, x, y

    def _draw_image(self) -> None:
        proto = self._active_protocol()
        if proto is None:
            self._clear_image()
            return
        region = self._onscreen_region()
        if region is None:
            self._clear_image()
            return
        width, height = region.width, region.height
        disc = self._is_disc()
        angle = self._rotation if disc else 0.0

        if proto == "kitty":
            cols, rows = kitty_mod.fit_widget(width, height)
            x = region.x + self._x_offset(width, cols)
            y = region.y + max(0, (height - rows) // 2)
            sig = (proto, self._cover.key, cols, rows, x, y, angle)
            if proto == self._proto and sig == self._proto_sig:
                return
            # Удаление уже есть в out ниже: отдельный delete давал бы миг пустого кадра.
            if self._proto != "kitty":
                self._clear_image(repaint=False)  # сразу рисуем новую — перерисовка экрана не нужна
            cell_w, cell_h = kitty_mod.cell_size()
            self._png_aspect = round((cols * cell_w) / max(1, rows * cell_h), 3)
            data = self._png_bytes()
            if data is None:
                self._fail_protocol("kitty")
                return
            out = (b"\x1b7" + kitty_mod.delete(self._kitty_id)
                   + kitty_mod.move_cursor(y + 1, x + 1)
                   + kitty_mod.transmit(data, cols, rows, self._kitty_id, z=0) + b"\x1b8")
            if not self._emit(out):
                self._fail_protocol("kitty")
                return
            self._proto = "kitty"
            self._proto_sig = sig
            self._proto_box = (x, y, cols, rows)
            self._kitty_drawn = True
            self._last_image_write = time.monotonic()
            return

        side, cols, rows, x, y = self._sixel_geometry(region)
        sig = (proto, self._cover.key, cols, rows, x, y, angle, side)
        if proto == self._proto and sig == self._proto_sig:
            return
        self._sixel_side = side
        data = self._sixel_bytes(cols, rows)
        if data is None:
            self._fail_protocol("sixel")
            return
        self._sixel_data = data               # последний показанный кадр: его повторяет _tick_image
        # Меняется только угол винила — рисуем новый кадр поверх старого без стирания: форма и место те же,
        # а пустой промежуточный кадр (пробелы, потом картинка) был видимым миганием на каждом шаге.
        shape = (self._cover.key, disc)
        same_spot = (self._proto == "sixel" and self._proto_box == (x, y, cols, rows)
                     and self._proto_shape == shape)
        if not same_spot:
            self._clear_image(repaint=False)
        if not self._emit(sixel_mod.place(x, y, data)):
            self._fail_protocol("sixel")
            return
        self._proto = "sixel"
        self._proto_sig = sig
        self._proto_box = (x, y, cols, rows)
        self._proto_shape = shape
        self._seen_epoch = CoverArt._epoch
        self._resend_boost = 0
        self._last_image_write = time.monotonic()
        if self._sixel_grid != (cols, rows):
            self._sixel_grid = (cols, rows)
            try:
                self.refresh()                # запасной текст под картинкой должен совпасть с её размером
            except Exception:  # noqa: BLE001 — виджет мог размонтироваться
                pass
            self._resend_boost = 2            # а перерисовка клеток сотрёт sixel — следующие тики пошлют её снова

    def _fail_protocol(self, proto: str) -> None:
        """Протокол не сработал — рисуем текстовый запасной вариант для этой обложки."""
        self._proto_failed.add(proto)
        self._proto = None
        self._proto_sig = None
        self._proto_box = None
        try:
            self.refresh()
        except Exception:  # noqa: BLE001 — виджет мог размонтироваться
            pass

    def _png_bytes(self):
        """PNG для kitty; кадры винила кэшируются — перекодируем только первый оборот."""
        angle = self._rotation if self._is_disc() else 0.0
        aspect = self._png_aspect
        key = (self._cover.key, self._is_disc(), angle, aspect)
        data = self._png_cache.get(key)
        if data is None:
            data = kitty_mod.encode_png(
                self._cover.image,
                max_px=kitty_mod._DISC_PNG_PX if self._is_disc() else kitty_mod._MAX_PNG_PX,
                disc=self._is_disc(), rotation=angle, aspect=aspect)
            _cache_put(self._png_cache, key, data, _PNG_FRAME_CACHE)
        return data

    def _sixel_bytes(self, cols: int, rows: int):
        """sixel-кадр; винил кэшируется по углу, а основа с палитрой готовится один раз на обложку."""
        disc = self._is_disc()
        angle = self._rotation if disc else 0.0
        side = self._sixel_side or sixel_mod.square_side(cols, rows)
        key = (self._cover.key, side, disc, angle)
        data = self._sixel_cache.get(key)
        if data is None:
            prep_key = (self._cover.key, side, disc)
            if self._sixel_prep is None or self._sixel_prep_key != prep_key:
                self._sixel_prep = sixel_mod.prepare(
                    self._cover.image, side, side,
                    colors=sixel_mod._DISC_COLORS if disc else sixel_mod._DEFAULT_COLORS, disc=disc)
                self._sixel_prep_key = prep_key
            data = sixel_mod.encode_prepared(self._sixel_prep, angle)
            if data is not None:
                _cache_put(self._sixel_cache, key, data, _SIXEL_FRAME_CACHE)
        self._sixel_data = data
        return data

    def _tick_image(self) -> None:
        """Раз в 0.3 с: прячет картинку, если её закрыли, и возвращает, когда обложка снова видна.

        У sixel картинка не хранится отдельным слоем: запись в клетки её стирает. Поэтому её повторяют, но не
        вслепую каждые 0.3 с (десятки КБ в секунду зря): сразу после того, как другая обложка что-то стёрла,
        и редко — на случай тоста или окна, закрывших область.
        """
        self._draw_image()                    # сам решает: нарисовать / убрать / ничего не менять
        if self._proto != "sixel" or not self._sixel_data or not self._proto_box:
            return
        now = time.monotonic()
        idle = now - self._last_image_write
        if idle < 0.25:
            return                            # кадр винила только что записан — не шлём его второй раз
        if self._seen_epoch != CoverArt._epoch:
            self._seen_epoch = CoverArt._epoch
            self._resend_boost = 2            # Textual перерисует клетки не мгновенно — повторим дважды
        if self._resend_boost > 0:
            self._resend_boost -= 1
        elif idle < _SIXEL_HEARTBEAT:
            return
        x, y, _cols, _rows = self._proto_box
        if self._emit(sixel_mod.place(x, y, self._sixel_data)):
            self._last_image_write = now

    def _clear_image(self, repaint: bool = True) -> None:
        if self._proto == "kitty" and self._kitty_drawn:
            self._emit(kitty_mod.delete(self._kitty_id, free=True))
            self._kitty_drawn = False
        elif self._proto == "sixel" and self._proto_box:
            x, y, cols, rows = self._proto_box
            self._emit(sixel_mod.clear(x, y, cols, rows))
            CoverArt._epoch += 1              # стёртая область могла задеть чужую картинку (Zen поверх главного экрана)
            if repaint:
                try:
                    self.app.screen.refresh()   # пробелы затёрли и то, что нарисовал Textual: перерисовать экран
                except Exception:  # noqa: BLE001
                    pass
        self._proto = None
        self._proto_sig = None
        self._proto_box = None
        self._proto_shape = None
        self._sixel_grid = None

    def _text_style(self) -> str | None:
        """Стиль для быстрого текстового пути или None, если он не применим."""
        if self._cover is None or self._style == "off":
            return None
        if getattr(self._cover, "source", "") == "none":
            return None
        style = self._style
        if style in ("kitty", "sixel", "auto"):
            style = "halfblock"
        elif style in ("kitty_disc", "sixel_disc"):
            style = "disc"
        return style

    def text_strips(self) -> list | None:
        """Готовые `Strip` для вращающегося текстового винила.

        Обычный путь Textual каждый кадр заново разбирает Rich-текст в Content и
        режет его на спраны: для винила это ~4 мс на кадр, тогда как сами пиксели
        считаются за ~1 мс. Здесь строки собираются один раз на угол и отдаются
        компоновщику как есть.
        """
        if _Strip is None or _Segment is None:
            return None
        width, height = self.size.width, self.size.height
        if width < 2 or height < 1:
            return None
        style = self._text_style()
        if style not in ("disc", "ascii_disc"):
            return None                    # статичные стили Textual и так кэширует
        key = (getattr(self._cover, "key", ""), style, width, height, self._align, self._rotation)
        strips = self._strip_cache.get(key)
        if strips is not None:
            return strips                  # render_line зовётся на каждую строку — без зонда протокола
        if self._active_protocol() is not None:
            return None                    # растровая картинка рисуется мимо Textual
        grid = kitty_mod.fit_widget(width, height)
        rows = cover_mod.render_rows(self._cover, width, height, style, self._align,
                                     self._rotation, grid=grid)
        if not rows:
            return None
        try:
            pad_style = self.visual_style.rich_style
        except Exception:  # noqa: BLE001
            pad_style = None
        combined: dict[int, object] = {}
        strips = []
        for row in rows:
            segments = []
            used = 0
            for text_part, run_style in row:
                if not text_part:
                    continue
                if run_style is None:
                    run_style = pad_style
                elif pad_style is not None:
                    # Фон виджета должен быть под каждым куском — иначе Textual
                    # не подставит его сам, как делал на обычном пути.
                    cached = combined.get(id(run_style))
                    if cached is None:
                        cached = pad_style + run_style
                        combined[id(run_style)] = cached
                    run_style = cached
                segments.append(_Segment(text_part, run_style))
                used += len(text_part)
            if used < width:                   # строки короче области — добить фоном
                segments.append(_Segment(" " * (width - used), pad_style))
            strips.append(_Strip(segments, width))
        _cache_put(self._strip_cache, key, strips, _STRIP_FRAME_CACHE)
        return strips

    def render_line(self, y: int):
        """Строка обложки: для винила — заранее собранная полоска."""
        strips = self.text_strips()
        if strips is not None:
            if 0 <= y < len(strips):
                return strips[y]
            try:
                return _Strip.blank(self.size.width, self.visual_style.rich_style)
            except Exception:  # noqa: BLE001 — виджет без стилей: пустая полоска
                return _Strip.blank(self.size.width)
        return super().render_line(y)

    def render(self) -> Text:
        width, height = self.size.width, self.size.height
        if self._cover is None or width < 2 or height < 1 or self._style == "off":
            return Text("")
        if getattr(self._cover, "source", "") == "none":
            return Text("")          # нет трека/обложка выключена — не рисуем процедурную заглушку
        protocol = self._active_protocol()
        if protocol == "kitty":
            # kitty рисует картинку отдельным слоем, текст под ней не нужен
            return Text("")
        grid = kitty_mod.fit_widget(width, height)
        if protocol == "sixel" and self._sixel_grid:
            # Запасной текст под sixel: чуть меньше картинки (на клетку по краям), чтобы из-под неё не торчала кайма.
            grid = (max(2, self._sixel_grid[0] - 2), max(1, self._sixel_grid[1] - 1))
        style = self._style
        if style in ("kitty", "sixel", "auto"):
            style = "halfblock"
        elif style in ("kitty_disc", "sixel_disc"):
            style = "disc"      # протокол недоступен/failed — показываем винил полублоками
        if self._is_disc():
            key = (self._cover.key, style, width, height, self._align, self._rotation)
            cached = self._frame_cache.get(key)
            if cached is None:
                cached = cover_mod.render(self._cover, width, height, style, self._align,
                                          self._rotation, grid=grid)
                _cache_put(self._frame_cache, key, cached, _TEXT_FRAME_CACHE)
            return cached
        if (self._text is None or self._render_size != (width, height)
                or self._render_align != self._align or self._render_rotation != self._rotation):
            self._text = cover_mod.render(self._cover, width, height, style, self._align,
                                          self._rotation, grid=grid)
            self._render_size = (width, height)
            self._render_align = self._align
            self._render_rotation = self._rotation
        return self._text


class IconButton(Widget, can_focus=False):
    """Кнопка-иконка (Брайль-графика или символ). Клик -> IconButton.Pressed(action).

    state: 'normal' — обычная, 'active' — выделена цветом темы (режим включён), 'dim' — приглушена.
    """

    DEFAULT_CSS = """
    IconButton { width: 1fr; height: auto; min-height: 3; content-align: center middle; }
    IconButton:hover { background: $boost; }
    """

    class Pressed(Message):
        def __init__(self, action: str) -> None:
            super().__init__()
            self.action = action

    def __init__(self, action: str, **kwargs) -> None:
        super().__init__(**kwargs)
        self.action = action
        self._lines: tuple[str, ...] = ()
        self._state = "normal"

    def set_icon(self, lines, state: str = "normal") -> None:
        lines = tuple(lines)
        if (lines, state) != (self._lines, self._state):
            self._lines, self._state = lines, state
            self.refresh(layout=True)

    def render(self) -> Text:
        if self._state == "active":
            style = theme_color(self, "fipt-active", theme_color(self, "primary", "#5ea1ff"))
        elif self._state == "dim":
            style = "dim " + theme_color(self, "foreground", "#a0a0a0")
        else:
            style = theme_color(self, "foreground", "#d0d0d0")
        return Text("\n".join(self._lines), style=style, justify="center", no_wrap=True)

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(self.Pressed(self.action))
