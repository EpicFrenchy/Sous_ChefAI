// Native unit tests for lib/scale_core (no Arduino). Run: make fw-test (repo root).
#include <stdio.h>
#include <string>

#include "scale_core.h"

using namespace scale_core;

static int failures = 0, checks = 0;
#define CHECK(cond)                                                    \
  do {                                                                 \
    checks++;                                                          \
    if (!(cond)) {                                                     \
      failures++;                                                      \
      fprintf(stderr, "%s:%d: CHECK failed: %s\n", __FILE__, __LINE__, #cond); \
    }                                                                  \
  } while (0)
#define CHECK_HAS(s, sub) CHECK(std::string(s).find(sub) != std::string::npos)

class MemStore : public CalStore {
 public:
  MemStore() : has(false), saves(0), clears(0) {}
  bool load(Calibration* out) override {
    if (has) *out = c;
    return has;
  }
  void save(const Calibration& x) override { c = x; has = true; saves++; }
  void clear() override { has = false; clears++; }
  Calibration c;
  bool has;
  int saves, clears;
};

static char out[256];
static std::string cmd(ScaleCore& s, const char* line) {
  int n = s.on_command(line, out, sizeof(out));
  return n > 0 ? std::string(out) : std::string();
}
static std::string feed(ScaleCore& s, int32_t raw, int times = 1, uint32_t t0 = 0) {
  std::string last;
  for (int i = 0; i < times; i++) {
    s.on_sample(raw + ((i % 2) ? 3 : -3), t0 + 100 * i, out, sizeof(out));
    last = out;
  }
  return last;
}

static void test_parser() {
  CHECK(parse_command("TARE").cmd == Cmd::TARE);
  CHECK(parse_command("  tare \r").cmd == Cmd::TARE);
  CHECK(parse_command("PING").cmd == Cmd::PING);
  CHECK(parse_command("get_cal").cmd == Cmd::GET_CAL);
  CHECK(parse_command("RESET_CAL").cmd == Cmd::RESET_CAL);
  Parsed p = parse_command("CAL:500");
  CHECK(p.cmd == Cmd::CAL && p.err == Err::OK && p.arg == 500.0f);
  CHECK(parse_command("CAL:499.5").arg == 499.5f);
  CHECK(parse_command("CAL:").err == Err::BAD_ARGUMENT);
  CHECK(parse_command("CAL:abc").err == Err::BAD_ARGUMENT);
  CHECK(parse_command("CAL:5x").err == Err::BAD_ARGUMENT);
  CHECK(parse_command("CAL:nan").err == Err::BAD_ARGUMENT);
  CHECK(parse_command("CAL:1").err == Err::CAL_OUT_OF_RANGE);
  CHECK(parse_command("CAL:-500").err == Err::CAL_OUT_OF_RANGE);
  CHECK(parse_command("CAL:999999").err == Err::CAL_OUT_OF_RANGE);
  CHECK(parse_command("FOO").err == Err::UNKNOWN_COMMAND);
  CHECK(parse_command("").cmd == Cmd::NONE && parse_command("").err == Err::OK);
  std::string longline(80, 'A');
  CHECK(parse_command(longline.c_str()).err == Err::LINE_TOO_LONG);
}

static void test_line_reader() {
  LineReader r;
  const char* in = "PI\rNG\nTARE\r\n\n";
  int lines = 0;
  std::string got[4];
  for (const char* c = in; *c; c++)
    if (r.push(*c)) got[lines++] = r.line();
  CHECK(lines == 3);
  CHECK(got[0] == "PI" && got[1] == "NG" && got[2] == "TARE");
  LineReader r2;
  for (int i = 0; i < 200; i++) r2.push('A');
  CHECK(r2.push('\n'));
  CHECK(parse_command(r2.line()).err == Err::LINE_TOO_LONG);
}

static void test_uncalibrated_reports_null() {
  MemStore st;
  ScaleCore s(&st, 5000, 10);
  std::string l = feed(s, 12345);
  CHECK_HAS(l, "\"g\":null");
  CHECK_HAS(l, "\"uncal\":true");
  CHECK_HAS(l, "\"raw\":");
  CHECK_HAS(cmd(s, "PING"), "\"cal\":false");
}

static void test_one_point_calibration_and_tare() {
  MemStore st;
  ScaleCore s(&st, 5000, 10);
  // Empty platform at raw 100000. TARE needs a full stable window.
  feed(s, 100000, 3);
  CHECK_HAS(cmd(s, "TARE"), "NOT_STABLE");
  feed(s, 100000, 10);
  CHECK_HAS(cmd(s, "TARE"), "\"ok\":true");
  CHECK(s.calibration().offset == 100000);
  // 500 g at 420 counts/g.
  feed(s, 100000 + 210000, 10);
  std::string a = cmd(s, "CAL:500");
  CHECK_HAS(a, "\"ok\":true");
  CHECK_HAS(a, "\"points\":1");
  CHECK(s.calibration().valid);
  CHECK(fabsf(s.calibration().scale - 420.0f) < 0.1f);
  CHECK(st.has && st.c.valid);
  std::string l = feed(s, 100000 + 210000, 10);
  CHECK_HAS(l, "\"g\":500.0");
  CHECK_HAS(l, "\"stable\":true");
  // 250 g
  l = feed(s, 100000 + 105000, 10);
  CHECK_HAS(l, "\"g\":250.0");
  // Persisted: a new core loads it.
  ScaleCore s2(&st, 5000, 10);
  CHECK(s2.calibration().valid && fabsf(s2.calibration().scale - 420.0f) < 0.1f);
  CHECK_HAS(cmd(s2, "GET_CAL"), "\"valid\":true");
}

static void test_two_point_calibration() {
  MemStore st;
  ScaleCore s(&st, 5000, 10);
  feed(s, 0, 10);
  cmd(s, "TARE");
  // Slight nonlinearity / offset error: 500 g reads 210500 counts, 2000 g reads 840500.
  feed(s, 210500, 10);
  CHECK_HAS(cmd(s, "CAL:500"), "\"points\":1");
  feed(s, 840500, 10);
  std::string a = cmd(s, "CAL:2000");
  CHECK_HAS(a, "\"points\":2");
  CHECK(fabsf(s.calibration().scale - 420.0f) < 0.01f);
  CHECK(s.calibration().offset == 500);
  CHECK_HAS(feed(s, 840500, 10), "\"g\":2000.0");
  CHECK_HAS(feed(s, 210500, 10), "\"g\":500.0");
}

static void test_calibration_sanity_checks() {
  MemStore st;
  ScaleCore s(&st, 5000, 10);
  CHECK_HAS(cmd(s, "TARE"), "HX711_NOT_FOUND");  // no sample yet
  feed(s, 1000, 10);
  cmd(s, "TARE");
  feed(s, 1100, 10);  // nothing on the platform
  CHECK_HAS(cmd(s, "CAL:500"), "NO_LOAD");
  feed(s, 1000 + 500 * 5, 10);  // 5 counts/g: implausible scale (wrong wiring or gain)
  CHECK_HAS(cmd(s, "CAL:500"), "CAL_OUT_OF_RANGE");
  CHECK(!s.calibration().valid);
  CHECK(st.saves == 1);  // only the tare was saved
  // Unstable load
  for (int i = 0; i < 10; i++) s.on_sample(1000 + 210000 + i * 5000, i * 100, out, sizeof(out));
  CHECK_HAS(cmd(s, "CAL:500"), "NOT_STABLE");
}

static void test_negative_wiring_is_fine() {
  MemStore st;
  ScaleCore s(&st, 5000, 10);
  feed(s, 0, 10);
  cmd(s, "TARE");
  feed(s, -210000, 10);  // load cell wired the other way round
  CHECK_HAS(cmd(s, "CAL:500"), "\"ok\":true");
  CHECK_HAS(feed(s, -105000, 10), "\"g\":250.0");
}

static void test_saturation_and_implausible() {
  MemStore st;
  ScaleCore s(&st, 5000, 10);
  feed(s, 0, 10);
  cmd(s, "TARE");
  feed(s, 210000, 10);
  cmd(s, "CAL:500");
  s.on_sample(RAW_MAX, 0, out, sizeof(out));
  CHECK_HAS(out, "\"g\":null");
  CHECK_HAS(out, "\"sat\":true");
  CHECK_HAS(cmd(s, "TARE"), "SATURATED");
  s.on_sample(RAW_MIN, 0, out, sizeof(out));
  CHECK_HAS(out, "\"sat\":true");
  s.on_sample(420 * 8000, 0, out, sizeof(out));  // 8 kg on a 5 kg cell
  CHECK_HAS(out, "\"implausible\":true");
  s.on_sample(420 * 100, 0, out, sizeof(out));
  CHECK(std::string(out).find("implausible") == std::string::npos);
}

static void test_missing_hx711_reports_error_once_not_zeros() {
  MemStore st;
  ScaleCore s(&st, 5000, 10);
  CHECK(s.on_missing(out, sizeof(out)) > 0);
  CHECK(std::string(out) == "{\"err\":\"HX711_NOT_FOUND\"}");
  CHECK(s.on_missing(out, sizeof(out)) == 0);  // once per outage
  CHECK_HAS(cmd(s, "CAL:500"), "HX711_NOT_FOUND");
  s.on_sample(100, 0, out, sizeof(out));
  CHECK_HAS(out, "\"recovered\":true");
  s.on_sample(100, 100, out, sizeof(out));
  CHECK(std::string(out).find("recovered") == std::string::npos);
  CHECK(s.on_missing(out, sizeof(out)) > 0);  // a new outage is reported again
}

static void test_reset_and_corrupt_store() {
  MemStore st;
  st.has = true;
  st.c = default_calibration();
  st.c.valid = true;
  st.c.scale = 0.0001f;  // corrupted
  ScaleCore s(&st, 5000, 10);
  CHECK(!s.calibration().valid);
  CHECK_HAS(cmd(s, "RESET_CAL"), "\"ok\":true");
  CHECK(st.clears == 1 && !st.has);
}

static void test_tare_keeps_two_point_slope() {
  MemStore st;
  ScaleCore s(&st, 5000, 10);
  feed(s, 0, 10);
  cmd(s, "TARE");
  feed(s, 210000, 10);
  cmd(s, "CAL:500");
  // Drift: empty platform now reads 2000 counts. Re-tare, then a second CAL point.
  feed(s, 2000, 10);
  cmd(s, "TARE");
  feed(s, 2000 + 840000, 10);
  CHECK_HAS(cmd(s, "CAL:2000"), "\"points\":2");
  CHECK(fabsf(s.calibration().scale - 420.0f) < 0.01f);
}

static void test_output_fits_and_is_compact() {
  MemStore st;
  ScaleCore s(&st, 5000, 10);
  CHECK(s.hello(out, sizeof(out)) < 120);
  CHECK_HAS(out, "\"proto\":1");
  feed(s, 0, 10);
  cmd(s, "TARE");
  feed(s, 210000, 10);
  cmd(s, "CAL:500");
  int n = s.on_sample(-1, 4294967295u, out, sizeof(out));
  CHECK(n > 0 && n < 120);
  CHECK_HAS(out, "\"t\":4294967295");
  CHECK_HAS(out, "\"g\":0.0");  // never "-0.0"
}

// Prints the shared protocol test vector (data/fixtures/scale/firmware_lines.txt): every kind of
// line the firmware can send, produced by the real core. The Python parser test reads it.
static void print_vector() {
  MemStore st;
  ScaleCore s(&st, 5000, 10);
  auto p = [](int n) { if (n > 0) printf("%s\n", out); };
  p(s.hello(out, sizeof(out)));
  p(s.on_sample(84000, 100, out, sizeof(out)));                       // uncalibrated
  p(s.on_command("TARE", out, sizeof(out)));                         // NOT_STABLE
  for (int i = 0; i < 8; i++) s.on_sample(84000 + (i % 2), 200 + i * 100, out, sizeof(out));
  p(s.on_command("TARE", out, sizeof(out)));
  for (int i = 0; i < 8; i++) s.on_sample(84000 + 210000, 1000 + i * 100, out, sizeof(out));
  p(s.on_command("CAL:500", out, sizeof(out)));
  for (int i = 0; i < 8; i++) s.on_sample(84000 + 210000, 2000 + i * 100, out, sizeof(out));
  p(s.on_sample(84000 + 210000, 2800, out, sizeof(out)));              // stable 500 g
  p(s.on_sample(84000 + 105000, 2900, out, sizeof(out)));              // moving
  p(s.on_sample(RAW_MAX, 3000, out, sizeof(out)));                    // saturated
  p(s.on_sample(84000 + 420 * 8000, 3100, out, sizeof(out)));          // implausible
  p(s.on_missing(out, sizeof(out)));
  p(s.on_sample(84000, 3700, out, sizeof(out)));                       // recovered
  p(s.on_command("GET_CAL", out, sizeof(out)));
  p(s.on_command("PING", out, sizeof(out)));
  p(s.on_command("CAL:abc", out, sizeof(out)));
  p(s.on_command("FROB", out, sizeof(out)));
  p(s.on_command("RESET_CAL", out, sizeof(out)));
}

int main(int argc, char** argv) {
  if (argc > 1 && std::string(argv[1]) == "--vector") {
    print_vector();
    return 0;
  }
  test_parser();
  test_line_reader();
  test_uncalibrated_reports_null();
  test_one_point_calibration_and_tare();
  test_two_point_calibration();
  test_calibration_sanity_checks();
  test_negative_wiring_is_fine();
  test_saturation_and_implausible();
  test_missing_hx711_reports_error_once_not_zeros();
  test_reset_and_corrupt_store();
  test_tare_keeps_two_point_slope();
  test_output_fits_and_is_compact();
  printf("%d checks, %d failures\n", checks, failures);
  return failures ? 1 : 0;
}
