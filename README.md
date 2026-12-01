![License](https://img.shields.io/badge/license-GPLv3-blue)
![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20termux%20(Android)-green)

---

[![Українська](https://img.shields.io/badge/Language-Українська-yellow?style=for-the-badge)](README_UA.md) [![Русский](https://img.shields.io/badge/Language-Русский-blue?style=for-the-badge)](README_RU.md)

---

![Logo](logo.svg)

## DESCRIPTION

fipt (fuck-it-player-tui) is a terminal music player built on top of [mpv](https://mpv.io), with a Python [Textual](https://github.com/Textualize/textual) interface. mpv runs in the background and fipt drives it over JSON IPC: queue, seeking, volume, repeat, random order, audio tracks. Works on Linux and Termux.

<p align="center">
  <img src="photo/screenshot-mobile.jpg" alt="fipt in Termux on a phone" width="240">
  <img src="photo/screenshot.jpg" alt="fipt in Termux X11 on a desktop" width="470">
</p>
<p align="center">
  <img src="photo/screenshot-zen.jpg" alt="fipt Zen mode with a cover and synced lyrics" width="470"><br>
  <sub>Mobile layout (Termux on a phone, Termux X11 on a desktop) and Zen mode</sub>
</p>

## FEATURES

- Minimal mobile layout (cover, title, artist, progress bar with time, big icon buttons) and the classic one; switch with `F3`
- Cover art from tags or `cover.*` / `folder.*` next to the track, with a procedural fallback; each renderer has a plain and a vinyl-disc variant: half-blocks, colored ASCII, kitty graphics and sixel (foot), or `auto`, plus configurable height, alignment and extra cover file names. Text/ASCII vinyl uses a cached fast path (no Rich re-parse on every frame) and is capped at 6 FPS; kitty/sixel use the full `disc_fps` range
- Zen mode (`Z`): large cover, track/quality badge and synced lyrics from `.lrc` or tags (optional lrclib.net lookup)
- Button icons drawn with terminal graphics (braille dots) from SVG sources; plain symbols as a fallback
- Queue with track names taken from tags (`Artist — Title`), not file names; broken ID3 encodings (UTF-8 / cp1251 written as Latin-1) are repaired automatically
- Library browser, folders are queued in natural order (`track2` before `track10`); links (YouTube and others via `yt-dlp`) work too
- Repeat (off / track / queue), random order on / off, speed, ReplayGain, audio track and subtitle selection
- The queue and volume are restored on the next launch
- Click the progress bar to seek; everything is also on hotkeys
- Themes with a built-in editor, interface in English / Русский / Українська
- Your own `mpv.conf` keeps working; extra mpv arguments can be set in the settings
- Video is off by default (audio only); `V` plays the current queue right in the terminal
- Optional extras: rotating vinyl cover (one turn / 4 s; `disc_fps` 1–30, default 12 for kitty/sixel, text/ASCII capped at 6 FPS), cover art in MPRIS (`mpris:artUrl`) and adaptive accent colors taken from the current cover

## REQUIREMENTS

Python 3.10+, [mpv](https://mpv.io) (0.38+ recommended: older versions can't restore the order after random mode), and the Textual library. Optional: `mutagen` (track names, embedded covers and lyrics from tags), `Pillow` (decoding cover images) and `yt-dlp` (YouTube and other links). Full-color covers need kitty graphics (kitty, ghostty, wezterm) or sixel (foot, wezterm, mlterm, contour). Linux, Termux. For the graphic icons the terminal font needs Braille glyphs (most have them); otherwise switch to plain symbols in the settings.

## Instructions for Termux

```bash
pkg install python mpv git -y
```

```bash
pkg install yt-dlp -y
```

```bash
pip install textual mutagen
```

```bash
git clone https://github.com/papa-mux/fipt
```

```bash
cd fipt
```

Installation

After cloning, run the installer from the root of the repository:

```bash
bash install.sh
```

The script will ask you to select a language (English / Русский / Українська), then:

· Check Python, Textual, mpv, and tell you what is missing (nothing is installed behind your back).  
· Copy the project to $PREFIX/share/fipt in Termux or /usr/share/fipt on regular Linux (root is required there).  
· Create the fipt command next to it (bin/fipt) that runs the installed copy.  
· Precompile the Python bytecode, so the first start doesn't compile everything again on a root-owned (read-only) install.  
· Write the chosen language to the settings if there are none yet (existing settings are never overwritten).  

After installation you can run the player from anywhere:

```bash
fipt
```

Settings are saved in:

```
~/.config/fipt/settings.json
```

The previous queue is in queue.json next to it, your own themes are in themes/.

Non-interactive: bash install.sh --lang en. Bytecode precompilation is done by default; bash install.sh --no-compile skips it (the install directory may be read-only, and then every start would recompile the modules — about 45 ms). You can also run it without installing, straight from the repository: ./fipt.

Instructions for Debian / Ubuntu

```bash
sudo apt install python3 python3-pip mpv git -y
```

```bash
sudo apt install yt-dlp
```

(--break-system-packages is needed to install without venv.)

```bash
pip3 install textual mutagen --break-system-packages
```

```bash
git clone https://github.com/papa-mux/fipt.git
```

```bash
cd fipt
```

Then run the installer as root (files go to /usr/share/fipt and bin/fipt):

```bash
sudo bash install.sh
```

---

Usage

fipt opens the player and restores the previous queue. To play something right away, pass files, folders or links:

```bash
fipt
fipt song.mp3 ~/Music https://youtu.be/...
```

Hotkeys

| Key | Action |
|---|---|
| `Space` | Play / pause (on an empty player — start the queue) |
| `←` `→` | Seek (step is configurable) |
| `N` / `P` | Next / previous track |
| `+` `−` · `M` | Volume · mute |
| `R` | Repeat: off → track → queue |
| `X` | Random order on / off (off restores the original order, mpv ≥ 0.38) |
| `[` `]` · `\` | Speed down / up · reset |
| `Enter` | Play the selected track |
| `Del` · `Shift+↑/↓` (or `K`/`J`) · `C` | Remove · move in the queue · clear the queue |
| `L` | Show / hide the queue (mobile layout) |
| `O` · `U` | Library · open a link / path |
| `T` | Audio tracks and subtitles |
| `V` | Play in the terminal (`--vo=tct/kitty/sixel`), `q` returns |
| `Z` | Zen mode: large cover, quality badge and synced lyrics |
| `F2` · `F3` · `Q` | Settings · switch layout (mobile / classic) · quit |

The footer shows the main keys; `F2` opens the settings (appearance and themes, playback, language, mpv and folders). Mouse: click the progress bar, buttons and queue rows.

Layouts and icons

**Mobile** (default): a large cover, title and artist in the centre, a progress bar with elapsed and remaining time, a row of icon buttons (shuffle, previous, play / pause, next, repeat) and a small row `−` `+` `≡` `♫` `⚙` (volume, queue, library, settings). The queue is hidden and opens with `L` or `≡`; the last message is shown in one line at the bottom. **Classic**: the previous screen with the queue and the message log.

Switch the layout with `F3`, from the `F2` palette, or in F2 → Appearance and themes, where you can also choose the icon style: graphic (braille dots) or plain symbols (if your font draws the graphics badly).

The icons come from `assets/icons/*.svg` and are converted once into `fiptui/icons.py`; users need nothing extra. If you edit the SVG files, regenerate with `python3 tools/make_icons.py` (needs Pillow, only for developers). Supported shapes: polygon, polyline, line, rect, circle.

Settings

Main options: `layout` (`mobile` / `classic`), `icons` (`braille` / `text`), `video` (`window` / `off`), `replaygain`, `titles_from_tags`, `play_folder` (queue the whole folder when you start a file), `ytdl`, `remember_queue`, `remember_volume`, `seek_step`, `volume_step`, `mpv_path`, `mpv_args`, `music_dir`, plus cover art (`cover`, `cover_align`, `cover_rows`, `cover_names`, `show_quality`), synced lyrics (`lyrics_online`) and optional cover extras (`disc_rotate`, `disc_fps`, `mpris_art`, `adaptive_theme`).

System summary

The repository also ships `fif` (fuck it fetch) — a standalone system summary in the fipt palette: OS, kernel, terminal, CPU, memory, disk, Python/Textual/mpv versions, current fipt settings and queue. Only the standard library is used.

```bash
./fif
./fif --plain
./fif --logo-only
```

Tests

```bash
python3 tests/run_all.py
```

Textual and mpv are **not** needed for the tests: the mpv protocol is checked against a fake mpv (`tests/fake_mpv.py`), the application logic against a Textual stub, tags against a fake `mutagen`. The generated `icons.py` is checked against the SVG sources (needs Pillow, otherwise skipped).

What the tests do **not** cover: drawing and key handling in real Textual, behaviour of a real mpv and a real mutagen, `--vo=tct` in your terminal. If something breaks, open an issue with the traceback and the output of `mpv --version`.

How it works

| File | Purpose |
|---|---|
| `fiptui/mpv.py` | mpv process and asynchronous JSON IPC client (no UI) |
| `fiptui/media.py`, `tags.py` | library, natural sorting, time formatting, tags, mojibake repair |
| `fiptui/app.py` | main screen, both layouts, queue, hotkeys, state saving |
| `fiptui/cover.py`, `kitty.py`, `sixel.py` | cover discovery, half-block/ASCII vinyl rendering, kitty and sixel encoders |
| `fiptui/lyrics.py`, `screens/zen.py` | `.lrc`/tag lyrics with optional lrclib.net lookup and the Zen screen |
| `fiptui/widgets.py`, `iconset.py`, `icons.py` | progress bar, cover widget, icon buttons, braille icons (`icons.py` is generated) |
| `fiptui/screens/` | library, tracks, settings windows, theme editor |
| `fiptui/settings.py`, `themes.py`, `i18n.py`, `commands.py` | settings, themes, localization, `F2` palette |
| `fif` | standalone system summary (`fuck it fetch`) |
| `assets/icons/`, `tools/make_icons.py` | SVG icon sources and the generator |
| `data/`, `locales/`, `themes/` | defaults, translations (en / ru / ua), built-in themes |

---

Updating

Update the player folder:

```bash
cd ~/fipt && git pull
```

Then run the installer again (bash install.sh in Termux, sudo bash install.sh on Debian):

```bash
bash install.sh
```

Settings are kept.

---

Uninstall

```bash
bash install.sh --uninstall
```

Your settings in `~/.config/fipt` are kept; delete that folder by hand if you want to.

---

Credits

· [abc-pascal-tui](https://github.com/kuzmak161-creator/abc-pascal-tui) — fipt is a direct fork of this project; the architecture, settings, themes, i18n, command palette and modal screens are taken from there.  
· [music-cli](https://github.com/noobsera13-hash/music-cli) — inspired the cover-art, Zen-mode and synced-lyrics ideas (MIT). fipt reimplements them independently, without the Orbit visualizer.  
· [mpv](https://mpv.io) — playback engine, a separate program under its own license (GPL / LGPL).  
· [Textual](https://github.com/Textualize/textual) — the TUI framework the interface is built on.  
· [mutagen](https://github.com/quodlibet/mutagen) and [yt-dlp](https://github.com/yt-dlp/yt-dlp) — optional dependencies for tags and links.  
· [Feather](https://feathericons.com) — the button icons are based on Feather icons (MIT).  

---

License

· fipt — GNU General Public License v3.0 (GPL v3), see `LICENSE`.  
· mpv — a separate program under its own license (GPL / LGPL).  
