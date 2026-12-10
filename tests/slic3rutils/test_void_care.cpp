#include <catch2/catch_test_macros.hpp>
#include "slic3r/GUI/VoidSplitterModel.hpp"
#include "libslic3r/TriangleMesh.hpp"
#include <cmath>
#include <string>
using namespace Slic3r;
using namespace Slic3r::GUI::void_splitter;
namespace {
bool has_text(const std::string& text, const std::string& part) { return text.find(part) != std::string::npos; }
size_t lines(const std::string& text) { return size_t(std::count(text.begin(), text.end(), '\n')) + 1; }
const char* valid_report =
    R"({"protocol":1,"ok":true,"exact_fit":true,"note":"","style":"block","estimated_pla_g":41.6,)"
    R"("reasons":["Flat base.","Two scoops."]})";
DynamicPrintConfig printer() {
    DynamicPrintConfig c;
    c.set_key_value("printable_area", new ConfigOptionPoints({Vec2d(0,0), Vec2d(256,0), Vec2d(256,256), Vec2d(0,256)}));
    c.set_key_value("printable_height", new ConfigOptionFloat(256));
    return c;
}
bool overlaps(const Vec2d& center, const Vec2d& size, const Vec2d& lo, const Vec2d& hi) {
    const Vec2d a = center - size / 2., b = center + size / 2.;
    return a.x() < hi.x() && b.x() > lo.x() && a.y() < hi.y() && b.y() > lo.y();
}
}

TEST_CASE("Void Care report: valid report builds the success text", "[void_care]") {
    const auto report = parse_care_report(valid_report, true, 0);
    REQUIRE(report.ok);
    CHECK(has_text(report.message, "Void Care added a PLA cradle"));
    CHECK(has_text(report.message, "Style: block"));
    CHECK(has_text(report.message, "Estimated PLA: 42 g"));
    CHECK(has_text(report.message, "- Flat base."));
    CHECK(has_text(report.message, "- Two scoops."));
    CHECK_FALSE(has_text(report.message, "approximate"));
    CHECK(report.warnings.empty());
}

TEST_CASE("Void Care report: a null note does not throw", "[void_care]") {
    const auto report = parse_care_report(R"({"protocol":1,"ok":true,"note":null})", true, 0);
    REQUIRE(report.ok);
    CHECK_FALSE(has_text(report.message, "Note:"));
    CHECK(report.warnings.empty());
}

TEST_CASE("Void Care report: a note is shown and counted as a warning", "[void_care]") {
    const auto report = parse_care_report(R"({"protocol":1,"ok":true,"note":"Mesh was open."})", true, 0);
    REQUIRE(report.ok);
    CHECK(has_text(report.message, "Note: Mesh was open."));
    CHECK(report.warnings.size() == 1);
}

TEST_CASE("Void Care report: missing ok is rejected", "[void_care]") {
    const auto report = parse_care_report(R"({"protocol":1,"note":"x"})", true, 0);
    CHECK_FALSE(report.ok);
    CHECK_FALSE(report.message.empty());
    const auto wrong_type = parse_care_report(R"({"protocol":1,"ok":"yes"})", true, 0);
    CHECK_FALSE(wrong_type.ok);
}

TEST_CASE("Void Care report: a different protocol names the version mismatch", "[void_care]") {
    const auto report = parse_care_report(R"({"protocol":2,"ok":true})", true, 0);
    CHECK_FALSE(report.ok);
    CHECK(has_text(report.message, "different version"));
    CHECK(has_text(report.message, "protocol 2"));
    CHECK_FALSE(parse_care_report(R"({"ok":true})", true, 0).ok);
}

TEST_CASE("Void Care report: non-JSON and empty reports fail with a sentence", "[void_care]") {
    const auto garbage = parse_care_report("Traceback (most recent call last):", true, 1);
    CHECK_FALSE(garbage.ok);
    CHECK(has_text(garbage.message, "exit code 1"));
    CHECK_FALSE(has_text(garbage.message, "parse"));
    const auto not_object = parse_care_report("[1,2,3]", true, 0);
    CHECK_FALSE(not_object.ok);
    const auto empty = parse_care_report("", true, 3);
    CHECK_FALSE(empty.ok);
    CHECK(has_text(empty.message, "exit code 3"));
    const auto missing = parse_care_report("", false, 9);
    CHECK_FALSE(missing.ok);
    CHECK(has_text(missing.message, "exit code 9"));
    const auto unknown = parse_care_report("", false, -1);
    CHECK_FALSE(unknown.ok);
    CHECK_FALSE(has_text(unknown.message, "exit code"));
}

TEST_CASE("Void Care report: a failed run shows the report's own error", "[void_care]") {
    const auto report = parse_care_report(R"({"protocol":1,"ok":false,"error":"The mesh has no volume."})", true, 1);
    CHECK_FALSE(report.ok);
    CHECK(has_text(report.message, "The mesh has no volume."));
    const auto no_text = parse_care_report(R"({"protocol":1,"ok":false,"error":null})", true, 1);
    CHECK_FALSE(no_text.ok);
    CHECK(has_text(no_text.message, "exit code 1"));
}

TEST_CASE("Void Care report: exact_fit false warns clearly", "[void_care]") {
    const auto report = parse_care_report(R"({"protocol":1,"ok":true,"exact_fit":false})", true, 0);
    REQUIRE(report.ok);
    CHECK(has_text(report.message, "approximate"));
    REQUIRE(report.warnings.size() == 1);
    CHECK(has_text(report.warnings.front(), "approximate"));
}

TEST_CASE("Void Care report: only the first three reasons are shown", "[void_care]") {
    const auto report = parse_care_report(
        R"({"protocol":1,"ok":true,"reasons":["r1","r2","r3","r4","r5"]})", true, 0);
    REQUIRE(report.ok);
    CHECK(has_text(report.message, "- r1"));
    CHECK(has_text(report.message, "- r3"));
    CHECK_FALSE(has_text(report.message, "r4"));
    CHECK(lines(report.message) == 4); // headline plus three reasons
}

TEST_CASE("Cradle layer height scales with the nozzle and is clamped", "[void_care]") {
    CHECK(std::abs(cradle_layer_height(0.4) - 0.28) < 1e-9);       // unchanged for the default nozzle
    CHECK(std::abs(cradle_layer_height(0.4, 0.32) - 0.28) < 1e-9);
    CHECK(std::abs(cradle_layer_height(0.2) - 0.14) < 1e-9);
    CHECK(std::abs(cradle_layer_height(0.6) - 0.42) < 1e-9);
    CHECK(std::abs(cradle_layer_height(0.8) - 0.56) < 1e-9);
    CHECK(std::abs(cradle_layer_height(0.8, 0.4) - 0.40) < 1e-9);  // printer max_layer_height wins
    CHECK(std::abs(cradle_layer_height(0.6, 0.0) - 0.42) < 1e-9);  // 0 means "no limit"
    CHECK(cradle_layer_height(0.6, 0.1) <= 0.1 + 1e-12);
    for (double nozzle : {0.2, 0.25, 0.3, 0.4, 0.5, 0.6, 0.8, 1.0})
        CHECK(cradle_layer_height(nozzle) <= 0.75 * nozzle + 1e-9);
    CHECK(std::abs(cradle_layer_height(0.0) - 0.28) < 1e-9);
}

TEST_CASE("Cradle wall is a whole number of perimeter widths for the nozzle", "[void_care]") {
    CHECK(std::abs(cradle_shell_for_nozzle(0.2) - 1.55) < 1e-9);
    CHECK(std::abs(cradle_shell_for_nozzle(0.4) - 1.55) < 1e-9);
    CHECK(std::abs(cradle_shell_for_nozzle(0.6) - 2.03) < 1e-9);
    CHECK(std::abs(cradle_shell_for_nozzle(0.8) - 2.70) < 1e-9);
    CHECK(std::abs(cradle_shell_for_nozzle(1.2) - 4.0) < 1e-9);    // clamped
    CHECK(std::abs(cradle_shell_for_nozzle(0.0) - 1.55) < 1e-9);
}

TEST_CASE("Cradle settings: defaults and a forced style", "[void_care]") {
    const auto defaults = make_cradle_settings(CradleOptions{}, 0.4, true);
    REQUIRE(defaults.ok);
    CHECK(defaults.json ==
        "{\n  \"protocol\": 1,\n  \"orientation\": \"auto\",\n  \"style\": \"auto\"\n}\n");
    CradleOptions changed; changed.clearance_mm = 2; changed.finger_scoop_mm = 30;
    CHECK(make_cradle_settings(changed, 0.4, true).json ==
        "{\n  \"protocol\": 1,\n  \"clearance_mm\": 2,\n  \"finger_scoop_mm\": 30,\n"
        "  \"orientation\": \"auto\",\n  \"style\": \"auto\"\n}\n");
    CHECK(!has_text(defaults.json, "rotation"));
    CHECK(!has_text(defaults.json, "grips_xy_mm"));

    CradleOptions forced; forced.style = "block"; forced.orientation = "as-is"; forced.depth_mm = 12.5;
    forced.shell_mm = 2.03;
    const auto block = make_cradle_settings(forced, 0.4, true);
    REQUIRE(block.ok);
    CHECK(has_text(block.json, "\"style\": \"block\""));
    CHECK(has_text(block.json, "\"orientation\": \"as-is\""));
    CHECK(has_text(block.json, "\"shell_mm\": 2.03"));
    CHECK(has_text(block.json, "\"depth_mm\": 12.5"));
}

TEST_CASE("Cradle settings: wall left at the default follows the nozzle", "[void_care]") {
    CHECK(has_text(make_cradle_settings(CradleOptions{}, 0.6, true).json, "\"shell_mm\": 2.03"));
    CHECK(has_text(make_cradle_settings(CradleOptions{}, 0.8, true).json, "\"shell_mm\": 2.7"));
    CradleOptions explicit_wall; explicit_wall.shell_mm = 1.8;
    CHECK(has_text(make_cradle_settings(explicit_wall, 0.8, true).json, "\"shell_mm\": 1.8"));
    // Plain "Create Cradle": protocol only for a 0.4 nozzle, plus shell_mm for larger nozzles.
    CHECK(make_cradle_settings(CradleOptions{}, 0.4, false).json == "{\n  \"protocol\": 1\n}\n");
    CHECK(make_cradle_settings(CradleOptions{}, 0.6, false).json == "{\n  \"protocol\": 1,\n  \"shell_mm\": 2.03\n}\n");
}

TEST_CASE("Cradle settings: out-of-range values are rejected with a plain message", "[void_care]") {
    const auto bad = [](auto&& change) { CradleOptions o; change(o); return make_cradle_settings(o, 0.4, true); };
    auto r = bad([](CradleOptions& o) { o.clearance_mm = 0.3; });
    CHECK(!r.ok); CHECK(r.error == "Clearance must be between 0.45 and 4 mm."); CHECK(r.json.empty());
    r = bad([](CradleOptions& o) { o.shell_mm = 5; });
    CHECK(r.error == "Wall must be between 1.2 and 4 mm.");
    r = bad([](CradleOptions& o) { o.finger_scoop_mm = 50; });
    CHECK(r.error == "Finger scoop must be between 16 and 44 mm.");
    r = bad([](CradleOptions& o) { o.depth_mm = 0.5; });
    CHECK(r.error == "Rim depth must be 0 (automatic) or between 1 and 40 mm.");
    r = bad([](CradleOptions& o) { o.depth_mm = 41; });
    CHECK(!r.ok);
    r = bad([](CradleOptions& o) { o.clearance_mm = std::nan(""); });
    CHECK(!r.ok);
    r = bad([](CradleOptions& o) { o.style = "wobbly"; });
    CHECK(has_text(r.error, "Style must be"));
    r = bad([](CradleOptions& o) { o.orientation = "up"; });
    CHECK(has_text(r.error, "Orientation must be"));
    CHECK(make_cradle_settings(CradleOptions{}, 0.4, true).ok);
}

TEST_CASE("Void Care report: an invalid-settings failure becomes a readable error", "[void_care]") {
    const auto report = parse_care_report(
        R"({"protocol":1,"ok":false,"error":"Unknown style 'wobbly'"})", true, 1);
    CHECK(!report.ok);
    CHECK(has_text(report.message, "Void Care could not make the cradle: Unknown style"));
}

TEST_CASE("Cradle position search moves around an exclusion zone", "[void_care]") {
    const Vec2d lo(0, 0), hi(256, 256), size(40, 40);
    const Vec2d ex_lo(100, 100), ex_hi(156, 156); // covers the bed centre
    const auto fits = [&](const Vec2d& center) { return !overlaps(center, size, ex_lo, ex_hi); };
    REQUIRE_FALSE(fits(Vec2d(128, 128)));
    const auto found = find_cradle_position(lo, hi, size, fits);
    REQUIRE(found.has_value());
    CHECK(fits(*found));
    CHECK(found->x() - 20 >= lo.x() - 1e-9);
    CHECK(found->y() - 20 >= lo.y() - 1e-9);
    CHECK(found->x() + 20 <= hi.x() + 1e-9);
    CHECK(found->y() + 20 <= hi.y() + 1e-9);
    const auto again = find_cradle_position(lo, hi, size, fits);
    REQUIRE(again.has_value());
    CHECK(again->isApprox(*found));
    // A free bed keeps the centre.
    const auto centre = find_cradle_position(lo, hi, size, [](const Vec2d&) { return true; });
    REQUIRE(centre.has_value());
    CHECK(centre->isApprox(Vec2d(128, 128)));
}

TEST_CASE("Cradle position search reports when nothing fits", "[void_care]") {
    const Vec2d lo(0, 0), hi(256, 256), size(40, 40);
    CHECK_FALSE(find_cradle_position(lo, hi, size, [](const Vec2d&) { return false; }).has_value());
    CHECK_FALSE(find_cradle_position(lo, hi, Vec2d(300, 40), [](const Vec2d&) { return true; }).has_value());
    // An exclusion that blocks every position.
    const auto blocked = [&](const Vec2d& center) { return !overlaps(center, size, Vec2d(-1, -1), Vec2d(257, 257)); };
    CHECK_FALSE(find_cradle_position(lo, hi, size, blocked).has_value());
}

TEST_CASE("Cradle position search agrees with validate_kit on exclusion zones", "[void_care]") {
    auto config = printer();
    config.set_key_value("bed_exclude_area", new ConfigOptionPoints({Vec2d(100,100), Vec2d(156,100), Vec2d(156,156), Vec2d(100,156)}));
    Model kit;
    auto* object = kit.add_object();
    object->add_volume(make_cube(10, 10, 10))->config.set_key_value("extruder", new ConfigOptionInt(1));
    object->add_instance();
    const auto fits = [&](const Vec2d& center) {
        object->instances.front()->set_offset(Vec3d(center.x() - 5, center.y() - 5, 0));
        try { validate_kit(kit, 1, config, {1}); return true; }
        catch (const std::exception& error) {
            if (std::string(error.what()).find("bed exclusion") != std::string::npos) return false;
            throw;
        }
    };
    REQUIRE_FALSE(fits(Vec2d(128, 128)));
    const auto found = find_cradle_position(Vec2d(0, 0), Vec2d(256, 256), Vec2d(10, 10), fits);
    REQUIRE(found.has_value());
    CHECK(fits(*found));
    CHECK_FALSE(found->isApprox(Vec2d(128, 128)));
}

TEST_CASE("Cradle errors name Void Care instead of the splitter", "[void_care]") {
    CHECK(cradle_error_text("Void Splitter requires a rectangular FFF printer profile") ==
          "Void Care requires a rectangular FFF printer profile");
    CHECK(cradle_error_text("A returned part overlaps a printer bed exclusion") ==
          "The cradle overlaps a printer bed exclusion");
    CHECK(cradle_error_text("Void Splitter returned an invalid kit or plate count") ==
          "Void Care returned an invalid cradle or plate count");
    CHECK(cradle_error_text("The active build volume is invalid") == "The active build volume is invalid");
}

// Real report written by the shipped VoidCare.exe (--make-cradle ... --report) for a 50 mm assembly STL.
// Kept byte-for-byte (the JSON escapes ² stay escapes) so the parser is checked against the real contract.
TEST_CASE("Void Care report: the report written by the real VoidCare.exe is accepted", "[void_care]") {
    const std::string real_report = R"json({
  "protocol": 1,
  "ok": true,
  "exact_fit": true,
  "note": "",
  "dimensions_mm": [
    49.49383104,
    49.49383104,
    22.852307014669933
  ],
  "estimated_pla_g": 12.416435667461633,
  "depth_mm": 3.549554901123047,
  "vertical_gap_mm": 0.4,
  "rotation": [
    [
      1.0,
      6.123233995736766e-17,
      0.0
    ],
    [
      6.123233995736766e-17,
      -1.0,
      0.0
    ],
    [
      -0.0,
      -0.0,
      -1.0
    ]
  ],
  "translation_mm": [
    -153.71904754638672,
    156.43920135498047,
    69.6
  ],
  "grips_xy_mm": [
    [
      3.518265804060187,
      -22.86
    ],
    [
      3.518265804060187,
      22.86
    ]
  ],
  "style": "block",
  "reasons": [
    "Chunky part with a flat face (4 cm\u00b2) to rest on.",
    "Placed on its steadiest side: low centre of mass, wide support.",
    "The rim rises 4 mm above the seat; estimated to hold the part to about 35\u00b0 of slow tilt.",
    "Two 24 mm finger scoops through the centre of mass, reaching 9 mm under the edge.",
    "Checked: it lifts straight out with 0.4 mm to spare, no wall is thinner than the 1.55 mm shell, and 6 cm\u00b2 sits on the print bed."
  ]
})json";
    const auto report = parse_care_report(real_report, true, 0);
    REQUIRE(report.ok);
    CHECK(has_text(report.message, "Style: block"));
    CHECK(has_text(report.message, "Chunky part with a flat face"));
    CHECK(has_text(report.message, "Estimated PLA: 12 g"));
    CHECK(report.warnings.empty());
}
