#include <catch2/catch_test_macros.hpp>
#include "slic3r/GUI/PlateCyclerPlateCopy.hpp"
#include "slic3r/GUI/PlateCyclerBatch.hpp"
#include "slic3r/GUI/PlateCyclerHistory.hpp"
#include "libslic3r/TriangleMesh.hpp"
using namespace Slic3r;
using Slic3r::GUI::copy_plate_instances;

TEST_CASE("PlateCycler duplicates only instances on the selected bed", "[platecycler]") {
    Model model;
    auto* object = model.add_object();
    object->name = "Painted object";
    auto* volume = object->add_volume(make_cube(10, 20, 30));
    volume->config.set_key_value("extruder", new ConfigOptionInt(4));
    volume->mmu_segmentation_facets.set_triangle_from_string(0, "4");
    auto* modifier = object->add_volume(make_cube(2, 2, 2), ModelVolumeType::PARAMETER_MODIFIER);
    modifier->config.set_key_value("fill_density", new ConfigOptionPercent(40));
    object->config.set_key_value("layer_height", new ConfigOptionFloat(0.16));
    object->add_instance()->set_offset(Vec3d(10, 20, 0));
    object->add_instance()->set_offset(Vec3d(500, 20, 0)); // another bed
    object->add_instance()->set_offset(Vec3d(40, 50, 0));
    object->instances[2]->set_rotation(Vec3d(0, 0, 0.6));
    object->instances[2]->set_scaling_factor(Vec3d(1.2, 1.2, 1.2));
    const auto copies = copy_plate_instances(model, {{0, 0}, {0, 2}}, Vec3d(300, 0, 0));
    REQUIRE((copies == std::set<std::pair<int, int>>{{1, 0}, {1, 1}}));
    REQUIRE(model.objects.size() == 2);
    auto* copy = model.objects[1];
    REQUIRE(copy->id() != object->id());
    REQUIRE(copy->name == object->name);
    REQUIRE(copy->instances.size() == 2);
    REQUIRE(copy->volumes.size() == 2);
    REQUIRE(copy->volumes[1]->type() == ModelVolumeType::PARAMETER_MODIFIER);
    REQUIRE(copy->volumes[0]->mmu_segmentation_facets.equals(volume->mmu_segmentation_facets));
    copy->volumes[0]->mmu_segmentation_facets.reset();
    REQUIRE(volume->mmu_segmentation_facets.get_triangle_as_string(0) == "4");
    REQUIRE(copy->instances[0]->get_offset().isApprox(Vec3d(310, 20, 0)));
    REQUIRE(copy->instances[1]->get_offset().isApprox(Vec3d(340, 50, 0)));
    REQUIRE(copy->instances[1]->get_rotation().isApprox(object->instances[2]->get_rotation()));
    REQUIRE(copy->instances[1]->get_scaling_factor().isApprox(object->instances[2]->get_scaling_factor()));
    REQUIRE(copy->volumes[0]->config.opt_int("extruder") == 4);
    REQUIRE(copy->config.opt_float("layer_height") == 0.16);
    copy->volumes[0]->config.set_key_value("extruder", new ConfigOptionInt(2));
    REQUIRE(volume->config.opt_int("extruder") == 4);
    REQUIRE(object->instances.size() == 3);
    REQUIRE(object->instances[0]->get_offset().isApprox(Vec3d(10, 20, 0)));
}

TEST_CASE("PlateCycler validates plate membership before copying", "[platecycler]") {
    Model model;
    model.add_object()->add_instance();
    REQUIRE_THROWS(copy_plate_instances(model, {{0, 0}, {5, 0}}, Vec3d::Zero()));
    REQUIRE(model.objects.size() == 1);
    REQUIRE(copy_plate_instances(model, {}, Vec3d::Zero()).empty());
    REQUIRE(model.objects.size() == 1);
}

TEST_CASE("PlateCycler remembers the next batch only after an accepted send", "[platecycler]") {
    using Slic3r::GUI::next_platecycler_batch;
    REQUIRE_FALSE(next_platecycler_batch(1, 4, 8, true, false));
    REQUIRE_FALSE(next_platecycler_batch(1, 4, 8, false, true));
    const auto next = next_platecycler_batch(1, 4, 8, true, true);
    REQUIRE(next);
    REQUIRE(next->first == 5);
    REQUIRE(next->second == 8);
    REQUIRE_FALSE(next_platecycler_batch(5, 8, 8, true, true));
}
TEST_CASE("PlateCycler includes a shorter final batch", "[platecycler]") {
    const auto next = Slic3r::GUI::next_platecycler_batch(5, 8, 10, true, true);
    REQUIRE(next);
    REQUIRE(next->first == 9);
    REQUIRE(next->second == 10);
    REQUIRE_THROWS(Slic3r::GUI::next_platecycler_batch(0, 4, 8, true, true));
}

namespace {
using Slic3r::GUI::PlateCyclerHistoryEntry;
PlateCyclerHistoryEntry history_entry(const std::string& project, int first, int last, int total, const std::string& action = "saved") {
    PlateCyclerHistoryEntry e;
    e.time = "2026-12-10T09:01:05"; e.action = action; e.project = project;
    e.plates_total = total; e.first_plate = first; e.last_plate = last;
    e.loops = 2; e.cooldown_min = 15; e.final_eject = false;
    if (action == "saved") e.file = "batch one.gcode.3mf"; else e.printer = "Shelf A1";
    return e;
}
}

TEST_CASE("PlateCycler history entry round-trips and never emits device secrets", "[platecycler]") {
    using namespace Slic3r::GUI;
    for (const char* action : {"saved", "sent"}) {
        const auto original = history_entry("Dragon \xC3\xA9 \"quoted\"", 2, 5, 8, action);
        const std::string line = platecycler_history_line(original);
        REQUIRE(line.find('\n') == std::string::npos);
        const auto back = platecycler_history_parse(line);
        REQUIRE(back);
        REQUIRE(back->time == original.time);
        REQUIRE(back->action == original.action);
        REQUIRE(back->project == original.project);
        REQUIRE(back->plates_total == 8);
        REQUIRE(back->first_plate == 2);
        REQUIRE(back->last_plate == 5);
        REQUIRE(back->loops == 2);
        REQUIRE(back->cooldown_min == 15);
        REQUIRE_FALSE(back->final_eject);
        REQUIRE(back->file == original.file);
        REQUIRE(back->printer == original.printer);
        // Only the documented keys exist; nothing resembling a serial, access code or address.
        const auto json = nlohmann::json::parse(line);
        for (const auto& item : json.items()) {
            std::string key = item.key();
            for (auto& c : key) c = char(std::tolower((unsigned char) c));
            REQUIRE(key.find("serial") == std::string::npos);
            REQUIRE(key.find("access") == std::string::npos);
            REQUIRE(key.find("code") == std::string::npos);
            REQUIRE(key.find("password") == std::string::npos);
            REQUIRE(key.find("address") == std::string::npos);
            REQUIRE(key != "ip");
            REQUIRE(key.find("ip_") == std::string::npos);
            REQUIRE(key.find("_ip") == std::string::npos);
        }
        REQUIRE(json.contains(std::string(action) == "saved" ? "file" : "printer"));
        REQUIRE_FALSE(json.contains(std::string(action) == "saved" ? "printer" : "file"));
    }
    // A sent entry without a known printer simply omits the field.
    auto anonymous = history_entry("P", 1, 1, 1, "sent");
    anonymous.printer.clear();
    REQUIRE_FALSE(nlohmann::json::parse(platecycler_history_line(anonymous)).contains("printer"));
}

TEST_CASE("PlateCycler history reading skips corrupt and truncated lines", "[platecycler]") {
    using namespace Slic3r::GUI;
    const std::string good = platecycler_history_line(history_entry("A", 1, 3, 8));
    std::string text = good + "\n"
        "not json at all\n"
        "\n"
        + good.substr(0, good.size() / 2) + "\n"                  // truncated
        "{\"time\":\"x\",\"action\":\"saved\"}\n"                  // missing fields
        "{\"time\":\"t\",\"action\":\"deleted\",\"project\":\"A\",\"plates_total\":8,\"first_plate\":1,\"last_plate\":3,\"loops\":1,\"cooldown_min\":0,\"final_eject\":true}\n"
        "{\"time\":\"t\",\"action\":\"sent\",\"project\":\"A\",\"plates_total\":8,\"first_plate\":5,\"last_plate\":3,\"loops\":1,\"cooldown_min\":0,\"final_eject\":true}\n"
        "[1,2,3]\r\n"
        + platecycler_history_line(history_entry("B", 4, 8, 8, "sent")) + "\r\n"
        + good.substr(0, 20); // no trailing newline, truncated
    const auto entries = platecycler_history_read(text);
    REQUIRE(entries.size() == 2);
    REQUIRE(entries[0].project == "A");
    REQUIRE(entries[1].project == "B");
    REQUIRE(platecycler_history_read("").empty());
    REQUIRE(platecycler_history_read("\n\n{").empty());
}

TEST_CASE("PlateCycler history keeps the newest 200 lines and lists newest first", "[platecycler]") {
    using namespace Slic3r::GUI;
    std::string file;
    for (int i = 1; i <= 205; ++i) {
        auto e = history_entry("P" + std::to_string(i), 1, 1, 1);
        file = platecycler_history_append_trimmed(file, platecycler_history_line(e));
    }
    auto entries = platecycler_history_read(file);
    REQUIRE(entries.size() == platecycler_history_limit);
    REQUIRE(entries.front().project == "P6");
    REQUIRE(entries.back().project == "P205");
    // A corrupt line in the existing file is dropped while trimming, not preserved.
    const std::string with_junk = platecycler_history_append_trimmed("garbage\n" + platecycler_history_line(history_entry("X", 1, 1, 1)) + "\n",
                                                                     platecycler_history_line(history_entry("Y", 1, 1, 1)));
    REQUIRE(with_junk.find("garbage") == std::string::npos);
    REQUIRE(platecycler_history_read(with_junk).size() == 2);
    const auto newest_first = platecycler_history_newest_first(entries);
    REQUIRE(newest_first.front().project == "P205");
    REQUIRE(newest_first.back().project == "P6");
}

TEST_CASE("PlateCycler history text helpers", "[platecycler]") {
    using namespace Slic3r::GUI;
    REQUIRE(platecycler_history_range_text(2, 5, 8) == "plates 2\xE2\x80\x93" "5 of 8");
    REQUIRE(platecycler_history_range_text(3, 3, 8) == "plate 3 of 8");
    REQUIRE(platecycler_history_time_text("2026-12-10T09:01:05") == "10 Dec 09:01");
    REQUIRE(platecycler_history_time_text("2026-01-02T23:59:00") == "2 Jan 23:59");
    REQUIRE(platecycler_history_time_text("garbage") == "garbage");
    REQUIRE(platecycler_history_time_text("2026-13-10T09:01:05") == "2026-13-10T09:01:05");
    const std::string now = platecycler_history_local_iso(std::time(nullptr));
    REQUIRE(now.size() == 19);
    REQUIRE(now[10] == 'T');
}

TEST_CASE("PlateCycler continue-from-plate decision", "[platecycler]") {
    using namespace Slic3r::GUI;
    std::vector<PlateCyclerHistoryEntry> entries{history_entry("Dragon", 1, 3, 8), history_entry("Other", 1, 8, 8)};
    // Same project, stopped early, same plate count.
    auto offer = platecycler_continue_offer(entries, "Dragon", 8, false);
    REQUIRE(offer);
    REQUIRE(offer->from_plate == 4);
    REQUIRE(offer->to_plate == 8);
    REQUIRE(offer->previous.last_plate == 3);
    // Different project with no history, or one that already reached its last plate.
    REQUIRE_FALSE(platecycler_continue_offer(entries, "Nothing", 8, false));
    REQUIRE_FALSE(platecycler_continue_offer(entries, "Other", 8, false));
    // Plate count changed.
    REQUIRE_FALSE(platecycler_continue_offer(entries, "Dragon", 7, false));
    REQUIRE_FALSE(platecycler_continue_offer(entries, "Dragon", 9, false));
    // Current-plate-only sessions and unnamed projects never get an offer.
    REQUIRE_FALSE(platecycler_continue_offer(entries, "Dragon", 8, true));
    entries.push_back(history_entry("Untitled", 1, 2, 8));
    REQUIRE_FALSE(platecycler_continue_offer(entries, "Untitled", 8, false));
    REQUIRE_FALSE(platecycler_continue_offer(entries, "", 8, false));
    // Only the newest entry for the project counts: a later full run cancels the offer, a later partial one replaces it.
    entries.push_back(history_entry("Dragon", 4, 8, 8, "sent"));
    REQUIRE_FALSE(platecycler_continue_offer(entries, "Dragon", 8, false));
    entries.push_back(history_entry("Dragon", 1, 5, 8, "sent"));
    const auto later = platecycler_continue_offer(entries, "Dragon", 8, false);
    REQUIRE(later);
    REQUIRE(later->from_plate == 6);
    REQUIRE_FALSE(platecycler_continue_offer({}, "Dragon", 8, false));
}
