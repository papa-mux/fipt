"""Вывод картинок по протоколу sixel (foot, wezterm, mlterm, contour, xterm...).

Sixel — старый растровый протокол: картинка квантуется в палитру и передаётся
последовательностями `ESC P q ... ESC \\`. Его понимают foot, wezterm, mlterm,
contour, mintty и xterm, собранный с sixel. В отличие от kitty, у sixel нет
идентификаторов картинок, поэтому «стереть» её можно только перерисовав область
пробелами (этим занимается `clear`).
"""
from __future__ import annotations

import os
import re

from . import kitty as _kitty

# У sixel нет масштабирования на стороне терминала: пиксель картинки — это пиксель экрана.
# Поэтому лимиты — не «качество», а потолок физического размера. Ниже потолка картинка занимает
# область целиком, выше — рисуется потолком по центру. (192 px для винила давали кружок в углу
# области: у kitty терминал растягивает PNG сам, у sixel — нет.)
_MAX_PX = 800
_DISC_PX = 400         # кадр винила ~30 мс на i5; основа и палитра готовятся один раз (prepare)
_DEFAULT_COLORS = 64
_DISC_COLORS = 16


def supported(environ: dict | None = None) -> bool:
    """Похоже ли, что терминал понимает sixel."""
    env = os.environ if environ is None else environ
    flag = str(env.get("FIPT_SIXEL") or "").lower()
    if flag in ("1", "yes", "true", "on"):
        return True
    if flag in ("0", "no", "false", "off"):
        return False
    term = str(env.get("TERM") or "").lower()
    program = str(env.get("TERM_PROGRAM") or "").lower()
    if "foot" in term or "foot" in program:
        return True
    if "sixel" in term or "mlterm" in term or "yaft" in term or "contour" in term:
        return True
    if program in ("wezterm", "mlterm", "contour", "mintty", "rio"):
        return True
    if env.get("MLTERM") or env.get("KONSOLE_VERSION"):
        return True
    return False


def target_pixels(cols: int, rows: int, cell_w: int | None = None, cell_h: int | None = None,
                  max_px: int = _MAX_PX) -> tuple[int, int]:
    """Размер картинки в пикселях под область клеток (с ограничением сверху)."""
    if cell_w is None or cell_h is None:
        detected_w, detected_h = _kitty.cell_size()
        cell_w = detected_w if cell_w is None else cell_w
        cell_h = detected_h if cell_h is None else cell_h
    width = max(1, int(cols)) * max(1, int(cell_w))
    height = max(1, int(rows)) * max(1, int(cell_h))
    scale = min(1.0, float(max_px) / max(width, height, 1))
    return max(8, int(width * scale)), max(8, int(height * scale))


_RUN = re.compile(rb"(.)\1*", re.S)
_MASKS: dict[int, bytes] = {}
_TRANSPARENT = 255     # индекс «не печатать»; палитра ограничена 255 цветами


def square_side(cols: int, rows: int, cell_w: int | None = None, cell_h: int | None = None,
                max_px: int = _MAX_PX) -> int:
    """Сторона квадратной картинки (px), вписанной в cols x rows клеток."""
    width, height = target_pixels(cols, rows, cell_w, cell_h, max_px)
    return max(8, min(width, height))


def box_cells(side: int, cell_w: int | None = None, cell_h: int | None = None) -> tuple[int, int]:
    """Сколько клеток реально занимает квадрат side x side px (для центрирования и стирания)."""
    if cell_w is None or cell_h is None:
        detected_w, detected_h = _kitty.cell_size()
        cell_w = detected_w if cell_w is None else cell_w
        cell_h = detected_h if cell_h is None else cell_h
    cell_w, cell_h = max(1, int(cell_w)), max(1, int(cell_h))
    side = max(1, int(side))
    return max(1, -(-side // cell_w)), max(1, -(-side // cell_h))


def place(x: int, y: int, data: bytes) -> bytes:
    """Показать sixel в клетке (x, y) (0-based) и вернуть курсор на место."""
    return b"\x1b7" + _kitty.move_cursor(y + 1, x + 1) + data + b"\x1b8"


def _mask_table(color: int) -> bytes:
    table = _MASKS.get(color)
    if table is None:
        table = bytearray(256)
        table[color] = 1
        table = _MASKS[color] = bytes(table)
    return table


def _rle(values: bytes | bytearray) -> bytes:
    """Кодирует строку sixel-битов с повторами `!N<символ>`; хвостовые нули отбрасывает."""
    values = bytes(values).rstrip(b"\0")
    out = bytearray()
    for match in _RUN.finditer(values):
        count = match.end() - match.start()
        char = 63 + match.group(1)[0]
        if count >= 4:
            out += b"!" + str(count).encode("ascii") + bytes((char,))
        else:
            out += bytes((char,)) * count
    return bytes(out)


def _encode_bands(data: bytes, width: int, height: int) -> list[bytes]:
    """Индексы палитры (255 = прозрачно) -> строки sixel по полосам по 6 строк.

    Вместо цикла по пикселям: на каждый цвет полосы строится маска через bytes.translate,
    а 6 строк склеиваются одним целым числом (в байте максимум 63 — перенос между байтами невозможен).
    """
    rows = [data[y * width:(y + 1) * width] for y in range(height)]
    bands: list[bytes] = []
    for top in range(0, height, 6):
        band_rows = rows[top:top + 6]
        colors: set[int] = set()
        for row in band_rows:
            colors.update(row)
        colors.discard(_TRANSPARENT)
        parts = bytearray()
        for color in sorted(colors):
            table = _mask_table(color)
            acc = 0
            for dy, row in enumerate(band_rows):
                acc += int.from_bytes(row.translate(table), "big") * (1 << dy)
            line = _rle(acc.to_bytes(width, "big"))
            if line:
                parts += b"#" + str(color).encode("ascii") + line + b"$"
        if parts.endswith(b"$"):
            parts = parts[:-1]          # перевод строки `-` (или конец картинки) сам сбросит каретку
        bands.append(bytes(parts))
    return bands


class Prepared:
    """Обложка, уже обрезанная, уменьшенная и с готовой палитрой.

    Для винила это главное ускорение: обрезка/ресайз с 1024 px и подбор палитры делаются один раз,
    а каждый кадр вращения только поворачивается и переводится в ту же палитру. Заодно цвета
    не «плывут» от кадра к кадру, как при отдельной квантизации каждого кадра.
    """

    __slots__ = ("img", "pal", "width", "height", "disc", "mask")

    def __init__(self, img, pal, width: int, height: int, disc: bool, mask) -> None:
        self.img, self.pal, self.width, self.height, self.disc, self.mask = img, pal, width, height, disc, mask


def prepare(image, width: int, height: int, colors: int = _DEFAULT_COLORS,
            disc: bool = False) -> Prepared | None:
    """PIL-картинка -> Prepared (None, если Pillow нет или картинка битая)."""
    try:
        from PIL import Image, ImageDraw  # type: ignore
    except ImportError:
        return None
    if image is None:
        return None
    try:
        resampling = getattr(Image, "Resampling", Image)
        img = image.convert("RGB")
        w0, h0 = img.size
        width, height = max(1, int(width)), max(1, int(height))
        if min(w0, h0) <= 0:
            return None
        # Обрезаем центр под пропорции целевой области: никакого растягивания (диск не становится эллипсом).
        target = 1.0 if disc else width / height
        if w0 / h0 > target:
            crop_w, crop_h = max(1, int(round(h0 * target))), h0
        else:
            crop_w, crop_h = w0, max(1, int(round(w0 / target)))
        left, top = (w0 - crop_w) // 2, (h0 - crop_h) // 2
        img = img.crop((left, top, left + crop_w, top + crop_h)).resize(
            (width, height), getattr(resampling, "LANCZOS", 1))
        mask = None
        sample = img
        if disc:
            mask = Image.new("L", (width, height), 0)
            draw = ImageDraw.Draw(mask)
            draw.ellipse((0, 0, width - 1, height - 1), fill=255)
            hole = max(2, min(width, height) // 16)
            cx, cy = width // 2, height // 2
            draw.ellipse((cx - hole, cy - hole, cx + hole, cy + hole), fill=0)
            # Углы квадрата лежат вне круга — не тратим на них цвета палитры из 16.
            average = img.resize((1, 1), getattr(resampling, "BOX", 4)).getpixel((0, 0))
            sample = Image.composite(img, Image.new("RGB", (width, height), average), mask.point(lambda v: 255 if v else 0))
        method = getattr(getattr(Image, "Quantize", Image), "MEDIANCUT", 0)
        pal = sample.quantize(colors=max(2, min(_TRANSPARENT, int(colors))), method=method)
        return Prepared(img, pal, width, height, disc, mask)
    except Exception:  # noqa: BLE001 — битая картинка не должна ронять плеер
        return None


def encode_prepared(prep: Prepared | None, rotation: float = 0.0) -> bytes | None:
    """Prepared (+ угол для винила) -> sixel-последовательность."""
    if prep is None:
        return None
    try:
        from PIL import Image  # type: ignore
        img = prep.img
        if prep.disc and rotation:
            resampling = getattr(Image, "Resampling", Image)
            img = img.rotate(float(rotation), resample=getattr(resampling, "BICUBIC", 3), expand=False,
                             fillcolor=prep.pal.convert("RGB").getpixel((0, 0)))
        dither = getattr(getattr(Image, "Dither", Image), "NONE", 0)
        quantized = img.quantize(palette=prep.pal, dither=dither)
        palette = prep.pal.getpalette() or []
        if prep.mask is not None:
            # Вне круга и в отверстии не печатаем ничего (см. заголовок P2=1 ниже).
            quantized.paste(_TRANSPARENT, mask=prep.mask.point(lambda v: 255 if v == 0 else 0))
        width, height = prep.width, prep.height
        data = quantized.tobytes()
        used = sorted(set(data) - {_TRANSPARENT})

        out = bytearray(b"\x1bP0;1;q")          # P2=1: пиксели без цвета прозрачны, а не залиты чёрным
        out += f'"1;1;{width};{height}'.encode("ascii")
        for index in used:
            base = index * 3
            if base + 2 < len(palette):
                r, g, b = palette[base], palette[base + 1], palette[base + 2]
            else:
                r = g = b = 0
            out += f"#{index};2;{round(r * 100 / 255)};{round(g * 100 / 255)};{round(b * 100 / 255)}".encode("ascii")
        out += b"-".join(_encode_bands(data, width, height))   # `-` только между полосами: лишний в конце мог прокрутить экран
        out += b"\x1b\\"
        return bytes(out)
    except Exception:  # noqa: BLE001
        return None


def encode(image, width: int, height: int, colors: int = _DEFAULT_COLORS,
           disc: bool = False, rotation: float = 0.0,
           background: tuple[int, int, int] = (0, 0, 0)) -> bytes | None:
    """PIL-картинка -> sixel-последовательность одним вызовом.

    disc=True рисует винил: пиксели вне круга и в отверстии не печатаются вовсе, поэтому вместо
    чёрного квадрата виден фон терминала. `background` оставлен для совместимости и не нужен.
    Для вращения используйте prepare() один раз и encode_prepared() на каждый кадр.
    """
    return encode_prepared(prepare(image, width, height, colors, disc), rotation)


def clear(x: int, y: int, cols: int, rows: int) -> bytes:
    """Записать пробелы поверх области, чтобы убрать старую sixel-картинку."""
    cols, rows = max(1, int(cols)), max(1, int(rows))
    line = (" " * cols).encode("ascii")
    out = bytearray(b"\x1b7\x1b[0m")
    for row in range(rows):
        out += _kitty.move_cursor(y + row + 1, x + 1) + line
    out += b"\x1b8"
    return bytes(out)
