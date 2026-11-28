// Sous Chef scale firmware: ESP32 + HX711 + load cell.
//
// Hardware glue only. All decisions (commands, calibration math, sanity checks, stability,
// JSON formatting) live in lib/scale_core/scale_core.h, which is unit-tested natively.
// Protocol: docs/scale_protocol.md. Wiring and calibration: docs/hardware.md.
#include <Arduino.h>
#include <HX711.h>
#include <Preferences.h>
#include <esp_task_wdt.h>

#include "scale_core.h"

#ifndef HX711_DOUT_PIN
#define HX711_DOUT_PIN 16
#endif
#ifndef HX711_SCK_PIN
#define HX711_SCK_PIN 4
#endif
// 10 for the common green breakout (RATE pin tied to GND); 80 if RATE is pulled to VCC.
#ifndef HX711_SPS
#define HX711_SPS 10
#endif
#ifndef SCALE_CAPACITY_G
#define SCALE_CAPACITY_G 5000
#endif

static const uint32_t BAUD = 115200;
static const uint32_t WDT_TIMEOUT_S = 5;
// At 80 SPS average 4 samples, so the host always sees 10-20 lines per second.
static const int DECIMATE = HX711_SPS >= 80 ? 4 : 1;
// A missing or unpowered HX711 never pulls DOUT low; give up after a few sample periods.
static const uint32_t READY_TIMEOUT_MS = (4000 / HX711_SPS) > 100 ? (4000 / HX711_SPS) : 100;
static const uint32_t CAL_MAGIC = 0x53435331;  // "SCS1"

class PrefsStore : public scale_core::CalStore {
 public:
  bool load(scale_core::Calibration* out) override {
    prefs_.begin("scale", true);
    bool ok = prefs_.getUInt("magic", 0) == CAL_MAGIC &&
              prefs_.getBytesLength("cal") == sizeof(scale_core::Calibration);
    if (ok) prefs_.getBytes("cal", out, sizeof(scale_core::Calibration));
    prefs_.end();
    return ok;
  }
  void save(const scale_core::Calibration& c) override {
    prefs_.begin("scale", false);
    prefs_.putBytes("cal", &c, sizeof(c));
    prefs_.putUInt("magic", CAL_MAGIC);
    prefs_.end();
  }
  void clear() override {
    prefs_.begin("scale", false);
    prefs_.clear();
    prefs_.end();
  }

 private:
  Preferences prefs_;
};

static HX711 hx;
static PrefsStore store;
static scale_core::ScaleCore* core = nullptr;
static scale_core::LineReader reader;
static char out[192];

static void emit(int n) {
  if (n > 0) Serial.println(out);
}

void setup() {
  Serial.begin(BAUD);
  esp_task_wdt_init(WDT_TIMEOUT_S, true);  // reboot if the loop ever hangs
  esp_task_wdt_add(nullptr);
  hx.begin(HX711_DOUT_PIN, HX711_SCK_PIN, 128);  // channel A, gain 128
  static scale_core::ScaleCore c(&store, SCALE_CAPACITY_G, HX711_SPS);
  core = &c;
  emit(core->hello(out, sizeof(out)));
}

void loop() {
  esp_task_wdt_reset();
  while (Serial.available() > 0) {
    if (reader.push((char)Serial.read())) emit(core->on_command(reader.line(), out, sizeof(out)));
  }
  int64_t sum = 0;
  for (int i = 0; i < DECIMATE; i++) {
    if (!hx.wait_ready_timeout(READY_TIMEOUT_MS, 1)) {
      emit(core->on_missing(out, sizeof(out)));
      esp_task_wdt_reset();
      delay(500);  // keep retrying slowly; the host sees one error line per outage
      return;
    }
    long raw = hx.read();
    // Pass clipped codes straight through so the core reports saturation.
    if (raw >= scale_core::RAW_MAX || raw <= scale_core::RAW_MIN) {
      sum = (int64_t)raw * DECIMATE;
      break;
    }
    sum += raw;
  }
  emit(core->on_sample((int32_t)(sum / DECIMATE), millis(), out, sizeof(out)));
}
