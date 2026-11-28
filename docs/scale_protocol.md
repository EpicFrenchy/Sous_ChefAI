# Scale serial protocol (version 1)

The scale firmware (`firmware/`) and the host driver (`backend/app/sensors/serial_scale.py`) talk
over USB serial at **115200 baud, 8N1**. Every message in both directions is one line of text
ended by `\n` (the firmware also accepts `\r` or `\r\n`). The firmware sends compact JSON objects,
one per line; the host sends plain-text commands.

The pure logic behind every message is in `firmware/lib/scale_core/scale_core.h` and is covered by
native tests (`make fw-test`). If you change this document, change that header, its tests and the
Python parser together.

## Firmware → host

### Boot banner
Sent once after reset.
```json
{"hello":"sous-chef-scale","fw":"0.1.0","proto":1,"sps":10,"cal":true}
```
`sps` is the HX711 sample rate the build was made for (10 or 80). `cal` says whether a
calibration was loaded from flash.

### Reading
One line per output sample, **10 Hz** on the common breakout (RATE pin tied to GND, 10 SPS) or
**20 Hz** on an 80 SPS module (4 samples averaged per line).
```json
{"t":123456,"g":512.3,"raw":315080,"stable":true}
```
| Field | Type | Meaning |
|---|---|---|
| `t` | integer | `millis()` since boot. Wraps after about 49.7 days; the host uses its own clock for timing and `t` only for gaps and ordering. |
| `g` | number or `null` | Grams, one decimal, relative to the last `TARE`. `null` when uncalibrated or saturated: the firmware never invents a value. |
| `raw` | integer | Averaged HX711 counts (24-bit signed). Always present, so the host can log and re-derive. |
| `stable` | bool | The standard deviation of the last 8 samples is at most 0.8 g. A coarse firmware-side hint; the host runs its own stability filter. |
| `sat` | `true`, optional | The ADC clipped (raw at ±2^23). The load is outside the input range or a wire is loose. |
| `uncal` | `true`, optional | No valid calibration yet; only `raw` is meaningful. |
| `implausible` | `true`, optional | The magnitude exceeds 1.5× the configured capacity (5000 g by default). Usually overload, a wrong calibration or a wiring fault. |
| `recovered` | `true`, optional | First reading after an `HX711_NOT_FOUND` outage. |

### Errors that are not replies
```json
{"err":"HX711_NOT_FOUND"}
```
The HX711 did not signal "data ready" within the timeout (400 ms at 10 SPS, 100 ms at 80 SPS).
Sent **once per outage**, then the firmware retries every 0.5 s without streaming readings. It
never streams zeros for a missing chip. The next good reading carries `"recovered":true`.

### Acknowledgements
Every command gets exactly one reply line with `ack` set to the command name and `ok` a bool.
Failures carry `err`:
```json
{"ack":"TARE","ok":true,"offset":100231}
{"ack":"CAL","ok":true,"scale":420.1375,"offset":100231,"points":1}
{"ack":"CAL","ok":false,"err":"NOT_STABLE"}
{"ack":"GET_CAL","ok":true,"offset":100231,"scale":420.1375,"points":2,"valid":true}
{"ack":"RESET_CAL","ok":true}
{"ack":"PING","ok":true,"fw":"0.1.0","proto":1,"sps":10,"cal":true}
```
Readings keep streaming while a command is processed, so the host matches replies by `ack`, not
by position. A line that is not a known command is answered with `"ack":"NONE"` and
`UNKNOWN_COMMAND` (or `BAD_ARGUMENT` for a malformed `CAL:`).

`data/fixtures/scale/firmware_lines.txt` is a test vector of every line kind, printed by the real
C++ core (`make fw-vector`). `make fw-test` fails if the core's output drifts from it, and the
Python parser tests read the same file.

## Host → firmware

| Command | Effect | Preconditions |
|---|---|---|
| `PING` | Replies with firmware and protocol versions. The host uses it to recognize the scale during port auto-detect. | none |
| `TARE` | Sets zero to the mean of the last 8 raw samples and saves it to flash. | a sample has arrived, not saturated, stable window |
| `CAL:<grams>` | With a known weight on the platform, computes counts per gram. The first `CAL` is a one-point calibration against the current zero (send `TARE` first, platform empty). A second `CAL` whose weight differs from the first by at least 1.5× makes a two-point fit (slope and offset), which also corrects a slightly wrong zero. Saved to flash. | `10 ≤ grams ≤ 20000`, stable, the load changes the reading by at least 500 counts, resulting scale within 20 to 100000 counts/g in magnitude |
| `GET_CAL` | Reports the stored calibration. | none |
| `RESET_CAL` | Forgets the calibration (flash cleared). Readings become `"g":null,"uncal":true`. | none |

Commands are case-insensitive and at most 39 characters. Blank lines are ignored without a reply.

## Error codes

| Code | When |
|---|---|
| `UNKNOWN_COMMAND` | Not one of the commands above. |
| `BAD_ARGUMENT` | `CAL:` without a number, with trailing characters, or NaN. |
| `CAL_OUT_OF_RANGE` | `CAL` weight outside 10–20000 g, or the computed scale is implausible (wrong gain, wrong wiring, the weight was not really on the platform). |
| `NO_LOAD` | `CAL` but the reading moved less than 500 counts from zero (or from the first point). |
| `NOT_STABLE` | `TARE`/`CAL` while the reading is still moving or before 8 samples have arrived. Wait and retry. |
| `NOT_CALIBRATED` | Reserved for commands that need a calibration. |
| `HX711_NOT_FOUND` | The ADC is not responding (unplugged, unpowered, wrong pins). |
| `SATURATED` | `TARE`/`CAL` while the ADC is clipped. |
| `LINE_TOO_LONG` | A command line longer than the buffer. |

## Rates and timing
- The green HX711 breakout ties RATE to GND: **10 samples/s**. Boards with a RATE jumper (or a
  rewired pin) give **80 samples/s**; build the `esp32dev_80sps` environment, which averages 4
  samples per line for 20 lines/s with lower noise.
- 80 SPS is noisier per sample than 10 SPS (the chip's internal filtering is shorter), so 80 SPS
  mainly helps responsiveness near a pour target.
- The host treats more than 1.5 s without a line as a disconnect (`ScaleDisconnected`).
- A task watchdog reboots the ESP32 if the loop stalls for 5 s; the host sees a new banner.
