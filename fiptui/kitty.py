"""Вывод картинок через протокол kitty (и совместимые терминалы: ghostty, wezterm).

Протокол описан здесь: https://sw.kovidgoyal.net/kitty/graphics-protocol/

fipt уже умеет играть видео через `--vo=kitty`; этот модуль даёт ту же технологию
для обложек прямо в TUI. Картинка передаётся в PNG, масштабируется под клетки
терминала и «прибивается» к экрану (C=1), поэтому перерисовка Textual её не стирает.
Если терминал не поддерживает протокол, вызывающий код откатывается на полублоки.
"""
from __future__ import annotations

import base64
import os
import select
import struct
import sys
import time
from io import BytesIO

_ESC = b"\x1b_G"
_END = b"\x1b\\"
_MAX_PNG_PX = 768
_DISC_PNG_PX = 192     # 320 px стоило ~45 мс на кадр даже на i5 — винил крутится часто
_CHUNK = 4096          # кратно 4 — требование base64 в протоколе kitty


def supported(environ: dict | None = None) -> bool:
    """Похоже ли, что терминал понимает протокол kitty.

    `FIPT_KITTY=1/0` принудительно включает/выключает. Внутри tmux и screen kitty-графика не доходит
    до терминала, хотя `KITTY_WINDOW_ID` и наследуется, — там обложка пропадала совсем.
    """
    env = os.environ if environ is None else environ
    flag = str(env.get("FIPT_KITTY") or "").lower()
    if flag in ("1", "yes", "true", "on"):
        return True
    if flag in ("0", "no", "false", "off"):
        return False
    if env.get("TMUX") or env.get("STY"):
        return False
    if env.get("KITTY_WINDOW_ID"):
        return True
    term = str(env.get("TERM") or "").lower()
    if "kitty" in term or "ghostty" in term or "wezterm" in term:
        return True
    program = str(env.get("TERM_PROGRAM") or "").lower()
    if program in ("kitty", "ghostty", "wezterm"):
        return True
    # iTerm2 использует собственный протокол, а не kitty.
    return str(env.get("LC_TERMINAL") or "").lower() == "kitty"


def cell_size(environ: dict | None = None) -> tuple[int, int]:
    """Размер клетки терминала в пикселях.

    Foot и kitty сообщают его через TIOCGWINSZ (ws_xpixel/ws_ypixel), но не всегда.
    Переменные FIPT_CELL_W / FIPT_CELL_H позволяют задать его вручную, иначе
    остаётся классическая оценка 8x16.
    """
    env = os.environ if environ is None else environ
    try:
        w = int(env.get("FIPT_CELL_W") or 0)
        h = int(env.get("FIPT_CELL_H") or 0)
        if w > 0 and h > 0:
            return w, h
    except (TypeError, ValueError):
        pass
    try:
        import fcntl
        import termios
        stream = sys.__stdout__
        if stream is not None and stream.isatty():
            packed = struct.pack("HHHH", 0, 0, 0, 0)
            _rows, _cols, xp, yp = struct.unpack("HHHH", fcntl.ioctl(stream.fileno(), termios.TIOCGWINSZ, packed))
            if xp > 0 and yp > 0 and _cols > 0 and _rows > 0:
                return max(1, xp // _cols), max(1, yp // _rows)
    except Exception:  # noqa: BLE001 — терминал/платформа могут не поддерживать ioctl
        pass
    return 8, 16


def fit_square(width: int, height: int, cell_w: int = 8, cell_h: int = 16) -> tuple[int, int]:
    """Квадрат, вписанный в область клеток с учётом реальной формы клетки."""
    width, height = max(1, int(width)), max(1, int(height))
    ratio = max(1, int(cell_h)) / max(1, int(cell_w))
    cols = min(width, int(height * ratio))
    rows = max(1, int(round(cols / ratio)))
    if rows > height:
        rows = height
        cols = min(width, int(rows * ratio))
    return max(1, cols), max(1, rows)


def fit_widget(width: int, height: int) -> tuple[int, int]:
    """fit_square с размером клетки из терминала."""
    return fit_square(width, height, *cell_size())


def _seq(params: str, payload: bytes = b"") -> bytes:
    return _ESC + params.encode("ascii") + b";" + payload + _END


def move_cursor(row: int, col: int) -> bytes:
    """Перевести курсор в клетку (1-based), не меняя ничего больше."""
    return f"\x1b[{max(1, int(row))};{max(1, int(col))}H".encode("ascii")


def transmit(data: bytes, cols: int, rows: int, image_id: int, z: int = 0) -> bytes:
    """Передать PNG и показать его в cols x rows клеток в текущей позиции курсора."""
    if not data or cols < 1 or rows < 1:
        return b""
    image_id = max(1, int(image_id) & 0x7FFFFFFF)
    payload = base64.standard_b64encode(data)
    parts = [payload[i:i + _CHUNK] for i in range(0, len(payload), _CHUNK)] or [b""]
    out = bytearray()
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        if index == 0:
            params = (f"a=T,f=100,i={image_id},c={int(cols)},r={int(rows)},"
                      f"z={int(z)},C=1,q=2")
            if not last:
                params += ",m=1"
        else:
            params = "" if last else "m=1"
        out += _seq(params, part)
    return bytes(out)


def delete(image_id: int, free: bool = False) -> bytes:
    """Удалить ранее показанную картинку по id (тихо, без ответа терминала).

    free=True (`d=I`) заодно освобождает данные картинки в терминале; для замены кадра на лету
    достаточно обычного удаления — следующий transmit с тем же id всё равно перезапишет данные.
    """
    image_id = max(1, int(image_id) & 0x7FFFFFFF)
    return _seq(f"a=d,d={'I' if free else 'i'},i={image_id},q=2")


def encode_png(image, max_px: int = _MAX_PNG_PX, disc: bool = False,
               rotation: float = 0.0, aspect: float | None = None) -> bytes | None:
    """Центральный квадрат PIL-картинки -> PNG (не больше max_px по стороне).

    disc=True превращает квадрат в винил с прозрачным фоном и отверстием;
    rotation — угол в градусах (используется только для диска).
    aspect — отношение ширины к высоте области в пикселях (cols*cell_w / rows*cell_h). Клетки целые,
    поэтому область почти никогда не квадратная, а kitty растягивает PNG на всю область: диск
    превращался в эллипс. Если aspect задан, квадрат кладётся по центру прозрачного холста
    той же пропорции, и растягивать нечего.
    """
    try:
        from PIL import Image, ImageDraw  # type: ignore
    except ImportError:
        return None
    if image is None:
        return None
    try:
        width, height = image.size
        side = min(width, height)
        if side <= 0:
            return None
        left, top = (width - side) // 2, (height - side) // 2
        cropped = image.crop((left, top, left + side, top + side))
        px = max(32, min(int(max_px), side))
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1)
        resized = cropped.resize((px, px), resample)
        if disc:
            if rotation:
                bicubic = getattr(getattr(Image, "Resampling", Image), "BICUBIC", 3)
                resized = resized.rotate(float(rotation), resample=bicubic, expand=False)
            mask = Image.new("L", (px, px), 0)
            draw = ImageDraw.Draw(mask)
            draw.ellipse((0, 0, px - 1, px - 1), fill=255)
            hole = max(2, px // 16)
            draw.ellipse((px // 2 - hole, px // 2 - hole, px // 2 + hole, px // 2 + hole), fill=0)
            resized = resized.convert("RGBA")
            resized.putalpha(mask)
        if aspect and abs(float(aspect) - 1.0) > 0.01:
            canvas_w, canvas_h = (int(round(px * aspect)), px) if aspect > 1 else (px, int(round(px / aspect)))
            canvas = Image.new("RGBA", (max(1, canvas_w), max(1, canvas_h)), (0, 0, 0, 0))
            canvas.paste(resized.convert("RGBA"), ((canvas_w - px) // 2, (canvas_h - px) // 2))
            resized = canvas
        buffer = BytesIO()
        # Винил кодируется на лету каждый кадр — быстрое сжатие важнее размера; обложку жмём один раз.
        if disc:
            resized.save(buffer, format="PNG", compress_level=1)
        else:
            resized.save(buffer, format="PNG", optimize=True)
        return buffer.getvalue()
    except Exception:  # noqa: BLE001 — битая картинка не должна ронять плеер
        return None


def write(data: bytes, timeout: float = 5.0) -> bool:
    """Записать escape-последовательность прямо в терминал (в обход Textual).

    Textual переводит tty в неблокирующий режим, и os.write() большого sixel/PNG пишет только часть
    данных или бросает BlockingIOError. Оборванная DCS/APC-последовательность оставляет терминал
    «глотать» весь дальнейший вывод, поэтому дописываем до конца, ожидая готовности терминала.
    """
    if not data:
        return False
    try:
        stream = sys.__stdout__
        if stream is None or not stream.isatty():
            return False
        fd = stream.fileno()
        view = memoryview(data)
        sent = 0
        deadline = time.monotonic() + timeout
        while sent < len(view):
            try:
                sent += os.write(fd, view[sent:])
            except (BlockingIOError, InterruptedError):
                if time.monotonic() > deadline:
                    return False
                select.select([], [fd], [], 0.05)
        return True
    except (OSError, ValueError, AttributeError):
        return False
