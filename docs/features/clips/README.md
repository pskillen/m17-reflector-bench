# Clips

**Status:** shipped as a store, the offline `m17bench clip` command and the HTTP API (the web view's Send screen):
clips from WAV, Codec 2, payload files, recordings and four built-ins, listed, uploaded and previewed. Clips do not transmit; sending one comes with the send path
(through the [transmit guard](../transmit/README.md)).

A clip is what the bench can send: a list of 16-byte M17 voice payloads, each two 8-byte Codec 2 3200 frames (earlier
first), 40 ms per payload. A clip is stored once by content.

## Sources

| Source | Command | What happens |
| ------ | ------- | ------------ |
| WAV | `clip add FILE.wav [--no-normalise]` | Read (16/24/32-bit integer or float, mono or stereo, mixed to mono), resampled to 8 kHz, peak-normalised to -3 dBFS unless `--no-normalise`, padded with silence to whole 40 ms, then encoded with the first [encoder](../codecs/README.md) found. With c2fx, the encoder's start-up frame is dropped and one extra frame of zeros drains the last real frame. No encoder: exit 2 with `no encoder: ...` |
| Codec 2 | `clip add FILE.c2` | 8-byte frames, with or without the 7-byte header `c2enc` writes (a file whose length is 7 more than a multiple of 8 has its first 7 bytes dropped); any other remainder is refused. An odd frame count gets one silence frame |
| Payloads | `clip add FILE.bin` | 16 bytes per stream frame, as is; a length that is not a multiple of 16 is refused |
| Recording | `clip add rec:ID [--gaps skip\|silence]` | The recording's voice payloads in slot order (repeats once, trailers left out). A missing or CRC-failed slot is left out (`skip`, the default) or two silence frames (`silence`) |
| Built-in | `builtin:NAME` | Shipped with the package (below); stored on first use |

Files over **20 MB** are refused before they are read. A file that cannot be parsed is refused with the reason in plain
words (exit 2).

## Built-ins

| Name | Length | What it is |
| ---- | ------ | ---------- |
| `test_transmission` | 2.08 s | A synthesised spoken phrase, from c2fx 0.2.1 `vectors/` (MIT; the phrase is from RadioFoundry, MIT) |
| `ten_second_countdown` | 10.8 s | A synthesised spoken countdown, same source |
| `tone` | 3 s | 1 kHz sine at -6 dBFS before encoding |
| `sweep` | 5 s | Linear sweep from 300 Hz to 3000 Hz at -6 dBFS before encoding |

`tone` and `sweep` are made by `scripts/make_builtin_clips.py` with `c2fx_enc`; anyone can rebuild them. Sources and
licences are in `src/m17bench/store/builtin_clips/README.md`. The same folder holds `silence.c2`, one steady-state
Codec 2 silence frame used for padding and gaps.

## Ids

A clip's id is the SHA-256 of its payloads joined, in hex. The same payloads added twice are one clip, and the first
card (its name and source) is kept. Commands take the full id or a prefix of 8 or more hex digits (refused when it
matches more than one), `builtin:NAME`, or `rec:ID` (which stores the recording as a clip with gaps skipped).

## Preview

`m17bench clip preview ID|builtin:NAME [-o out.wav] [--decoder NAME]` decodes a clip back to a WAV, so you can hear
exactly what would go out on air (after Codec 2), not the file you started from.

Over HTTP, `GET /api/clips/<spec>/preview.wav[?decoder=NAME]` answers the same decode as `audio/wav` (409 when no
decoder is found).

## Over HTTP

The daemon serves the same store ([API](../../reference/api.md#routes)): `GET /api/clips` lists the cards,
`POST /api/clips?name=FILE` stores an uploaded file (the raw file as the body, no form encoding; the same suffix
rules and 20 MB limit, enforced while reading, 413 over it; a WAV is encoded with the first encoder found, 400 with
none), and `POST /api/clips/from-recording` makes a clip of a recording. None of them sends anything, so all work from
the [public URL](../public-access/README.md). The web view's [Send screen](../web/README.md#screens) uses them.

`m17bench clip ls` lists the built-ins first (whether used yet or not), then stored clips, newest first. All `clip`
commands work on `<data>/clips` directly; no daemon is needed. Layout: [recording format](../../reference/recording-format.md#clips-on-disk).
