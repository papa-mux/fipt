"""Обложки: встроенные в теги, файлы рядом с треком и процедурный запасной вариант.

Картинки декодируются через необязательный Pillow. Если его нет, остаётся процедурная
обложка (цветной градиент по хэшу пути) — она рисуется без внешних зависимостей.
"""
from __future__ import annotations

import base64
import colorsys
import hashlib
import io
import math
import os
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from urllib.parse import quote

from rich.style import Style
from rich.text import Text

from .media import is_url

# Имена файлов обложек рядом с треком (без учёта регистра).
COVER_NAMES = (
    "cover.jpg", "cover.jpeg", "cover.png", "cover.webp", "cover.bmp",
    "folder.jpg", "folder.jpeg", "folder.png", "folder.webp", "folder.bmp",
    "front.jpg", "front.jpeg", "front.png", "front.webp",
    "album.jpg", "album.jpeg", "album.png", "album.webp",
    "artwork.jpg", "artwork.jpeg", "artwork.png", "artwork.webp",
)
_COVER_SET = frozenset(COVER_NAMES)

# Не тянем в память гигантские обложки и не читаем теги огромных файлов.
_MAX_IMAGE_BYTES = 24 * 1024 * 1024
_MAX_TAG_BYTES = 2 * 1024 ** 3
# Сторона декодированной обложки. Больше терминалу не нужно (kitty и так режет до 768 px), а в кэше
# лежат готовые RGB-картинки: 3000x3000 px — это 27 МБ на одну обложку.
_MAX_IMAGE_SIDE = 1024
_CACHE_SIZE = 16

ASCII_RAMP = " .:-=+*#%@"

# Стили обложки: у каждого «режима» есть обычная картинка и виниловый диск.
DISC_STYLES = frozenset({"disc", "ascii_disc", "kitty_disc", "sixel_disc"})
ASCII_STYLES = frozenset({"ascii", "ascii_disc"})
RASTER_DISC_STYLES = frozenset({"kitty_disc", "sixel_disc"})


def is_disc_style(style: str) -> bool:
    """Нужен ли круглый винил (полублоки, ASCII или растр)."""
    return style in DISC_STYLES


# Производные от обложки: файл для MPRIS и акцентный цвет. Ключ — cover.key (путь + mtime + источник).
_ART_CACHE: dict[str, str] = {}
_ACCENT_CACHE: dict[str, str | None] = {}
_DERIVED_CACHE_SIZE = 8


@dataclass(frozen=True)
class Cover:
    """Готовая обложка. image — PIL.Image (RGB) либо None для процедурной."""

    key: str
    source: str
    image: Any = None
    seed: int = 0

    @property
    def has_image(self) -> bool:
        return self.image is not None


def _pillow():
    try:
        from PIL import Image  # type: ignore
        return Image
    except ImportError:
        return None


def available() -> bool:
    """Можно ли декодировать настоящие картинки (нужен Pillow)."""
    return _pillow() is not None


def seed_for(path: str) -> int:
    """Стабильный «цвет» процедурной обложки для пути/названия."""
    return int(hashlib.sha1((path or "fipt").encode("utf-8", "replace")).hexdigest()[:8], 16)


def _decode_image(data: bytes):
    Image = _pillow()
    if Image is None or not data or len(data) > _MAX_IMAGE_BYTES:
        return None
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.draft("RGB", (_MAX_IMAGE_SIDE, _MAX_IMAGE_SIDE))   # JPEG: сразу декодируем уменьшенной
            rgb = img.convert("RGB")
        rgb.thumbnail((_MAX_IMAGE_SIDE, _MAX_IMAGE_SIDE))
        return rgb
    except Exception:  # noqa: BLE001 — битая/неподдерживаемая картинка не должна ломать плеер
        return None


def _as_list(value) -> list:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _picture_from_value(value) -> bytes | None:
    """APIC / MP4Cover / FLAC Picture / base64-строка -> байты картинки."""
    data = getattr(value, "data", None)
    if data:
        return bytes(data)
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, str):
        try:
            return base64.b64decode(value, validate=False)
        except Exception:  # noqa: BLE001
            return None
    return None


def _embedded_bytes(path: str) -> bytes | None:
    """Картинка из тегов файла. mutagen — необязательная зависимость."""
    try:
        import mutagen  # type: ignore
    except ImportError:
        return None
    try:
        if os.path.getsize(path) > _MAX_TAG_BYTES:
            return None
        audio = mutagen.File(path)
    except Exception:  # noqa: BLE001 — битые теги/неподдерживаемый контейнер
        audio = None
    if audio is None:
        # Иногда аудиокадры битые, а ID3-теги с обложкой читаются нормально.
        try:
            from mutagen.id3 import ID3  # type: ignore
            tags = ID3(path)
            for picture in tags.getall("APIC"):
                data = _picture_from_value(picture)
                if data:
                    return data
        except Exception:  # noqa: BLE001
            pass
        return None

    # FLAC и некоторые другие контейнеры отдают готовые Picture.
    for picture in _as_list(getattr(audio, "pictures", None)):
        data = _picture_from_value(picture)
        if data:
            return data

    tags = getattr(audio, "tags", None)
    if tags is None:
        return None

    # ID3: APIC (иногда несколько — берём первую).
    try:
        for picture in tags.getall("APIC"):
            data = _picture_from_value(picture)
            if data:
                return data
    except Exception:  # noqa: BLE001
        pass

    # MP4 (covr), Vorbis/Opus (metadata_block_picture), прочие ключи.
    for key in ("covr", "COVR", "APIC:", "metadata_block_picture", "METADATA_BLOCK_PICTURE"):
        try:
            values = tags.get(key)
        except Exception:  # noqa: BLE001
            continue
        for value in _as_list(values):
            if key.lower() == "metadata_block_picture":
                raw = value.encode("utf-8", "replace") if isinstance(value, str) else value
                try:
                    from mutagen.flac import Picture  # type: ignore
                    data = Picture(base64.b64decode(raw)).data
                except Exception:  # noqa: BLE001
                    data = _picture_from_value(value)
            else:
                data = _picture_from_value(value)
            if data:
                return data
    return None


def _normalize_names(extra_names) -> tuple[str, ...]:
    """Строка 'a.jpg, b.png' или последовательность -> кортеж имён без пустых."""
    if not extra_names:
        return ()
    if isinstance(extra_names, str):
        parts = extra_names.split(",")
    else:
        try:
            parts = list(extra_names)
        except TypeError:
            parts = [extra_names]
    return tuple(str(part).strip().lower() for part in parts if str(part).strip())


def _folder_cover(path: str, extra_names=()) -> str | None:
    """Путь к файлу обложки рядом с треком или None. Свои имена — первыми."""
    directory = os.path.dirname(os.path.abspath(path))
    try:
        names = os.listdir(directory)
    except OSError:
        return None
    lowered = {name.lower(): name for name in names}
    for wanted in _normalize_names(extra_names) + tuple(name.lower() for name in COVER_NAMES):
        name = lowered.get(wanted)
        if name:
            full = os.path.join(directory, name)
            if os.path.isfile(full):
                return full
    return None


def _load_uncached(path: str, mtime: int, extra_names: tuple = ()) -> Cover:
    if not path or is_url(path) or not os.path.isfile(path):
        return Cover(key=f"proc:{seed_for(path)}", source="procedural", seed=seed_for(path))

    try:
        if os.path.getsize(path) > 0:
            data = _embedded_bytes(path)
            image = _decode_image(data) if data else None
            if image is not None:
                return Cover(key=f"{path}:{mtime}:embedded", source="embedded", image=image)
    except OSError:
        pass

    folder = _folder_cover(path, extra_names)
    if folder:
        try:
            if os.path.getsize(folder) <= _MAX_IMAGE_BYTES:
                with open(folder, "rb") as f:
                    image = _decode_image(f.read())
                if image is not None:
                    return Cover(key=f"{path}:{mtime}:folder:{folder}", source="folder", image=image)
        except OSError:
            pass

    return Cover(key=f"{path}:{mtime}:proc", source="procedural", seed=seed_for(path))


@lru_cache(maxsize=_CACHE_SIZE)
def _load_cached(path: str, mtime: int, extra_names: tuple = ()) -> Cover:
    return _load_uncached(path, mtime, extra_names)


def load(path: str, extra_names=()) -> Cover:
    """Обложка для трека. Блокирующая — вызывать в фоновом потоке.

    `extra_names` — дополнительные имена файлов обложек (строка через запятую
    или последовательность), которые проверяются раньше стандартных.
    """
    if not path or is_url(path) or not os.path.isfile(path):
        return Cover(key=f"proc:{seed_for(path)}", source="procedural", seed=seed_for(path))
    try:
        mtime = int(os.path.getmtime(path))
    except OSError:
        mtime = 0
    return _load_cached(path, mtime, _normalize_names(extra_names))


def procedural(path: str) -> Cover:
    return Cover(key=f"proc:{seed_for(path)}", source="procedural", seed=seed_for(path))


def _procedural_pixels(seed: int, width: int, height: int) -> list[tuple[int, int, int]]:
    """Цветной «виниловый» градиент без Pillow."""
    hue1 = (seed % 360) / 360.0
    hue2 = (hue1 + 0.37) % 1.0
    c1 = colorsys.hsv_to_rgb(hue1, 0.72, 0.88)
    c2 = colorsys.hsv_to_rgb(hue2, 0.78, 0.78)
    pixels: list[tuple[int, int, int]] = []
    for y in range(height):
        ny = (y + 0.5) / max(1, height) * 2.0 - 1.0
        for x in range(width):
            nx = (x + 0.5) / max(1, width) * 2.0 - 1.0
            r = math.hypot(nx, ny)
            angle = math.atan2(ny, nx)
            swirl = (math.sin(r * 7.5 - angle * 2.0) * 0.5 + 0.5) ** 1.4
            ring = (math.cos(r * 14.0) * 0.5 + 0.5) * 0.35
            t = max(0.0, min(1.0, swirl * 0.75 + ring))
            radial = max(0.15, min(1.0, 1.05 - r * 0.65))
            pixels.append(tuple(
                int(255 * max(0.0, min(1.0, (c1[i] * (1.0 - t) + c2[i] * t) * radial)))
                for i in range(3)
            ))
    return pixels


def _image_pixels(image, cols: int, rows: int) -> list[tuple[int, int, int]]:
    """Центральный квадрат картинки -> RGB-пиксели cols x (rows*2).

    Пиксели берём из `tobytes()`: в разных версиях Pillow `getdata()` /
    `get_flattened_data()` отдают то кортежи, то плоский список, а из-за одной
    такой ошибки текстовые обложки оставались пустыми. `tobytes()` стабилен.
    """
    Image = _pillow()
    if Image is None:
        return []
    try:
        w, h = image.size
        side = min(w, h)
        left, top = (w - side) // 2, (h - side) // 2
        cropped = image.crop((left, top, left + side, top + side))
        resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1)
        resized = cropped.resize((cols, rows * 2), resampling)
        if resized.mode != "RGB":
            resized = resized.convert("RGB")
        expected = cols * rows * 2 * 3
        raw = resized.tobytes()
        if len(raw) < expected:
            return []
        return [tuple(raw[i:i + 3]) for i in range(0, expected, 3)]
    except Exception:  # noqa: BLE001
        return []


def _disc_alpha(x: int, y: int, width: int, height: int) -> float:
    """0 — вне диска, 1 — тело диска, промежуточное — кромка/шпиндель."""
    nx = (x + 0.5) / max(1, width) * 2.0 - 1.0
    ny = (y + 0.5) / max(1, height) * 2.0 - 1.0
    r = math.hypot(nx, ny)
    if r > 0.98 or r < 0.13:
        return 0.0
    if r < 0.18:
        return 0.55
    return 1.0


def _hex(rgb: tuple[int, int, int]) -> str:
    return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"


def _cache_put(cache: dict, key: str, value, limit: int = _DERIVED_CACHE_SIZE) -> None:
    cache.pop(key, None)
    cache[key] = value
    while len(cache) > limit:
        cache.pop(next(iter(cache)))


# Решётка обложки и маска диска не меняются от кадра к кадру — только поворот.
_PIXEL_CACHE: dict[tuple, list] = {}
_PIXEL_CACHE_SIZE = 8


def _pixels_for(cover: Cover, cols: int, rows: int) -> list:
    key = (cover.key, cols, rows)
    pixels = _PIXEL_CACHE.get(key)
    if pixels is None:
        pixels = _image_pixels(cover.image, cols, rows) if cover.image is not None else []
        if not pixels:
            # Битая картинка/старый Pillow не должны оставлять пустую обложку.
            pixels = _procedural_pixels(cover.seed, cols, rows * 2)
        _cache_put(_PIXEL_CACHE, key, pixels, _PIXEL_CACHE_SIZE)
    return pixels


@lru_cache(maxsize=32)
def _alpha_rows(cols: int, rows: int) -> tuple[tuple[float, float], ...]:
    """По две «половинки» на клетку: маска диска считается один раз на размер."""
    height = rows * 2
    return tuple((_disc_alpha(col, row * 2, cols, height),
                  _disc_alpha(col, row * 2 + 1, cols, height))
                 for row in range(rows) for col in range(cols))


@lru_cache(maxsize=256)
def _fg_style(color: str) -> Style:
    return Style(color=color)


@lru_cache(maxsize=4096)
def _half_style(fg: str, bg: str) -> Style:
    return Style(color=fg, bgcolor=bg)


# Быстрый путь винила. Строки «#rrggbb» и объекты Rich Style — самая дорогая часть
# кадра (на zen-размере это больше половины времени), поэтому цвета кодируются
# целым числом (6 бит на канал), а готовые стили лежат в кэше по этому числу.
_HEX8 = tuple("%02x" % i for i in range(256))


def _pack6(rgb: tuple[int, int, int]) -> int:
    """RGB -> 18-битный ключ (6 бит на канал). Отбрасывание младших бит незаметно
    на вращающемся виниле, но резко уменьшает число новых стилей."""
    return ((rgb[0] >> 2) << 12) | ((rgb[1] >> 2) << 6) | (rgb[2] >> 2)


def _hex6(packed: int) -> str:
    return ("#" + _HEX8[((packed >> 12) & 63) << 2]
            + _HEX8[(((packed >> 6) & 63)) << 2] + _HEX8[(packed & 63) << 2])


@lru_cache(maxsize=8192)
def _half_style6(fg: int, bg: int) -> Style:
    return Style(color=_hex6(fg), bgcolor=_hex6(bg))


@lru_cache(maxsize=1024)
def _fg_style6(color: int) -> Style:
    return Style(color=_hex6(color))


# ASCII-винил: 6 уровней на канал — всего 216 цветов, поэтому таблица вместо строк.
_ASCII_STYLE6: list[Style | None] = [None] * 216


def _ascii_style6(r: int, g: int, b: int) -> Style:
    index = ((r + 25) // 51) * 36 + ((g + 25) // 51) * 6 + (b + 25) // 51
    style = _ASCII_STYLE6[index]
    if style is None:
        level = index
        style = Style(color=_hex(((level // 36) * 51, ((level // 6) % 6) * 51, (level % 6) * 51)))
        _ASCII_STYLE6[index] = style
    return style


def rotate_pixels(pixels: list[tuple[int, int, int]], cols: int, rows: int,
                  degrees: float) -> list[tuple[int, int, int]]:
    """Поворот квадратной сетки пикселей (cols x rows*2) против часовой стрелки."""
    height = rows * 2
    degrees = degrees % 360
    if not degrees or len(pixels) < cols * height:
        return pixels
    angle = math.radians(degrees)
    cos_a, sin_a = math.cos(angle), math.sin(angle)
    cx, cy = (cols - 1) / 2.0, (height - 1) / 2.0
    out: list[tuple[int, int, int]] = []
    for y in range(height):
        for x in range(cols):
            dx, dy = x - cx, y - cy
            sx = cx + cos_a * dx + sin_a * dy
            sy = cy - sin_a * dx + cos_a * dy
            ix, iy = int(round(sx)), int(round(sy))
            out.append(pixels[iy * cols + ix] if 0 <= ix < cols and 0 <= iy < height else (0, 0, 0))
    return out


def _accent_from_image(image) -> str | None:
    """Доминирующий насыщенный цвет: до ~4k пикселей, корзины по оттенку, без numpy."""
    try:
        getter = getattr(image, "get_flattened_data", None)
        data = list(getter() if getter else image.getdata())
    except Exception:  # noqa: BLE001 — битая картинка не должна ломать UI
        return None
    total = len(data)
    if not total:
        return None
    stride = max(1, total // 4096)
    buckets: list[list[float] | None] = [None] * 24
    for i in range(0, total, stride):
        rgb = data[i]
        if not isinstance(rgb, (tuple, list)) or len(rgb) < 3:
            continue
        try:
            r, g, b = (max(0, min(255, int(ch))) for ch in rgb[:3])
        except (TypeError, ValueError):
            continue
        h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        if s < 0.22 or v < 0.18 or v > 0.98:
            continue
        score = s * (1.0 - abs(v - 0.62))
        if score <= 0:
            continue
        idx = min(23, int(h * 24))
        acc = buckets[idx] or [0.0, 0.0, 0.0, 0.0]
        acc[0] += r * score
        acc[1] += g * score
        acc[2] += b * score
        acc[3] += score
        buckets[idx] = acc
    filled = [b for b in buckets if b]
    if not filled:
        return None
    best = max(filled, key=lambda b: b[3])
    r, g, b = (int(round(best[i] / best[3])) for i in range(3))
    h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    s, v = max(0.55, s), max(0.62, min(0.95, v))     # цвет должен читаться на тёмной теме
    bright = colorsys.hsv_to_rgb(h, s, v)
    return "#" + "".join(f"{int(round(ch * 255)):02x}" for ch in bright)


def accent_color(cover: Cover) -> str | None:
    """Акцент из уже декодированной обложки; procedure/procedural — None."""
    key = str(getattr(cover, "key", "") or "")
    image = getattr(cover, "image", None)
    if not key or image is None:
        return None
    if key not in _ACCENT_CACHE:
        _cache_put(_ACCENT_CACHE, key, _accent_from_image(image))
    return _ACCENT_CACHE[key]


def _prune_art_files(directory: str, keep: int = 6) -> None:
    try:
        files = [os.path.join(directory, name) for name in os.listdir(directory)
                 if name.startswith("fipt-cover-") and name.endswith(".jpg")]
        files.sort(key=os.path.getmtime, reverse=True)
        for path in files[keep:]:
            try:
                os.unlink(path)
            except OSError:
                pass
    except OSError:
        pass


def art_uri(cover: Cover) -> str | None:
    """Мировой читаемый JPEG во временной папке -> file:// URI для mpris:artUrl.

    Имя файла зависит от cover.key, поэтому один трек не перезаписывает обложку другого,
    а dunst/hyprlock/playerctl читают картинку от своего имени пользователя.
    """
    key = str(getattr(cover, "key", "") or "")
    image = getattr(cover, "image", None)
    if not key or image is None:
        return None
    if key in _ART_CACHE:
        return _ART_CACHE[key]
    try:
        digest = hashlib.sha1(key.encode("utf-8", "replace")).hexdigest()[:16]
        directory = tempfile.gettempdir()
        target = os.path.join(directory, f"fipt-cover-{digest}.jpg")
        fd, tmp = tempfile.mkstemp(prefix=f".fipt-cover-{digest}-", suffix=".jpg", dir=directory)
        os.close(fd)
        try:
            image.save(tmp, format="JPEG", quality=85)
            os.chmod(tmp, 0o644)
            os.replace(tmp, target)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        _prune_art_files(directory)
        _cache_put(_ART_CACHE, key, "file://" + quote(target))
    except Exception:  # noqa: BLE001 — MPRIS не должен ронять обложку/плеер
        return None
    return _ART_CACHE[key]


Run = tuple[str, "Style | None"]


def _merge(runs: list[Run], text: str, style: Style | None) -> None:
    """Дописать кусок, слив его с предыдущим при том же стиле."""
    if not text:
        return
    if runs and runs[-1][1] is style:
        runs[-1] = (runs[-1][0] + text, style)
    else:
        runs.append((text, style))


def render_rows(cover: Cover, width: int, height: int, style: str = "halfblock",
                align: str = "center", rotation: float = 0.0,
                grid: tuple[int, int] | None = None) -> list[list[Run]]:
    """Обложка как строки готовых кусков (text, Style) — без Rich Text.

    Это «горячий» путь винила: виджет превращает строки в `Strip` и отдаёт их
    Textual напрямую, минуя разбор Rich-спанов на каждом кадре вращения.
    """
    if style == "off" or width < 2 or height < 1:
        return []
    if cover.source == "none":
        return []
    if grid is not None:
        cols, rows = max(2, int(grid[0])), max(1, int(grid[1]))
        cols, rows = min(cols, width), min(rows, height)
    else:
        # Клетка терминала примерно вдвое выше ширины: квадрат — это cols ≈ rows * 2.
        rows = min(height, max(1, width // 2))
        cols = min(max(2, width), max(2, rows * 2))
    if cols % 2:
        cols -= 1
    if cols < 2 or rows < 1:
        return []

    pixels = _pixels_for(cover, cols, rows)
    if not pixels:
        return []

    disc = is_disc_style(style)
    if disc and rotation:
        pixels = rotate_pixels(pixels, cols, rows, rotation)
    ascii_style = style in ASCII_STYLES
    alphas = _alpha_rows(cols, rows) if disc else None
    if align == "left":
        pad = 0
    elif align == "right":
        pad = max(0, width - cols)
    else:
        pad = max(0, (width - cols) // 2)
    pad_top = max(0, (height - rows) // 2)

    rows_out: list[list[Run]] = [[] for _ in range(pad_top)]
    for row in range(rows):
        row_runs: list[Run] = []
        runs = row_runs
        if pad:
            _merge(runs, " " * pad, None)
        row_start = row * 2 * cols
        for col in range(cols):
            index = row * cols + col
            # Верхняя и нижняя «половинки» клетки — это два соседних ряда пикселей,
            # а не два соседних пикселя. Иначе картинка разъезжается и двоится.
            top_i = row_start + col
            bot_i = top_i + cols
            top = pixels[top_i] if top_i < len(pixels) else (0, 0, 0)
            bot = pixels[bot_i] if bot_i < len(pixels) else (0, 0, 0)
            if alphas is not None:
                a_top, a_bot = alphas[index]
            else:
                a_top = a_bot = 1.0

            # Винил вращается: цвет соседних клеток почти совпадает, и разница в 8 бит
            # только плодит span'ы. Для текстового диска берём цвет через клетку — пара
            # соседних клеток сливается в один span, а картинка остаётся узнаваемой.
            color_col = (col & ~1) if disc and rotation else col
            style_top = top if color_col == col else (
                pixels[row_start + color_col] if row_start + color_col < len(pixels) else (0, 0, 0))
            style_bot = bot if color_col == col else (
                pixels[row_start + color_col + cols]
                if row_start + color_col + cols < len(pixels) else (0, 0, 0))

            if ascii_style:
                if a_top <= 0 and a_bot <= 0:
                    _merge(runs, " ", None)
                    continue
                # Средняя яркость двух «половин» клетки — по ней выбирается символ.
                r = int((top[0] * a_top + bot[0] * a_bot) / 2)
                g = int((top[1] * a_top + bot[1] * a_bot) / 2)
                b = int((top[2] * a_top + bot[2] * a_bot) / 2)
                lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0
                if lum < 0.035:
                    _merge(runs, " ", None)
                else:
                    ch = ASCII_RAMP[min(len(ASCII_RAMP) - 1, int(lum * (len(ASCII_RAMP) - 1) + 0.5))]
                    sr = int((style_top[0] * a_top + style_bot[0] * a_bot) / 2)
                    sg = int((style_top[1] * a_top + style_bot[1] * a_bot) / 2)
                    sb = int((style_top[2] * a_top + style_bot[2] * a_bot) / 2)
                    _merge(runs, ch, _ascii_style6(sr, sg, sb))
                continue

            if a_top <= 0 and a_bot <= 0:
                _merge(runs, " ", None)
            elif disc and rotation:
                # Кадр винила: цвета квантуются до 6 бит — дешевле стили, больше слитых кусков.
                if a_top > 0 and a_bot > 0:
                    _merge(runs, "▀", _half_style6(_pack6(style_top), _pack6(style_bot)))
                elif a_top > 0:
                    _merge(runs, "▀", _fg_style6(_pack6(style_top)))
                else:
                    _merge(runs, "▄", _fg_style6(_pack6(style_bot)))
            elif a_top > 0 and a_bot > 0:
                _merge(runs, "▀", _half_style(_hex(style_top), _hex(style_bot)))
            elif a_top > 0:
                _merge(runs, "▀", _fg_style(_hex(style_top)))
            else:
                _merge(runs, "▄", _fg_style(_hex(style_bot)))
        rows_out.append(row_runs)
    return rows_out


def render(cover: Cover, width: int, height: int, style: str = "halfblock",
           align: str = "center", rotation: float = 0.0,
           grid: tuple[int, int] | None = None) -> Text:
    """Обложка как Rich Text: halfblock (▀), ascii или disc (круглый винил)."""
    rows = render_rows(cover, width, height, style, align, rotation, grid=grid)
    if not rows:
        return Text("")
    stream: list[Run] = []
    for index, row in enumerate(rows):
        if index:
            _merge(stream, "\n", None)
        for text_part, text_style in row:
            _merge(stream, text_part, text_style)
    text = Text(no_wrap=True, overflow="crop")
    for text_part, text_style in stream:
        text.append(text_part, style=text_style)
    return text
