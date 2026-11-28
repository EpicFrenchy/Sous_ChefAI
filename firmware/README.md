# Scale firmware (ESP32 + HX711)

Streams load-cell readings as newline-delimited JSON over USB serial at 115200 baud and accepts
`TARE`, `CAL:<grams>`, `GET_CAL`, `RESET_CAL` and `PING`. Protocol: `docs/scale_protocol.md`.
Parts, wiring, calibration and limitations: `docs/hardware.md`.

| Path | What |
|---|---|
| `lib/scale_core/scale_core.h` | All logic: command parser, calibration math and sanity checks, saturation and plausibility, stability window, JSON output. No Arduino dependency. |
| `src/main.cpp` | Hardware glue: HX711 reads with a ready timeout, watchdog, Preferences storage, Serial. |
| `test/test_scale_core.cpp` | Native unit tests of the core (plain g++). |
| `platformio.ini` | `esp32dev` (10 SPS boards) and `esp32dev_80sps` environments. |

```bash
make fw-test        # native tests of the core, from the repo root (needs only g++)
make fw-build       # compile for the ESP32 (needs PlatformIO: `uv tool install platformio`)
pio run -d firmware -e esp32dev -t upload   # flash
```

The backend never depends on this firmware: `app.sensors` has a simulator behind the same
interface, and all tests run without hardware.
