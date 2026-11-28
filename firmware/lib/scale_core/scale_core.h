// scale_core.h: hardware-free logic for the Sous Chef scale firmware.
//
// Everything here is plain C++11 with no Arduino dependency, so it compiles on the ESP32 and
// natively with g++ for unit tests (firmware/test). main.cpp only reads the HX711, keeps time,
// talks to Serial and stores calibration in Preferences; all decisions are made here.
//
// Wire protocol: docs/scale_protocol.md (newline-delimited JSON, 115200 baud).
#pragma once

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

namespace scale_core {

static const char* const FW_VERSION = "0.1.0";
static const int PROTOCOL_VERSION = 1;

// HX711 output is 24-bit two's complement; these are the clipping codes.
static const int32_t RAW_MAX = 0x7FFFFF;
static const int32_t RAW_MIN = -0x800000;

// Calibration sanity limits.
static const float CAL_MIN_GRAMS = 10.0f;      // a lighter reference is too noisy to calibrate on
static const float CAL_MAX_GRAMS = 20000.0f;   // well past any kitchen load cell
static const int32_t CAL_MIN_DELTA = 500;      // counts of change a real load must produce
static const float SCALE_MIN_ABS = 20.0f;      // counts per gram; outside this the wiring is wrong
static const float SCALE_MAX_ABS = 100000.0f;
static const float TWO_POINT_MIN_RATIO = 1.5f; // second point must differ from the first by 1.5x

// Stability window (in samples) and threshold (grams standard deviation).
static const int STABLE_WINDOW = 8;
static const float STABLE_STD_G = 0.8f;

enum class Err {
  OK = 0,
  UNKNOWN_COMMAND,
  BAD_ARGUMENT,
  NOT_STABLE,
  NO_LOAD,
  CAL_OUT_OF_RANGE,
  NOT_CALIBRATED,
  HX711_NOT_FOUND,
  SATURATED,
  LINE_TOO_LONG,
};

inline const char* err_name(Err e) {
  switch (e) {
    case Err::OK: return "OK";
    case Err::UNKNOWN_COMMAND: return "UNKNOWN_COMMAND";
    case Err::BAD_ARGUMENT: return "BAD_ARGUMENT";
    case Err::NOT_STABLE: return "NOT_STABLE";
    case Err::NO_LOAD: return "NO_LOAD";
    case Err::CAL_OUT_OF_RANGE: return "CAL_OUT_OF_RANGE";
    case Err::NOT_CALIBRATED: return "NOT_CALIBRATED";
    case Err::HX711_NOT_FOUND: return "HX711_NOT_FOUND";
    case Err::SATURATED: return "SATURATED";
    case Err::LINE_TOO_LONG: return "LINE_TOO_LONG";
  }
  return "UNKNOWN";
}

enum class Cmd { NONE, TARE, CAL, GET_CAL, RESET_CAL, PING };

inline const char* cmd_name(Cmd c) {
  switch (c) {
    case Cmd::TARE: return "TARE";
    case Cmd::CAL: return "CAL";
    case Cmd::GET_CAL: return "GET_CAL";
    case Cmd::RESET_CAL: return "RESET_CAL";
    case Cmd::PING: return "PING";
    case Cmd::NONE: return "NONE";
  }
  return "NONE";
}

struct Parsed {
  Cmd cmd;
  float arg;
  Err err;
};

// Parse one command line (without the newline). Case-insensitive; surrounding spaces ignored.
inline Parsed parse_command(const char* line) {
  Parsed p = {Cmd::NONE, 0.0f, Err::OK};
  char buf[40];
  size_t n = 0;
  while (*line == ' ' || *line == '\t') line++;
  for (; *line && n < sizeof(buf) - 1; line++) {
    char c = *line;
    if (c >= 'a' && c <= 'z') c = (char)(c - 'a' + 'A');
    buf[n++] = c;
  }
  if (*line) {
    p.err = Err::LINE_TOO_LONG;
    return p;
  }
  while (n > 0 && (buf[n - 1] == ' ' || buf[n - 1] == '\t' || buf[n - 1] == '\r')) n--;
  buf[n] = 0;
  if (n == 0) return p;  // blank line: ignored, no ack
  if (strcmp(buf, "TARE") == 0) { p.cmd = Cmd::TARE; return p; }
  if (strcmp(buf, "GET_CAL") == 0) { p.cmd = Cmd::GET_CAL; return p; }
  if (strcmp(buf, "RESET_CAL") == 0) { p.cmd = Cmd::RESET_CAL; return p; }
  if (strcmp(buf, "PING") == 0) { p.cmd = Cmd::PING; return p; }
  if (strncmp(buf, "CAL:", 4) == 0) {
    p.cmd = Cmd::CAL;
    const char* s = buf + 4;
    char* end = nullptr;
    double v = strtod(s, &end);
    if (end == s || *end != 0 || !(v == v)) {  // empty, trailing junk, or NaN
      p.err = Err::BAD_ARGUMENT;
      return p;
    }
    if (v < CAL_MIN_GRAMS || v > CAL_MAX_GRAMS) {
      p.err = Err::CAL_OUT_OF_RANGE;
      return p;
    }
    p.arg = (float)v;
    return p;
  }
  p.err = Err::UNKNOWN_COMMAND;
  return p;
}

// Linear calibration: grams = (raw - offset) / scale.
struct Calibration {
  int32_t offset;
  float scale;      // counts per gram (sign follows the wiring)
  bool valid;       // scale has been set from a known weight
  uint8_t points;   // 1 or 2
  // First calibration point, kept so a second CAL can make a two-point fit.
  float p1_grams;
  int32_t p1_raw;
};

inline Calibration default_calibration() {
  Calibration c = {0, 1.0f, false, 0, 0.0f, 0};
  return c;
}

inline bool scale_plausible(float scale) {
  float a = fabsf(scale);
  return a >= SCALE_MIN_ABS && a <= SCALE_MAX_ABS && a == a;
}

// Persistent store for calibration; main.cpp implements it with Preferences.
class CalStore {
 public:
  virtual ~CalStore() {}
  virtual bool load(Calibration* out) = 0;
  virtual void save(const Calibration& c) = 0;
  virtual void clear() = 0;
};

// Rolling statistics over the last STABLE_WINDOW samples.
class Window {
 public:
  Window() : n_(0), i_(0) {}
  void push(float g, int32_t raw) {
    g_[i_] = g;
    raw_[i_] = raw;
    i_ = (i_ + 1) % STABLE_WINDOW;
    if (n_ < STABLE_WINDOW) n_++;
  }
  void clear() { n_ = 0; i_ = 0; }
  bool full() const { return n_ == STABLE_WINDOW; }
  float std_grams() const {
    if (n_ < 2) return INFINITY;
    double m = 0;
    for (int k = 0; k < n_; k++) m += g_[k];
    m /= n_;
    double v = 0;
    for (int k = 0; k < n_; k++) v += (g_[k] - m) * (g_[k] - m);
    return (float)sqrt(v / (n_ - 1));
  }
  int32_t mean_raw() const {
    if (n_ == 0) return 0;
    int64_t s = 0;
    for (int k = 0; k < n_; k++) s += raw_[k];
    return (int32_t)(s / n_);
  }

 private:
  float g_[STABLE_WINDOW];
  int32_t raw_[STABLE_WINDOW];
  int n_;
  int i_;
};

// The scale's brain. Feed it raw samples and command lines; it returns lines to print.
class ScaleCore {
 public:
  ScaleCore(CalStore* store, float capacity_g, int sps)
      : store_(store), capacity_g_(capacity_g), sps_(sps), cal_(default_calibration()),
        missing_(false), last_raw_(0), have_raw_(false) {
    if (store_ && !store_->load(&cal_)) cal_ = default_calibration();
    if (cal_.valid && !scale_plausible(cal_.scale)) cal_ = default_calibration();
  }

  const Calibration& calibration() const { return cal_; }
  bool stable() const { return window_.full() && window_.std_grams() <= STABLE_STD_G; }

  float grams_for(int32_t raw) const { return (float)(raw - cal_.offset) / cal_.scale; }

  // Boot banner.
  int hello(char* out, size_t cap) const {
    return snprintf(out, cap,
                    "{\"hello\":\"sous-chef-scale\",\"fw\":\"%s\",\"proto\":%d,\"sps\":%d,"
                    "\"cal\":%s}",
                    FW_VERSION, PROTOCOL_VERSION, sps_, cal_.valid ? "true" : "false");
  }

  // The HX711 did not become ready in time. Reported once per outage (returns 0 after that).
  int on_missing(char* out, size_t cap) {
    window_.clear();
    if (missing_) return 0;
    missing_ = true;
    return snprintf(out, cap, "{\"err\":\"%s\"}", err_name(Err::HX711_NOT_FOUND));
  }

  // One raw sample at time t_ms. Writes a reading line and returns its length.
  int on_sample(int32_t raw, uint32_t t_ms, char* out, size_t cap) {
    char extra[48] = "";
    if (missing_) {
      missing_ = false;
      snprintf(extra, sizeof(extra), ",\"recovered\":true");
    }
    last_raw_ = raw;
    have_raw_ = true;
    if (raw >= RAW_MAX || raw <= RAW_MIN) {
      // Clipped ADC: the number means nothing. Report null grams, never a fake value.
      window_.clear();
      return snprintf(out, cap,
                      "{\"t\":%lu,\"g\":null,\"raw\":%ld,\"stable\":false,\"sat\":true%s}",
                      (unsigned long)t_ms, (long)raw, extra);
    }
    if (!cal_.valid) {
      window_.push((float)raw, raw);
      return snprintf(out, cap,
                      "{\"t\":%lu,\"g\":null,\"raw\":%ld,\"stable\":false,\"uncal\":true%s}",
                      (unsigned long)t_ms, (long)raw, extra);
    }
    float g = grams_for(raw);
    window_.push(g, raw);
    bool implausible = fabsf(g) > capacity_g_ * 1.5f;
    char gbuf[24];
    format_grams(g, gbuf, sizeof(gbuf));
    return snprintf(out, cap, "{\"t\":%lu,\"g\":%s,\"raw\":%ld,\"stable\":%s%s%s}",
                    (unsigned long)t_ms, gbuf, (long)raw, stable() ? "true" : "false",
                    implausible ? ",\"implausible\":true" : "", extra);
  }

  // One command line from the host. Writes an ack line and returns its length (0: no reply).
  int on_command(const char* line, char* out, size_t cap) {
    Parsed p = parse_command(line);
    if (p.cmd == Cmd::NONE && p.err == Err::OK) return 0;
    if (p.err != Err::OK) return nack(p.cmd, p.err, out, cap);
    switch (p.cmd) {
      case Cmd::PING:
        return snprintf(out, cap,
                        "{\"ack\":\"PING\",\"ok\":true,\"fw\":\"%s\",\"proto\":%d,\"sps\":%d,"
                        "\"cal\":%s}",
                        FW_VERSION, PROTOCOL_VERSION, sps_, cal_.valid ? "true" : "false");
      case Cmd::GET_CAL:
        return cal_line(out, cap);
      case Cmd::RESET_CAL:
        cal_ = default_calibration();
        window_.clear();
        if (store_) store_->clear();
        return snprintf(out, cap, "{\"ack\":\"RESET_CAL\",\"ok\":true}");
      case Cmd::TARE:
        return tare(out, cap);
      case Cmd::CAL:
        return calibrate(p.arg, out, cap);
      case Cmd::NONE:
        break;
    }
    return 0;
  }

 private:
  static void format_grams(float g, char* buf, size_t cap) {
    // One decimal; avoid "-0.0".
    float r = roundf(g * 10.0f) / 10.0f;
    if (r == 0.0f) r = 0.0f;
    snprintf(buf, cap, "%.1f", (double)r);
  }

  int nack(Cmd c, Err e, char* out, size_t cap) const {
    return snprintf(out, cap, "{\"ack\":\"%s\",\"ok\":false,\"err\":\"%s\"}", cmd_name(c),
                    err_name(e));
  }

  int cal_line(char* out, size_t cap) const {
    return snprintf(out, cap,
                    "{\"ack\":\"GET_CAL\",\"ok\":true,\"offset\":%ld,\"scale\":%.4f,"
                    "\"points\":%d,\"valid\":%s}",
                    (long)cal_.offset, (double)cal_.scale, (int)cal_.points,
                    cal_.valid ? "true" : "false");
  }

  // Raw-domain stability, used before calibration exists (std of raw counts).
  bool raw_stable() const {
    if (!window_.full()) return false;
    if (cal_.valid) return stable();
    // Uncalibrated: the window holds raw counts. Allow ~1 g at a typical 400 counts/g.
    return window_.std_grams() <= 400.0f;
  }

  int tare(char* out, size_t cap) {
    if (missing_ || !have_raw_) return nack(Cmd::TARE, Err::HX711_NOT_FOUND, out, cap);
    if (last_raw_ >= RAW_MAX || last_raw_ <= RAW_MIN) return nack(Cmd::TARE, Err::SATURATED, out, cap);
    if (!raw_stable()) return nack(Cmd::TARE, Err::NOT_STABLE, out, cap);
    int32_t m = window_.mean_raw();
    // Keep the first calibration point consistent with the new zero.
    if (cal_.points >= 1) cal_.p1_raw += (m - cal_.offset);
    cal_.offset = m;
    window_.clear();
    if (store_) store_->save(cal_);
    return snprintf(out, cap, "{\"ack\":\"TARE\",\"ok\":true,\"offset\":%ld}", (long)m);
  }

  int calibrate(float grams, char* out, size_t cap) {
    if (missing_ || !have_raw_) return nack(Cmd::CAL, Err::HX711_NOT_FOUND, out, cap);
    if (last_raw_ >= RAW_MAX || last_raw_ <= RAW_MIN) return nack(Cmd::CAL, Err::SATURATED, out, cap);
    if (!raw_stable()) return nack(Cmd::CAL, Err::NOT_STABLE, out, cap);
    int32_t m = window_.mean_raw();
    Calibration next = cal_;
    bool two = cal_.points >= 1 && cal_.valid &&
               (grams / cal_.p1_grams >= TWO_POINT_MIN_RATIO ||
                cal_.p1_grams / grams >= TWO_POINT_MIN_RATIO);
    if (two) {
      // Two-point fit through (p1_grams, p1_raw) and (grams, m).
      int32_t d = m - cal_.p1_raw;
      if (d < CAL_MIN_DELTA && d > -CAL_MIN_DELTA) return nack(Cmd::CAL, Err::NO_LOAD, out, cap);
      float s = (float)d / (grams - cal_.p1_grams);
      if (!scale_plausible(s)) return nack(Cmd::CAL, Err::CAL_OUT_OF_RANGE, out, cap);
      next.scale = s;
      next.offset = (int32_t)lroundf((float)m - grams * s);
      next.points = 2;
    } else {
      // One-point: zero is the current offset (send TARE with the platform empty first).
      int32_t d = m - cal_.offset;
      if (d < CAL_MIN_DELTA && d > -CAL_MIN_DELTA) return nack(Cmd::CAL, Err::NO_LOAD, out, cap);
      float s = (float)d / grams;
      if (!scale_plausible(s)) return nack(Cmd::CAL, Err::CAL_OUT_OF_RANGE, out, cap);
      next.scale = s;
      next.points = 1;
      next.p1_grams = grams;
      next.p1_raw = m;
    }
    next.valid = true;
    cal_ = next;
    window_.clear();
    if (store_) store_->save(cal_);
    return snprintf(out, cap,
                    "{\"ack\":\"CAL\",\"ok\":true,\"scale\":%.4f,\"offset\":%ld,\"points\":%d}",
                    (double)cal_.scale, (long)cal_.offset, (int)cal_.points);
  }

  CalStore* store_;
  float capacity_g_;
  int sps_;
  Calibration cal_;
  Window window_;
  bool missing_;
  int32_t last_raw_;
  bool have_raw_;
};

// Accumulates serial bytes into lines. Returns true when `line()` holds a complete line.
class LineReader {
 public:
  LineReader() : n_(0), overflow_(false) { buf_[0] = 0; }
  bool push(char c) {
    if (c == '\n' || c == '\r') {
      if (n_ == 0 && !overflow_) return false;
      buf_[n_] = 0;
      n_ = 0;
      bool was = overflow_;
      overflow_ = false;
      if (was) {
        // Too long: hand back a line the parser rejects with LINE_TOO_LONG.
        memset(buf_, 'X', sizeof(buf_) - 1);
        buf_[sizeof(buf_) - 1] = 0;
      }
      return true;
    }
    if (n_ < sizeof(buf_) - 1) buf_[n_++] = c;
    else overflow_ = true;
    return false;
  }
  const char* line() const { return buf_; }

 private:
  char buf_[64];
  size_t n_;
  bool overflow_;
};

}  // namespace scale_core
