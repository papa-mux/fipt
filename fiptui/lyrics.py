"""Текст песен: локальный .lrc, теги файла и (по желанию) lrclib.net с кэшем.

Без сети и без mutagen модуль тоже полезен: .lrc рядом с треком читается всегда.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from . import paths
from .jsonio import read_json, write_json_atomic

_LRC_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_OFFSET_RE = re.compile(r"^\s*\[offset:\s*([+-]?\d+)\s*\]", re.IGNORECASE | re.MULTILINE)
_META_RE = re.compile(r"^\[(ar|al|ti|by|offset|re|ve|length|tool):.*\]$", re.IGNORECASE)
_MAX_LYRICS_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True)
class Lyrics:
    kind: str = "none"          # synced | plain | instrumental | none
    lines: tuple = ()           # ((секунды, текст), ...) либо (текст, ...)
    source: str = ""

    @classmethod
    def none(cls) -> "Lyrics":
        return cls()

    @classmethod
    def instrumental(cls) -> "Lyrics":
        return cls("instrumental", (), "lrclib")

    def active_index(self, position) -> int:
        """Индекс активной строки синхронизированного текста или -1."""
        if self.kind != "synced" or not self.lines:
            return -1
        try:
            pos = float(position)
        except (TypeError, ValueError):
            return -1
        if pos < 0:
            return -1
        lo, hi = 0, len(self.lines)
        while lo < hi:
            mid = (lo + hi) // 2
            if self.lines[mid][0] <= pos:
                lo = mid + 1
            else:
                hi = mid
        return lo - 1


def parse_lrc(text: str) -> tuple:
    """[mm:ss.xx]строка -> ((секунды, строка), ...) по возрастанию времени."""
    out: list[tuple[float, str]] = []
    # [offset:+500] — сдвиг всех меток в мс; плюс = строки появляются раньше (как у большинства плееров)
    found_offset = _OFFSET_RE.search(text or "")
    shift = int(found_offset.group(1)) / 1000.0 if found_offset else 0.0
    for raw in (text or "").splitlines():
        matches = list(_LRC_RE.finditer(raw))
        if not matches:
            continue
        line = _LRC_RE.sub("", raw).strip()
        if not line:
            continue
        for m in matches:
            minutes, seconds = int(m.group(1)), int(m.group(2))
            frac = (m.group(3) or "0").ljust(3, "0")[:3]
            out.append((max(0.0, minutes * 60 + seconds + int(frac) / 1000.0 - shift), line))
    out.sort(key=lambda item: item[0])
    return tuple(out)


def split_plain(text: str) -> tuple:
    lines = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or _META_RE.match(line):
            continue
        lines.append(line)
    return tuple(lines)


def _make(text: str, source: str) -> Lyrics | None:
    synced = parse_lrc(text)
    if synced:
        return Lyrics("synced", synced, source)
    plain = split_plain(text)
    if plain:
        return Lyrics("plain", plain, source)
    return None


def _read_text(path: str) -> str:
    try:
        if os.path.getsize(path) > _MAX_LYRICS_BYTES:
            return ""
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _sidecar(path: str) -> Lyrics | None:
    stem = os.path.splitext(path)[0]
    for ext in (".lrc", ".LRC"):
        candidate = stem + ext
        if os.path.isfile(candidate):
            found = _make(_read_text(candidate), ".lrc")
            if found:
                return found
    return None


def _embedded(path: str) -> Lyrics | None:
    try:
        import mutagen  # type: ignore
    except ImportError:
        return None
    try:
        if os.path.getsize(path) > 2 * 1024 ** 3:
            return None
        audio = mutagen.File(path)
    except Exception:  # noqa: BLE001
        return None
    if audio is None:
        return None

    texts: list[str] = []
    tags = getattr(audio, "tags", None)
    if tags is not None:
        # ID3: USLT (синхронизированный/обычный текст)
        try:
            for frame in tags.getall("USLT"):
                value = getattr(frame, "text", None)
                if isinstance(value, str):
                    texts.append(value)
        except Exception:  # noqa: BLE001
            pass
        for key in ("LYRICS", "UNSYNCEDLYRICS", "lyrics", "unsyncedlyrics", "\u00a9lyr", "lyr"):
            try:
                value = tags.get(key)
            except Exception:  # noqa: BLE001
                continue
            if isinstance(value, (list, tuple)):
                value = value[0] if value else None
            if isinstance(value, str):
                texts.append(value)
    for text in texts:
        found = _make(text, "tags")
        if found:
            return found
    return None


def _cache_path(title: str, artist: str, album: str, duration) -> "os.PathLike":
    key = hashlib.sha1(
        f"{artist}\0{title}\0{album}\0{duration}".encode("utf-8", "replace")
    ).hexdigest()[:20]
    return paths.CONFIG_DIR / "lyrics_cache" / f"{key}.json"


def _cache_read(title: str, artist: str, album: str, duration) -> Lyrics | None:
    data = read_json(_cache_path(title, artist, album, duration), None)
    if not isinstance(data, dict):
        return None
    kind = data.get("kind")
    source = str(data.get("source") or "lrclib")
    if kind == "instrumental":
        return Lyrics.instrumental()
    if kind == "none":
        return Lyrics.none()
    lines = data.get("lines")
    if not isinstance(lines, list):
        return None
    if kind == "synced":
        try:
            parsed = tuple((float(t), str(s)) for t, s in lines)
        except (TypeError, ValueError):
            return None
        return Lyrics("synced", parsed, source) if parsed else None
    if kind == "plain":
        parsed = tuple(str(s) for s in lines if str(s).strip())
        return Lyrics("plain", parsed, source) if parsed else None
    return None


def _cache_write(title: str, artist: str, album: str, duration, lyrics: Lyrics) -> None:
    path = _cache_path(title, artist, album, duration)
    if lyrics.kind == "synced":
        payload = {"kind": "synced", "source": lyrics.source, "lines": [[t, s] for t, s in lyrics.lines]}
    elif lyrics.kind == "plain":
        payload = {"kind": "plain", "source": lyrics.source, "lines": list(lyrics.lines)}
    elif lyrics.kind == "instrumental":
        payload = {"kind": "instrumental", "source": lyrics.source}
    else:
        payload = {"kind": "none", "source": "lrclib"}
    write_json_atomic(path, payload)


class _Unreachable(Exception):
    """Сервер не ответил (нет сети, таймаут, 5xx, лимит запросов): результат нельзя кэшировать."""


def _fetch_lrclib(title: str, artist: str, album: str, duration) -> Lyrics | None:
    """Lyrics — нашли; None — сервер ответил «такого нет». Сбой сети -> _Unreachable."""
    if not title.strip():
        return None
    params = {"track_name": title.strip()}
    if artist.strip():
        params["artist_name"] = artist.strip()
    if album.strip():
        params["album_name"] = album.strip()
    if isinstance(duration, (int, float)) and duration > 0:
        params["duration"] = str(int(duration))
    url = "https://lrclib.net/api/get?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={"User-Agent": "fipt/1.0 (terminal music player)"})
    try:
        with urllib.request.urlopen(request, timeout=6) as response:
            data = json.loads(response.read(2 * 1024 * 1024).decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None                      # lrclib честно ответил: такого трека нет — это можно запомнить
        raise _Unreachable(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 — сеть недоступна/таймаут/битый ответ
        raise _Unreachable(str(exc)) from exc
    if not isinstance(data, dict):
        return None
    if data.get("instrumental"):
        return Lyrics.instrumental()
    synced = data.get("syncedLyrics")
    if isinstance(synced, str):
        found = _make(synced, "lrclib")
        if found:
            return found
    plain = data.get("plainLyrics")
    if isinstance(plain, str):
        found = _make(plain, "lrclib")
        if found:
            return found
    return None


def load(path: str, title: str = "", artist: str = "", album: str = "",
         duration=None, online: bool = False) -> Lyrics:
    """Локальный .lrc -> теги -> кэш lrclib -> сеть (если online). Блокирующая."""
    if path and os.path.isfile(path):
        found = _sidecar(path)
        if found:
            return found
        found = _embedded(path)
        if found:
            return found

    if not online or not title.strip():
        return Lyrics.none()

    cached = _cache_read(title, artist, album, duration)
    if cached is not None:
        return cached
    try:
        found = _fetch_lrclib(title, artist, album, duration)
    except _Unreachable:
        return Lyrics.none()                 # без сети ничего не пишем в кэш: в следующий раз попробуем снова
    result = found or Lyrics.none()
    _cache_write(title, artist, album, duration, result)
    return result
