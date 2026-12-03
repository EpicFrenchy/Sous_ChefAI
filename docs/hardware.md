# Scale hardware

The scale is a load cell under the mixing bowl, read by an HX711 24-bit ADC and an ESP32 that
streams readings to the host over USB (`docs/scale_protocol.md`). Everything in the backend also
runs without it: `SimulatedScale` stands in for tests, the console and the dashboard.

> **Status: written before any hardware was assembled.** The firmware compiles for the ESP32 and
> its logic is unit-tested natively, but no part of this page has been checked on a real board
> yet. Numbers below are typical datasheet or community values, marked approximate. The manual
> checklist at the end is how to verify it.

## Parts (about US$15–25 total)

| Part | Typical choice | Notes |
|---|---|---|
| Microcontroller | ESP32-WROOM-32 DevKitC (or any ESP32 dev board with a USB-serial chip: CP2102, CH340 or CH9102) | 3.3 V logic. Install the USB-serial driver for your OS if the port doesn't appear. |
| ADC | HX711 breakout ("green board") | 24-bit, channel A at gain 128. Most cheap boards tie RATE to GND, giving 10 samples/s. SparkFun's and some others have a RATE jumper for 80 samples/s. |
| Load cell | 5 kg straight-bar (aluminium, four wires, about 1.0 mV/V rated output) | 5 kg covers a heavy bowl plus ingredients. A 3 kg cell gives a little more resolution if your bowl is light; a 10 kg cell loses resolution. |
| Platform and base | Two rigid plates, e.g. 6–10 mm plywood, acrylic or aluminium, about 20 × 20 cm | Stiffness matters more than material. |
| Spacers and screws | Two spacers (about 5 mm) and screws matching the cell's threaded holes (usually M4 or M5 on 5 kg cells) | Spacers make room for the bar to bend. |
| Cable | USB data cable (not charge-only) | |

## Wiring

| HX711 pin | Connects to | Notes |
|---|---|---|
| VCC | ESP32 **3V3** | See "3.3 V notes" below. |
| GND | ESP32 GND | |
| DT (DOUT) | ESP32 **GPIO16** | Data out from the HX711. Set by `HX711_DOUT_PIN` in `platformio.ini`. |
| SCK (PD_SCK) | ESP32 **GPIO4** | Clock from the ESP32. Set by `HX711_SCK_PIN`. |
| E+ | Load cell red | Excitation +. |
| E− | Load cell black | Excitation −. |
| A− | Load cell white | Signal −. |
| A+ | Load cell green | Signal +. |

Load cell wire colours vary between vendors. If the reading **decreases** when you press on the
platform, swap A+ and A−, or leave it: the firmware handles a negative scale factor. If the
reading barely changes or saturates, check the cell's datasheet for which pair is excitation.

GPIO16 and GPIO4 avoid the ESP32 strapping pins (0, 2, 5, 12, 15) and the input-only pins
(34–39, which cannot drive SCK). Any other free general-purpose pair works; change the build
flags to match.

### 3.3 V notes
- Power the HX711 from **3.3 V**, not 5 V. ESP32 inputs are **not 5 V tolerant**, and an HX711
  powered at 5 V drives DOUT at 5 V.
- At 3.3 V the bridge excitation is lower, so a gram produces fewer counts than at 5 V. With a
  1 mV/V cell, 5 kg full scale is about 3.3 mV of signal, still well inside the ±20 mV range of
  gain 128 (approximate figures). Calibration takes care of the exact factor.
- Some HX711 boards have a separate VCC (analog) and VDD (digital) pin; tie both to 3.3 V.
- Keep the four load-cell wires short and twisted together; long loose wires pick up noise.

## Mechanical build
1. Mount the bar as a **cantilever**: bolt one end to the base with a spacer under it, and the
   other end to the platform with a spacer above it. Only the two end blocks touch anything.
2. Follow the arrow on the bar: it points in the direction the load pushes (downwards).
3. Leave the thin middle of the bar (where the strain gauges are, usually under white epoxy)
   free. Don't let wires, glue or the platform touch it.
4. Center the bar under the platform, and put the bowl in the middle of the platform. Off-centre
   loads twist the bar and read slightly differently.
5. Strain-relieve the cell's cable on the base so tugging it doesn't pull on the gauges.
6. Overload protection: a 5 kg cell typically tolerates about 120–150% of its rating before
   permanent damage (check the datasheet). A stop screw under the free end, set a millimetre or
   so below the platform, prevents leaning on it from bending the bar.
7. Keep the scale away from the oven and stove. Heat and steam cause drift (see limitations).
8. Use rubber feet on the base so it doesn't rock on an uneven counter.

## Flashing
```bash
pio run -d firmware -e esp32dev -t upload
```
Use `-e esp32dev_80sps` for an 80 SPS module. Then watch the stream:
```bash
pio device monitor -d firmware
```
You should see a `hello` line followed by readings. `"g":null,"uncal":true` is normal until you
calibrate. `{"err":"HX711_NOT_FOUND"}` means the ESP32 cannot talk to the HX711: check VCC, GND,
DT and SCK, and the pin numbers in `platformio.ini`.

## Calibration
The Python CLI does this interactively (`cd backend && uv run python -m app.sensors.cli
calibrate`). The steps by hand, in the serial monitor, are:

1. **Warm up**: power on and wait 10–15 minutes. Readings drift while the HX711 and the cell
   warm up.
2. **Zero**: empty platform (no bowl). Send `TARE`. Wait for `{"ack":"TARE","ok":true,...}`.
   `NOT_STABLE` means something is still moving; wait a second and retry.
3. **First point**: put a known weight in the middle of the platform. Good references:
   - a calibration weight (500 g or 1 kg);
   - water weighed on another trusted scale;
   - an unopened package whose label weight you trust (less accurate: ±a few percent).

   Send `CAL:<grams>`, for example `CAL:500`. The reply has the scale factor.
4. **Second point (optional, recommended)**: use a weight at least 1.5× different, ideally near
   the heaviest you'll weigh (for example 2000 g), and send `CAL:2000`. The reply says
   `"points":2`. A two-point fit also corrects a slightly wrong zero.
5. **Check**: remove the weight, send `TARE`, and weigh something else you know. Expect agreement
   within about 1–2 g for loads under 1 kg.
6. The calibration is stored in the ESP32's flash (`Preferences`, namespace `scale`) and survives
   reboots. `GET_CAL` shows it; `RESET_CAL` clears it.

Error replies (`NO_LOAD`, `CAL_OUT_OF_RANGE`) usually mean the weight wasn't on the platform when
you sent the command, the wiring is wrong, or the bar is touching something.

## Limitations (be honest about these)
- **Resolution**: expect about **1 g** in practice with a 5 kg cell after the host's filtering.
  Individual raw samples are noisier. The engine doesn't weigh amounts under 5 g at all; it asks
  for a voice confirmation (`EngineConfig.confirm_below`).
- **Temperature drift**: both the HX711 and the cell drift with temperature, typically a few
  grams per few degrees on cheap parts (approximate). Steam from a kettle or heat from the oven
  makes it worse. The host re-zeros at each step (it measures deltas from a per-step tare) and
  compensates slow drift while the reading is stable, which hides most of it.
- **Creep**: under a constant load, the reading of an aluminium cell keeps changing slowly, on
  the order of 0.02–0.05% of capacity over 30 minutes (about 1–2.5 g on a 5 kg cell;
  approximate). It matters for long steps, not for a pour.
- **Warm-up**: readings drift for the first 10–15 minutes after power on.
- **Bumps and leaning**: pressing on the platform, stirring hard or leaning on the counter reads
  as weight. The host filters short spikes and detects the bowl being lifted, but stirring
  forces still disturb the reading during a mixing step.
- **Vibration**: a stand mixer on the same counter adds noise; the host's stability detector
  waits for it to settle.
- **Not food-safe by itself**: put the bowl on the platform; don't pour onto it directly.

## Manual hardware checklist
None of these steps has been run yet: no hardware was available while the code was written.
Each says what to check and what result to expect.

**Scale**
1. **Build and flash**: `pio run -d firmware -e esp32dev -t upload`, then `pio device monitor -d firmware`. Expect a `hello` line, then `"uncal":true` readings at 10 per second.
2. **Missing chip**: unplug the HX711's DT wire. Expect exactly one `{"err":"HX711_NOT_FOUND"}` and no zero readings. Reconnect it: expect a reading with `"recovered":true`.
3. **Port detection**: `cd backend && uv run python -m app.sensors.cli ports` lists the board (CP210x 10C4:EA60 or CH340 1A86:7523). `... cli info` connects without `--port`.
4. **Calibration**: after 10–15 minutes of warm-up, run `... cli calibrate`. Zero the empty platform, add a known 500 g, then optionally 2000 g. `GET_CAL` should show `points: 2` and a scale factor in the hundreds of counts per gram.
5. **Accuracy and stability**: run `... cli monitor`. A known weight should read within about 1–2 g, and "STABLE" should appear within about a second of setting it down. Leave it for 10 minutes and note the drift; compensation should keep net within about 1 g.
6. **Bump and lift**: press the bowl briefly; no pour events should appear. Lift the bowl and put it back; expect `BowlLifted` then `BowlReplaced`.
7. **Unplug USB mid-stream**: within 1.5 s expect "no data", then reconnection with backoff when it's plugged back in. `info` shows `reconnects: 1`.
8. **Pour to target (acceptance)**:
   1. Run `make sensors-dev SIM=0` with `SOUS_CHEF_CAMERA=0`, open http://localhost:8000/sensors.html and press Start.
   2. Hold up the flour container, then pour.
   3. Expect progress, a falling ETA and "Stop." within the step's tolerance. Note how many grams you overshoot after hearing "Stop".

**Camera and markers**

9. Print `tools/make_tags.py --size-mm 50` at 100% and measure the black square: 50 mm.
10. **Recognition (acceptance)**: run `uv run python -m app.vision.markers_cli --camera 0`. Hold the flour container where you cook. It should be presented within 1–2 s, and the reported size should be at least 50 px. Show sugar while flour is expected; the dashboard should say "That's granulated sugar. Please get the all-purpose flour." once.
11. **Glare and angle**: try under the hood light, tilted 45°, and moving. Note any failures (`docs/markers.md` expects full glare to fail).
12. **Camera loss**: cover or unplug the camera during a container step. Expect "I can't see the camera..." once; "continue" then starts a weighed pour.

**Mixing (heuristic)**

13. Record at least 5 videos of one mixing step from the real camera position into `data/mixing_videos/`. Label them with `python -m app.vision.tune_mixing serve`, then run `tune --recipe ... --step ... --write`. Report the leave-one-out error from `docs/mixing_tuning_report.md`.
14. Mix with the tuned parameters on the dashboard. Note when "This looks mixed" is suggested compared with your own judgement, and try a lighting change mid-mix.

**Whole session and logs**

15. Run a full cookie session with `SESSION_LOG_DIR` set, or a live session with a log. Then run `python -m app.storage.replay --signals <log>`; expect "SIGNALS: OK" and "replayed identically".
16. Save one scale recording (`cli monitor --record`) and one container video as `data/fixtures/e2e/` (see `tests/scenarios/test_e2e_sensors.py`) to turn on the recorded end-to-end test.
