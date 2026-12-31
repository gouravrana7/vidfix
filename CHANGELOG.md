# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.6.1] - 2026-12-31

### What's new

- **Mistyped durations are caught.** `0:75:00` now stops with a clear message
  instead of quietly making a 75-minute file.

### Fixed

- `0:75:00` was read as 75 minutes. It is now rejected like `1:75:00`, because
  minutes must be under 60 when hours are given. `75:00` still means 75 minutes.
  Thanks to @HappyDIY (#44).

## [0.6.0] - 2026-12-23

### What's new

- **Your files are safe.** A command stops if the output file already exists;
  add `--overwrite` (`-y`) to replace it. A run that fails leaves no
  half-written file, and never touches the old one.
- **Nothing is lost silently.** `caption`, `format`, `attach` and `variants` now
  warn like `convert` does: dropped subtitles or audio tracks, a changed
  timecode, less color detail, interlaced video written as progressive.
- **Interlaced video is handled field by field.** Resizing keeps the two fields
  apart, and progressive output is properly deinterlaced.

### Changed

- **Scripts that write to the same path twice now need `--overwrite`.** This
  covers `generate`, `convert`, `caption`, `attach`, `format` and `variants`.
  The wizard asks "Replace it?". The Python functions still replace the file.
- `.avi` files carry uncompressed (PCM) sound, and H.264/H.265 in them has no
  B-frames. Their length is now exact (30 s was reported as 30.1 s) and the sound
  lines up with the picture.
- `format` to an audio file keeps every audio track the file type can hold, and
  warns when it can't (`.wav` holds one).
- `generate --interlaced` (and the interlaced presets) makes real fields: the two
  halves of a frame show two moments, so moving patterns (`--pattern testsrc`)
  can test a deinterlacer. The default bars don't move, so they look the same.
- `verify --duration` also checks the picture's own length, so a short picture
  under longer sound fails.

### Added

- `on_warning=` for the Python `caption`, `attach` and `to_format` functions, and
  `video_duration` in `info --json`.

### Fixed

- `attach --audio` cut the video to the shortest input. The video now keeps its
  full length; a shorter or longer audio file gives a warning.
- `attach` dropped the subtitles the video already had.
- `attach --subs` with a file that isn't UTF-8 stops with a clear message.
- An interlaced source written as progressive was still marked interlaced.
- Bottom-field-first video was marked top field first without moving the fields.
- Resizing interlaced video mixed its two fields.
- `--res` squeezed video with non-square pixels (widescreen SD).
- `--duration` left the picture short when the source's sound was longer.
- `--smooth` lost the last few frames.
- 4:4:4 H.264 and H.265 became 4:2:0.
- A drop-frame start timecode is rewritten as non-drop at rates that have no
  drop-frame, with a warning. It was lost at 25 fps, kept at 30 and 60 fps, and
  made `.mxf` output fail.
- `--timecode` starts from the file's own start timecode.
- Audio files with cover art can be read.
- H.264/H.265 output from an odd width or height is cropped by one pixel, with a
  warning, instead of failing.
- A source codec that can't be written (such as AV1) gives a warning.

## [0.5.1] - 2026-12-15

### What's new

- **Converting keeps what you didn't ask to change.** `convert`, `caption`,
  `format` and `attach` keep the source's codec, 4:2:2 / 10-bit, interlacing,
  every audio track, subtitles, start timecode, PCM audio and full range,
  wherever the output can hold them. A plain trim stream-copies again.
- **Safer.** Odd input (`1:75`, `29.970`, an empty `.srt`, an unknown color,
  a caption after the video ends) stops with a clear message before anything
  is written. `verify` exits 2 for a wrong command, 1 for a failed check.

### Fixed

- `convert`, `caption` and `format` (video to video) changed things you did not
  ask to change. They now keep, when the output can hold it:
  - the source's codec (a ProRes `.mov` became H.264 unless you passed
    `--codec prores`), so plain trims stream-copy again;
  - the pixel format (4:2:2 and 10-bit no longer drop to 4:2:0 8-bit);
  - interlacing (an interlaced source stays top field first; where the output
    can't carry it, the file is progressive and a warning says so);
  - every audio track (only the first was kept: 8 mono tracks became 1) and
    soft subtitles.
- `convert --audio tone|silence` makes as many tracks and channels as the
  source had (a stereo source got mono), and the silence lasts as long as the
  video.
- Trimming an MPEG-2/XDCAM `.mxf` wrote a file with a broken index; it is now
  re-encoded instead of stream-copied.
- `--fps 29.970`, `59.940` or `23.9760` (trailing zeros) are the NTSC rates,
  not 29.97 exactly.
- A clock duration with 60 or more seconds (`1:75`) is refused instead of read
  as 135 s.
- `convert` with nothing to change into the same file type stops with a clear
  message instead of re-encoding.
- `verify` exits 2 when the command itself is wrong (missing file, nothing to
  check), so CI can tell that apart from a failed check (exit 1).
- A 5.1/7.1 line-up tone in AAC (mp4, mov, mkv, ...) came out up to 3.7 dB
  too loud on some channels (a -1 dBFS tone peaked at +3.4 dBTP). Surround AAC
  now gets 128 kb/s per channel, which keeps each channel within about 1 dB.
  For exact levels use PCM (`.wav`, `.mxf`); AAC never carries a 1 kHz tone on
  the LFE channel.
- `attach --subs` (no audio file) kept only the first audio track and re-encoded
  to the container's default codec; it now keeps every track, the codec, 4:2:2,
  interlacing and the start timecode, like `convert`.
- ProRes 4444 stays 4444 (it became 4:2:2); a 10-bit or HDR source stays
  10-bit going to H.265 or VP9, with its wide-color tags.
- PCM audio stays PCM in `.mov` and `.mkv` (it became AAC), and a source's start
  timecode carries over to every file type that can store one.
- Theora is no longer offered in `.mov`: players read its frame rate wrong
  (25 fps showed as about 2 fps).
- A full-range (0-255) source stays full range when re-encoded; it was
  squeezed to broadcast range (16-235).
- Subtitle tracks made of pictures (Blu-ray/DVD) can't become text; they are
  left out with a warning instead of failing the conversion.
- `convert --audio tone|silence` makes no more tracks than the output holds
  (`.flv` got 8 tone tracks).
- `convert --smooth` on a single-frame clip wrote an empty file; it now stops with
  a clear message.
- `attach --subs` with an empty or non-subtitle file, and `generate --pattern
  solid:COLOR` with an unknown color, stop with a clear message instead of an
  FFmpeg error dump.
- A caption whose `--start` is after the end of the video is refused (it never
  showed up). `generate --text ""` is refused like `caption --text ""`.
- `verify` refuses `nan`/`inf` tolerances and levels as a usage error (exit 2).
- `variants --res ""` shows a resolution example in its error.
- The wizard asks again when a convert would change nothing, instead of failing
  after the last question.
- `generate` to a picture (`.png`, ...) with `--audio-layout` or `--tone-level`
  stops with a clear message instead of ignoring them.
- Help text: `left`/`right` layouts are 2 channels with sound on one side,
  `attach --audio` replaces the source audio, and `verify --channels` reads the
  first audio track.

## [0.5.0] - 2026-12-14

### What's new

- **Broadcast-ready test media.** Generated tone and silence are now 48 kHz,
  the video standard (was 44.1 kHz).
- **Start timecode in the file, not only on the picture.** `--start-tc
  01:00:00;00` on `generate` and `convert` stores the file's start timecode
  (mp4, mov, mxf, mkv, webm, avi, flv, wmv, ogv); `--timecode` burn-in starts
  from the same value. Bad values (frame 30 at 29.97, `;` at 25 fps, a
  drop-frame label that does not exist) are stopped before anything is written.
- **Interlaced output.** `--interlaced` writes top-field-first video, e.g.
  1080i50 or 1080i59.94, where the format can carry it (h264 in mp4/mov/ts/avi,
  mpeg2 in mxf/mpg/ts), at 25 or 29.97 fps only. `--progressive` keeps whole
  frames even when the preset is interlaced (the wizard asks too).
- **XDCAM HD422.** New codec `xdcam` for `.mxf`: 4:2:2, 50 Mb/s constant rate,
  closed GOP, at 1920x1080 (23.976, 25, 29.97 fps) or 1280x720 (50, 59.94
  fps); other sizes and rates are stopped up front. Presets `xdcam-1080i50` and
  `xdcam-1080i5994`; `broadcast-1080i` is now really interlaced. MXF audio is
  24-bit.
- **`verify` checks sound and scan too:** `--channels`, `--sample-rate`,
  `--audio-tracks`, `--pix-fmt`, `--field-order`, `--start-tc`. `--codec xdcam`
  passes only for 4:2:2 MPEG-2, not any MPEG-2 file.
- `info` shows the start timecode and the scan (progressive / interlaced).
- The wizard offers these as "Broadcast extras", and `xdcam` where the format and
  size allow it.
- **Line-up tone and slate.** The generated tone is now a 1 kHz line-up tone
  at -18 dBFS on every channel; `--tone-level` on `generate` and `convert` sets
  it (-60 to 0, e.g. -18 EBU, -20 SMPTE). `generate --slate` starts a video with
  a 2-second black card showing the name, date, start timecode, size, rate and
  scan.
- **`verify` checks loudness and color:** `--loudness -23` measures overall
  loudness (LUFS, within `--loudness-tolerance`, default 1 LU; a file with no
  audio fails, silence reads -inf), `--color bt709|smpte170m` and `--range
  tv|pc` check the color standard and range.
- **Every video is tagged with its color standard.** Re-encoded video from
  `generate` and `convert` is written as HD color (BT.709) at 720p and up and
  SD color (SMPTE 170M) below, broadcast range, in every format except `.ogv`
  (which cannot carry the tags); wide-color and HDR sources (BT.2020, PQ, HLG,
  P3) keep their own tags in `convert`. `info` shows a "color standard" row. `verify
  --color smpte170m` also accepts the BT.601 tags MXF writes.
- **Countdown leader.** `generate --countdown 10` (3-30 s) starts with a black
  card counting down once a second, a short 1 kHz pip each second, a one-frame
  "2" with the last pip (2-pop), then black until the program starts. Audio
  files get the pips only; not with `--slate`, not for pictures.
- **Separate mono tracks.** `generate --mono-tracks 8` writes 8 mono audio
  tracks (1-16) instead of one multichannel track, as broadcast MXF expects;
  `--tone-level` applies to every track. `.mpg` holds at most 8, and wav, mp3,
  flac and aac hold 1.
- **`verify` checks delivery problems:** `--true-peak -1` fails if the loudest
  instant on any audio track is above the limit (dBTP; -1 EBU R128, -2 ATSC
  A/85; a track that can't be read is named in the row, not counted;
  `--loudness` reads the first track); `--no-black`, `--no-freeze` and
  `--no-silence` fail on black picture (0.5 s+), frozen picture (2 s+) or
  silence (1 s+, on any audio track) and list where (`2 found: 1.0-2.0s,
  7.0-8.0s`, or `track 3: 0.0-3.0s` when there are several tracks); `--legal` checks picture levels stay in the broadcast range
  (brightness 16-235, color 16-240; 10-bit 64-940 / 64-960; like EBU R103, up to 1% of a frame's pixels may stray, so test-bar black strips and edge overshoot pass).
- The wizard's "Broadcast extras" also asks for a slate, tone level, countdown
  and mono tracks, the audio-only flow asks for tone level, and `verify` offers
  "Broadcast checks" (loudness, true peak, color standard, range, black, frozen
  or silent stretches, legal levels).

### Changed

- Generated tone and silence are 48 kHz instead of 44.1 kHz.
- The generated tone is a 1 kHz line-up tone at -18 dBFS on every channel,
  instead of 440 Hz in one channel copied to the others.
- Every re-encoded video is tagged with its color standard (broadcast range):
  HD (BT.709) at 720p and up, SD (SMPTE 170M) below, from both `generate` and
  `convert` (`convert` used to only keep or lose the source's tag); `.ogv`
  cannot carry these tags, so it stays untagged, and wide-color or HDR sources
  keep their own tags.
- AAC audio bitrate scales with the channel count (64 kb/s per channel, at
  least 128 kb/s) in `generate`, `convert`, `attach` and `format`, so 5.1 is
  384 kb/s and its tone levels stay accurate.
- `.wav` files from `generate` and `format` are 24-bit, so a 1 kHz tone file
  always reads back as audio.
- `.mxf` audio is now 24-bit (`pcm_s24le`) for every MXF file, not only XDCAM.
- `.mpg`/`.mpeg` audio is MPEG Layer II (stereo at most) instead of AC-3; see
  Fixed below.
- The `broadcast-1080i` preset is now really interlaced, so it only works where
  interlaced video can be written (mp4, mov, ts, avi, mxf, mpg); `--preset
  broadcast-1080i -o x.mkv` now stops with a clear message (add `--progressive`
  to keep the preset with whole frames).
- The wizard only offers presets that can make the chosen file.

### Fixed

- `info`/`verify` lost the video stream (showed no video, 0x0) for some
  interlaced files when no separate probe tool was installed.
- `generate -o x.aac --audio-layout 7.1` failed with a raw error; a plain `.aac`
  file holds at most 6 channels, so 7.1 is now stopped up front (and not offered
  in the wizard).
- A file name or text with square brackets (such as `clip[1].mp4`) lost the
  brackets in messages, tables and the wizard; it now prints as typed.
- `.mpg`/`.mpeg` files longer than a few seconds had audio with a dropped,
  repeated frame (a timestamp written twice), which players can hear as a
  click. Their audio is now MPEG Layer II (`mp2`), which these files carry
  cleanly at any length. Layer II holds at most 2 channels, so 5.1 and 7.1 are
  no longer written into `.mpg`: `generate`/`attach` stop with a clear message,
  `convert`/`format` mix a surround source down to stereo (as for `.mp3`), and
  `--mono-tracks` still writes up to 8 separate tracks. For surround in an
  MPEG-2 file, use `.ts` or `.mxf`.

## [0.4.3] - 2026-11-30

### What's new

- **Safer captions: a `%` or `{` in your text stays your text.** Captions
  reading `50% off` or `{draft}` now burn in exactly as typed (the text is no
  longer read as a drawtext expression).

### Fixed

- Captions containing `%` failed outright on the newest bundled FFmpeg
  ("Stray %"), so `vidfix caption`, `convert --text` and `generate --text`
  wrote nothing for that text.

### Internal

- Every dependency moved to its current release (pydantic, typer, ruff, mypy,
  pytest, imageio-ffmpeg and the rest).

## [0.4.2] - 2026-10-31

### Fixed

- **Windows: every command that wrote a file crashed.** `vidfix generate`,
  `convert`, `caption` and the rest printed a green tick on success, which a
  console on a legacy code page cannot encode, so the command died with
  `UnicodeEncodeError: 'charmap' codec can't encode character '\u2713'`
  instead of reporting the file it had just written. The CLI now sets its own
  output streams to UTF-8.

### Internal

- New `tests/smoke/` and `tests/e2e/` layers run the real CLI against real
  files on every platform in CI. The existing tests drive the commands with
  the FFmpeg layer mocked, or call the Python functions directly; neither runs
  what a user runs, which is why the Windows crash above went unnoticed.

## [0.4.1] - 2026-10-19

### What's new

- **More exact: looping a clip to make it longer keeps its frame rate.**
  Stretching a 1-minute 29.97 fps clip to 5 minutes with loop now gives
  exactly 29.97 fps and 5:00, so `verify` passes.

### Fixed

- `convert --extend-mode loop` (and "loop" in the wizard) drifted the frame
  rate at every loop point (29.97 came out as 29.957). The output now keeps the
  source frame rate exactly.

## [0.4.0] - 2026-09-27

### What's new

- **Easier: no typing, just arrow keys.** Run `vidfix` and every question is a
  menu — move with ↑↓, press enter. Each choice says what it means
  ("stereo — left + right", "mp4 — plays everywhere"), questions are numbered,
  answers turn into ✓ lines, and a summary box lets you Run, Run & open, or
  Cancel before anything is written. Anything not in a list? Pick **other…**
  and type it.
- **Faster: long clips generate several times quicker.** A 60-second 1080p
  test clip: webm 28 s → 1.8 s, h265 21 s → 6 s, 4K 13 s → 7.5 s, h264
  3.1 s → 2.2 s — same exact fps, length and size.
- **Safer: files that would have come out broken are now made correctly or
  stopped with a clear one-line message.**

### Added

- Wizard picks with the arrow keys, and every choice carries a one-line meaning
  ("stereo — left + right"). Questions are numbered ("Step 3 ·"), and a summary
  box with Run / Run & open / Cancel comes before anything is written. Every
  question is a menu: input files from the current folder, the output file in
  every format the step can write (or your own name), fps / duration /
  resolution with "other…" for your own value, caption color and size, yes/no,
  and tick boxes for variants. A wrong typed value is caught right in the box.
  Without a real terminal (pipes, CI) the same lists are numbered — answer `2`,
  the name, or your own value.
- `--open` on `generate`, `convert`, `caption`, `attach`, `format` and
  `variants` opens the result when it's written.
- `.ogg`, `.opus` and `.aac` audio outputs (generate and format), up to 7.1.
- `python -m vidfix`.
- `vidfix --version`.
- `verify()` in Python takes the same spec forms as the CLI (`fps="29.97"`,
  `duration="2s"`, `res="720p"`).

### Changed

- `generate` is much faster for long clips: webm ~16x, h265 ~3x, h264 ~1.5x
  (quicker encoder settings for synthetic patterns; `convert` keeps its quality
  settings for real footage).
- `attach` re-encodes the video when stream-copying would break the file
  (burned subtitles, a codec the output can't hold, `.avi`/`.mpg` on either
  side) instead of refusing — e.g. an h264 clip can now go into `.webm`.
- Output folders that don't exist yet are created.
- `.mpg`/`.mpeg` now hold mpeg2 video only — h264 and h265 in them wrote
  broken timestamps.

### Fixed

- `attach` into or out of `.avi`/`.mpg`/`.mpeg`/`.wmv` wrote files with broken
  timing or dropped frames while reporting success.
- `attach --burn` into `.webm`/`.mxf`/`.mpg`/`.ogv` failed on the kept audio.
- Clear errors instead of raw FFmpeg output for: unknown caption color or size,
  caption start after end, a missing output folder, writing over the input file,
  a subtitle file that isn't one, attaching audio from a file with no audio,
  attaching/captioning/converting a file with no video, `format` from audio to a
  picture, and unreadable input files.
- `variants` checks every fps/resolution, the source, and the output folder
  before running anything (an output path that is a file used to crash).
- `verify` rejects negative tolerances.
- Wizard: re-asks a bad caption color on the spot, only offers format targets
  that fit the source, skips the channel question for a source with no audio,
  and requires at least one spec to verify.
- `preset list` shows aliases (`ndf25`) as "same as pal25".
- `info` called audio pulled out of an mp4 into `.ogg`/`.opus` an "mp4".

## [0.3.2] - 2026-08-15

### Changed

- License switched from PolyForm Internal Use 1.0.0 to MIT — vidfix may now be
  used, modified and redistributed by anyone for any purpose, commercial work
  included. Keep the copyright notice with any copy you pass on.

## [0.3.1] - 2026-08-11

### Fixed

- `attach` into `.mpg`/`.mpeg` wrote a file whose video was unreadable — the
  picture stream was copied in a flavour those containers can't describe, and
  players saw an audio-only file. The stream is now rewrapped on the way in, so
  the video plays.
- When the FFmpeg being used crashes while opening a file, `vidfix` says so and
  points at installing FFmpeg system-wide, instead of blaming the file with
  `not a recognizable media file`. (The FFmpeg that ships inside vidfix on Linux
  crashes on any `.ts` file it reads — writing them is unaffected.)
- `.mxf` output no longer accepts H.264. Those files muxed with broken
  timestamps on every path (`generate`, `convert --codec h264`, `attach`);
  `.mxf` now offers ProRes and MPEG-2, both of which come out clean, and asking
  for H.264 gives a one-line message instead of a damaged file.
- `caption` into `.webm` and `.mxf` failed outright: the audio was copied over
  untouched into a container that can't hold it. Audio is now re-encoded to
  whatever the output accepts, so captions land in every video format.
- `vidfix format` now converts audio to audio (`take.wav` → `take.flac`), which
  it used to refuse.
- `--audio silence` wrote a two-channel track while `--audio tone` wrote one, so
  switching between them quietly changed the channel count. Both are mono now.
- `vidfix format` on a file that isn't there says `File not found`, like every
  other command, instead of dumping a raw error.

## [0.3.0] - 2026-07-20

### Fixed

- `generate` and `convert` now produce every container, not just codecs that
  happen to mux in `.mp4`. The output extension picks a codec that actually
  plays in it — `.webm`→VP9/Opus, `.ogv`→Theora/Vorbis, `.mpg`→MPEG-2/AC-3,
  `.mxf`→MPEG-2/48 kHz PCM — so writing `-o clip.webm`/`.mxf`/`.ogv`/`.mpg`
  succeeds instead of failing with a raw FFmpeg error. Pass `--codec` to
  override.
- Impossible format/spec combinations now fail with a clear message instead of
  a cryptic FFmpeg dump — or, in one case, a silently broken file. Covered:
  a codec the container can't hold (e.g. `--codec h264` into `.webm`, or
  h265/ProRes into `.wmv`, which used to write an undecodable video stream);
  a surround layout past the format's ceiling (`.mp3`/`.mpg` are stereo/5.1
  bound); and a non-broadcast frame rate for `.mxf`.
- An output with no (or an unknown) extension — `-o mxf` — now stops up front
  with one line naming the valid formats, on every write command. In the
  wizard, answering the output prompt with just a format name (`mxf`) names
  the file for you; anything unusable re-prompts on the spot.
- GIF output through `generate`/`convert`/`caption`/`attach` (which would fail
  raw or make a broken file) now points to `vidfix format`, the command that
  does palette-correct GIFs. `caption` also picks the codec that fits the
  output container instead of always h264.
- A missing `--audio`/`--subs` file on `attach` errors as `File not found: …`
  instead of an FFmpeg dump.

### Added

- New `vidfix attach` command — mux existing audio file(s) and/or a subtitle
  file (.srt/.vtt) onto a video. Subtitles go in as a soft (toggle-able) track
  by default, or `--burn` them into the picture. The video is stream-copied
  (no quality loss) unless subtitles are burned in.
- `attach --audio` can be repeated to add several audio tracks at once
  (`--audio en.wav --audio hi.mp3`), one output track per file, on any video —
  your own or a `vidfix generate` clip. Containers that hold a single audio
  track (`.flv`) say so instead of failing cryptically, and `vidfix info` shows
  `… · N tracks` when a file carries more than one.
- `vidfix format` now extracts audio: give it a video input and a `.wav`/`.mp3`/
  `.m4a`/`.flac` output to pull the audio track out.
- Every command that writes a file now prints its full saved location.
- `convert` gained a unified `--audio keep|tone|silence|none`, matching
  `generate`'s audio types (silence-replacement is new). The old
  `--no-audio`/`--audio-tone` flags still work as aliases, and the wizard now
  asks the audio type when converting.
- Captions are no longer locked to the `caption` command: `generate` and
  `convert` gained the full caption suite (`--text`, `--position`, `--size`,
  `--color`, `--start`, `--end`), and `convert` also gained `--timecode`.
- Caption placement is now a 3×3 grid — `top-left`, `top`, `top-right`, `left`,
  `center`, `right`, `bottom-left`, `bottom`, `bottom-right` — everywhere a
  caption can be drawn.
- The wizard asks caption placement and colour whenever you add text, and its
  `variants` prompt now makes clear the shown values are editable examples.
- `mpeg2` and `theora` codecs; `format` accepts `.mxf`, `.mpg`, `.mpeg`,
  `.ogv`, `.flv`, `.wmv`, `.3gp` as targets.
- The wizard now offers only what the chosen output format can make: the codec
  list, audio-channel choices, and frame rate are limited to the container's
  real capabilities (with a note about what's left out), and the convert codec
  prompt gains an `auto` default that lets the container decide.
- The wizard's output-file prompt now lists the formats that fit what you're
  making (`formats: mp4, mov, mkv, mxf, webm, … — pick any`), so every container
  is discoverable instead of looking mp4-only.

## [0.2.1] - 2026-07-20

### Changed

- The wizard's first question now defaults to `generate` (listed first too).
- CI workflow token restricted to read-only contents (code-scanning fix).

## [0.2.0] - 2026-07-19

### Added

- `--audio-layout` on `generate` and `convert`: shape audio channels as `mono`,
  `stereo`, `5.1`, `7.1`, or `left`/`right` (tone in one channel of a stereo
  pair, for channel-identification checks).
- Audio-only generation: `vidfix generate -o tone.wav` (also `.mp3`, `.m4a`,
  `.flac`) produces a sound file with no video stream.
- Picture generation: `vidfix generate -o card.png` (also `.jpg`, `.jpeg`,
  `.webp`, `.bmp`, `.tiff`) produces a single-frame test card, with optional
  `--text` caption.
- `vidfix info` now reads audio-only files (shows `video: none`).
- Friendlier durations everywhere: `30 seconds`, `1min`, `2 hours`, `1:30 mins`.
- Wizard: generate asks video / audio-only / picture, prompts for audio mode and
  channels, lists presets with descriptions, and shows examples in every spec
  question; convert can remix audio channels.
- `vidfix info` reads still images without error (duration shown as 0).
- Wizard prompts always say what enter will do: `(preset: 29.97 — enter to
  keep, type to override)` when a preset sets the value, `(enter = keep
  source)` in convert, and normal visible defaults (`(5s)`, `(720p)`)
  everywhere else — no more ambiguous "skip".

### Changed

- `vidfix info` speaks plain language, technical value in brackets:
  `type: mp4 video` instead of `container`, durations as `5.01 seconds` /
  `1m 30s (90.00 seconds)`, resolutions as `720p (1280x720)`, color formats
  as `standard (yuv420p)`, audio channels as `mono` / `stereo (left+right)` /
  `5.1 surround` / `7.1 surround` instead of `2ch`, and sound quality as
  `normal quality (44100 Hz)` / `high quality` / `low quality`
  (`--json` output unchanged).

### Removed

- The pass/fail table `generate` printed after writing a file; check results
  with `vidfix info` or `vidfix verify` instead.

### Fixed

- Wizard prompts with no default no longer show an empty `()` after the label.
- Explicit `--fps` alongside a drop-frame preset (e.g. `--preset df30 --fps 30
  --timecode`) no longer errors; the timecode counting follows the actual rate.

## [0.1.2] - 2026-07-18

### Changed

- Refreshed README (zero-syntax quick start front and center) and packaging
  keywords.

## [0.1.1] - 2026-07-18

### Changed

- Polished package metadata and README wording.

## [0.1.0] - 2026-07-18

### Added

- `vidfix convert` — transform videos to exact fps/duration/resolution/codec with
  stream-copy fast path for trims, `--smooth` motion interpolation, `--extend-mode
  freeze|loop`, aspect-preserving pad (or `--stretch`), `--no-audio`, `--audio-tone`,
  `--precise`.
- `vidfix generate` — synthetic test videos from FFmpeg lavfi sources: smpte,
  color-bars, testsrc, gradient, solid:COLOR patterns; tone/silence/no audio;
  `--timecode` real SMPTE timecode burn-in (drop-frame `HH:MM:SS;FF` with
  semicolon, non-drop with colon); `--text` caption burn-in.
- `vidfix caption` — burn text onto existing videos: positions top/center/bottom,
  `--start`/`--end` time window.
- `vidfix verify` — assert fps/duration/resolution/codec with tolerances; rich
  pass/fail table or `--json`; exit 0/1 for CI.
- `vidfix info` — metadata via system ffprobe (JSON) or `ffmpeg -i` banner
  fallback; friendly container names ("mp4 (major_brand: isom)").
- `vidfix format` — convert any picture or video to any format (image↔image,
  video→any container, palette-optimized GIFs, first-frame thumbnails).
- `vidfix variants` — parallel cartesian product of fps x resolution variants.
- Interactive wizard — bare `vidfix` walks through action/file/preset/specs
  step-by-step, prints the equivalent command, then runs it.
- Presets: built-in broadcast rate family `df30`, `df60`, `ndf30`, `ndf60`,
  `pal25` (alias `ndf25`), `pal50`, `film24`, `film23976`, plus
  `broadcast-1080i`, `web-720p` (drop-frame rates as exact rationals); user
  presets in `~/.config/vidfix/presets.yaml`; `vidfix preset list|show`.
- Typed Python API: `convert`, `generate`, `verify`, `probe`, `to_format`.
- Bundled FFmpeg via imageio-ffmpeg — no system install needed.

[0.2.1]: https://github.com/gouravrana7/vidfix/releases/tag/v0.2.1
[0.2.0]: https://github.com/gouravrana7/vidfix/releases/tag/v0.2.0
[0.1.2]: https://github.com/gouravrana7/vidfix/releases/tag/v0.1.2
[0.1.1]: https://github.com/gouravrana7/vidfix/releases/tag/v0.1.1
[0.1.0]: https://github.com/gouravrana7/vidfix/releases/tag/v0.1.0
