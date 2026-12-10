#include <catch2/catch_test_macros.hpp>
#include "slic3r/GUI/ZipDrop.hpp"
#include <set>
#include <string>
#include <vector>
using namespace Slic3r::GUI;

TEST_CASE("Zip drop classifies model files", "[zip_drop]") {
    CHECK(zip_drop_classify("part.stl") == ZipEntryKind::Model);
    CHECK(zip_drop_classify("a/b/c/part.obj") == ZipEntryKind::Model);
    CHECK(zip_drop_classify("a\\b\\part.step") == ZipEntryKind::Model);
    CHECK(zip_drop_classify("PART.STL") == ZipEntryKind::Model);
    CHECK(zip_drop_classify("x.stp") == ZipEntryKind::Model);
    CHECK(zip_drop_classify("x.oltp") == ZipEntryKind::Model);
    CHECK(zip_drop_classify("x.drc") == ZipEntryKind::Model);
    CHECK(zip_drop_classify("x.glb") == ZipEntryKind::Model);
    CHECK(zip_drop_classify("x.fbx") == ZipEntryKind::Model);
    CHECK(zip_drop_classify("x.amf") == ZipEntryKind::Model);
}

TEST_CASE("Zip drop skips hidden, unsafe and non-model entries", "[zip_drop]") {
    CHECK(zip_drop_classify("") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify("folder/") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify("folder\\") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify("__MACOSX/._part.stl") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify("a/__MACOSX/part.stl") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify(".hidden.stl") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify("dir/.hidden.stl") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify("../evil.stl") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify("a/../evil.stl") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify("a\\..\\evil.stl") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify("pack.zip.amf") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify("PACK.ZIP.AMF") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify("photo.png") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify("photo.JPG") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify("readme.txt") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify("print.gcode") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify("logo.svg") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify("inner.zip") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify("scene.gltf") == ZipEntryKind::Skip);
    CHECK(zip_drop_classify("noextension") == ZipEntryKind::Skip);
}

TEST_CASE("Zip drop treats 3mf as a project", "[zip_drop]") {
    CHECK(zip_drop_classify("proj.3mf") == ZipEntryKind::Project);
    CHECK(zip_drop_classify("a/b/PROJ.3MF") == ZipEntryKind::Project);
}

TEST_CASE("Zip drop unique names avoid case-insensitive collisions", "[zip_drop]") {
    std::set<std::string> used;
    CHECK(zip_drop_unique_name("part.stl", used) == "part.stl");
    CHECK(zip_drop_unique_name("PART.STL", used) == "PART (2).STL");
    CHECK(zip_drop_unique_name("part.stl", used) == "part (3).stl");
    CHECK(zip_drop_unique_name("other.stl", used) == "other.stl");
    CHECK(used.size() == 4);
}

TEST_CASE("Zip drop unique names are Windows safe", "[zip_drop]") {
    std::set<std::string> used;
    CHECK(zip_drop_unique_name("a<b>c:d\"e/f\\g|h?i*j.stl", used) == "a_b_c_d_e_f_g_h_i_j.stl");
    CHECK(zip_drop_unique_name(std::string("a\x01" "b.stl"), used) == "a_b.stl");
    CHECK(zip_drop_unique_name("", used) == "model");
    CHECK(zip_drop_unique_name("", used) == "model (2)");
}

TEST_CASE("Zip drop plan counts a mixed archive", "[zip_drop]") {
    std::vector<ZipDropEntry> entries = {
        {"a.stl", 100}, {"dir/", 0}, {"b.obj", 200}, {"readme.txt", 10}, {"proj.3mf", 300}, {"__MACOSX/._a.stl", 5},
    };
    const ZipDropPlan plan = zip_drop_plan(entries);
    CHECK(plan.models == std::vector<size_t>{0, 2});
    CHECK(plan.projects == std::vector<size_t>{4});
    CHECK(plan.skipped == 3);
    CHECK(plan.too_large == 0);
    CHECK_FALSE(zip_drop_is_single_project(plan));
}

TEST_CASE("Zip drop plan skips empty files", "[zip_drop]") {
    const ZipDropPlan plan = zip_drop_plan({{"a.stl", 0}, {"b.stl", 1}});
    CHECK(plan.models == std::vector<size_t>{1});
    CHECK(plan.skipped == 1);
}

TEST_CASE("Zip drop plan rejects oversize files", "[zip_drop]") {
    const ZipDropPlan plan = zip_drop_plan({{"a.stl", zip_drop_max_file_bytes}, {"b.stl", zip_drop_max_file_bytes + 1}});
    CHECK(plan.models == std::vector<size_t>{0});
    CHECK(plan.too_large == 1);
}

TEST_CASE("Zip drop plan enforces the total size limit", "[zip_drop]") {
    std::vector<ZipDropEntry> entries;
    for (int i = 0; i < 5; ++i)
        entries.push_back({"p" + std::to_string(i) + ".stl", zip_drop_max_file_bytes});
    const ZipDropPlan plan = zip_drop_plan(entries);
    CHECK(plan.models.size() == 4);
    CHECK(plan.too_large == 1);
}

TEST_CASE("Zip drop plan enforces the file count limit", "[zip_drop]") {
    std::vector<ZipDropEntry> entries;
    for (size_t i = 0; i < zip_drop_max_files + 3; ++i)
        entries.push_back({"p" + std::to_string(i) + ".stl", 10});
    const ZipDropPlan plan = zip_drop_plan(entries);
    CHECK(plan.models.size() == zip_drop_max_files);
    CHECK(plan.too_large == 3);
}

TEST_CASE("Zip drop detects a lone project", "[zip_drop]") {
    CHECK(zip_drop_is_single_project(zip_drop_plan({{"proj.3mf", 10}, {"readme.txt", 5}})));
    CHECK_FALSE(zip_drop_is_single_project(zip_drop_plan({{"proj.3mf", 10}, {"a.stl", 5}})));
    CHECK_FALSE(zip_drop_is_single_project(zip_drop_plan({{"a.3mf", 10}, {"b.3mf", 5}})));
    CHECK_FALSE(zip_drop_is_single_project(zip_drop_plan({})));
}
