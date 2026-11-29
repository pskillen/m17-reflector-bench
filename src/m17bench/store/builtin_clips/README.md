# Built-in clips

Headerless Codec 2 3200 bitstreams: 8 bytes per 20 ms frame, two frames per M17 stream payload. `m17bench clip ls`
lists them; `builtin:NAME` names one.

| File                      | Clip                   | Length | Source                                                              |
| ------------------------- | ---------------------- | ------ | ------------------------------------------------------------------- |
| `test_transmission.c2`    | `test_transmission`    | 2.08 s | c2fx 0.2.1 `vectors/test_transmission.c2`                           |
| `ten_second_countdown.c2` | `ten_second_countdown` | 10.8 s | c2fx 0.2.1 `vectors/ten_second_countdown.c2`                        |
| `tone.c2`                 | `tone`                 | 3 s    | 1 kHz sine at -6 dBFS, `scripts/make_builtin_clips.py`, `c2fx_enc`   |
| `sweep.c2`                | `sweep`                | 5 s    | linear 300 to 3000 Hz sweep at -6 dBFS, same script                 |
| `silence.c2`              | (none)                 | 20 ms  | one steady-state frame (the third) of c2fx 0.2.1 `vectors/silence.c2` |

`silence.c2` is not a clip: it is `SILENCE_FRAME`, used to pad an odd frame count and to fill a missing frame.

## Licences and attribution

- c2fx (<https://github.com/pskillen/c2fx>) is MIT-licensed, copyright 2026 The c2fx Authors. Its `vectors/` files
  are the output of upstream Codec 2 tools run as black boxes on its own inputs.
- The spoken phrases in `test_transmission` and `ten_second_countdown` are synthesised speech from RadioFoundry,
  MIT-licensed, copyright 2026 The RadioFoundry Authors (as attributed in c2fx's `REUSE.toml` and `NOTICE`).
- `tone.c2` and `sweep.c2` are made by this project's `scripts/make_builtin_clips.py` (MIT, like the rest of
  m17bench). They are bitstreams, not code, but c2fx's own `NOTICE` says its quantiser table values come from Codec 2
  (LGPL-2.1) and that an MIT grant from the Codec 2 authors "has not yet been requested": the MIT statement above
  covers this project's script, not that question. See c2fx's `NOTICE` before redistributing the clips. Rebuild them with `uv run python scripts/make_builtin_clips.py /path/to/c2fx/build`.
