# FIPT — development changes

## UI defaults

- New installations use the readable text icon set instead of Braille art.
- The built-in log panel is disabled by default. It remains available through Playback settings (`show_log`) for troubleshooting.
- Existing user preferences are preserved: an already saved `icons: braille` or `show_log: true` is not overwritten.

## Compatibility notes

- No new mandatory Python dependencies were added.
- mpv remains the playback backend and the existing mobile/classic layouts remain intact.
- The SVG files in `assets/icons/` remain source assets for the icon-generation workflow. Native inline SVG rendering is not enabled in this build: Textual terminals do not provide a portable SVG surface by themselves. A terminal-image backend (and capability detection/fallback) is needed before exposing an `svg` setting honestly.
- MPRIS, embedded cover-art display and editable key bindings are not implemented in this incremental build. They need separate, tested integrations rather than placeholder settings.

## Covers: sixel / vinyl / kitty bug-fix pass

**sixel**

- **Tiny vinyl in the corner of the area.** sixel has no terminal-side scaling, so the old `192 px` disc cap drew a 192 px picture inside a ~400 px area. Sizes are now physical: disc up to 400 px, static cover up to 800 px, centered inside the widget; the box in cells is derived from the real picture size.
- **Black square around the disc.** The DCS header was `ESC P q` (P2 = 0), so foot/xterm painted "unset" pixels black. The header is now `ESC P 0;1;q` (P2 = 1, unset pixels are transparent).
- **Flicker while rotating.** Every frame started with spaces over the old picture and the cells under it were repainted by Textual on each `set_rotation`. A frame that changes only the angle is now drawn over the previous one; `set_rotation` skips the cell refresh while a raster picture is active.
- **Ellipse instead of a circle** (the picture was squeezed into a non-square box) — the picture is cropped to the target proportions, never stretched.
- **Screen scroll.** A trailing `-` after the last sixel band and an image reaching the last screen row both scrolled the terminal. The extra `-` is gone and the last row is kept free.
- **Speed and colors.** Encoder rewritten without per-pixel Python loops (`bytes.translate` masks + run-length by regex); crop/resize/palette are prepared once per cover (`sixel.prepare`), each rotation frame is only rotated and mapped to the same palette (no palette shimmer between frames). 400 px vinyl frame ≈ 25–30 ms (before: 192 px ≈ 30 ms).
- **Re-sending.** The picture was re-sent every 0.3 s forever. Now it is re-sent twice after another cover erased the screen (`CoverArt._epoch`, e.g. opening Zen) or after the fallback text changed, and then only as a 2 s heartbeat (toasts, windows).
- The text fallback under the sixel picture is drawn slightly smaller than the picture, so no half-block fringe sticks out.
- `FIPT_SIXEL=0` disables sixel; `mlterm`, `yaft`, `contour` (TERM) and `rio` are recognised.

**kitty**

- Not used inside tmux/screen (the image never reached the terminal, but `KITTY_WINDOW_ID` is inherited, so the cover vanished). `FIPT_KITTY=1/0` overrides.
- PNG is letterboxed to the real cell-box proportions, so the disc is no longer a slightly stretched ellipse on small areas.
- Hiding a cover frees the image data in the terminal (`d=I`); disc PNGs use fast compression.

**text discs**

- `disc`/`ascii_disc` still rotate, but are capped at 6 FPS: each frame is Rich text (no GPU), so higher `disc_fps` only burns CPU. kitty/sixel discs keep the full `disc_fps` range.
- Colors are sampled every second column, so two adjacent cells share one style and merge into a single Rich span (about 610 → 330 spans for a 40×20 photo). Text discs also skip the raster image tick on rotation frames and snap to 15° (24 frames per turn, matching 6 FPS). Result: roughly 45% cheaper Rich line rendering, and 6 FPS instead of 4 at about the previous CPU cost.
- The rotation frame no longer goes through Rich at all. `cover.render_rows()` returns rows of ready `(text, Style)` runs, and `CoverArt.render_line()` hands Textual prebuilt `Strip`s (cached per angle). That skips the Rich `Text` → `Content` → `Strip` pipeline, which was the real cost: per rotation frame the widget now needs ~0.5–0.9 ms at 40×20 and ~2–3 ms at 100×46 instead of ~5 ms and ~30–42 ms (same i5-13420H, Textual 8.2.8). A brand-new angle still costs the actual pixel work (10 → 5.5 ms at 100×46).
- While the disc spins, colours are packed into 6 bits per channel and styles are cached by that integer, so no `#rrggbb` string is built per cell and no Rich `Style` is parsed per cell. Static covers keep full 8-bit colours.

**both**

- `kitty.write()` now finishes partial writes and waits out `BlockingIOError` (Textual makes the tty non-blocking; a 20–100 KB sixel/PNG used to be truncated, leaving the terminal inside an unfinished escape sequence and — through `_fail_protocol` — switching the cover to text for good).
- Images are sent through Textual's writer thread when available, so they cannot be interleaved with a Textual frame.
