#include <catch2/catch_test_macros.hpp>
#include "slic3r/GUI/VoidSplitterModel.hpp"
#include "libslic3r/TriangleMesh.hpp"
using namespace Slic3r;
using namespace Slic3r::GUI::void_splitter;
namespace {
DynamicPrintConfig printer() {
    DynamicPrintConfig c;
    c.set_key_value("printable_area",new ConfigOptionPoints({Vec2d(0,0),Vec2d(256,0),Vec2d(256,256),Vec2d(0,256)}));
    c.set_key_value("printable_height",new ConfigOptionFloat(256));
    return c;
}
ModelObject* part(Model& model,int slot,Vec3d where) {
    auto* object=model.add_object();
    object->add_volume(make_cube(10,10,10))->config.set_key_value("extruder",new ConfigOptionInt(slot));
    object->add_instance()->set_offset(where);return object;
}
}
TEST_CASE("Void Splitter maps returned colors to original material slots", "[void_splitter]") {
    REQUIRE((color_map({"#123456"},{"#123456FF"})==std::vector<int>{1}));
    REQUIRE_THROWS(color_map({"#123456"},{"#123456GG"}));
    REQUIRE((color_map({"#42c6a5","#6554bc"},{"#6554BC","#111111","#42C6A5"})==std::vector<int>{3,1}));
    REQUIRE((color_map({"#6554bc"},{"#111111","#111111","#6554BC"})==std::vector<int>{3}));
    REQUIRE_THROWS(color_map({"#FF0000"},{"#00FF00"}));
    REQUIRE_THROWS(color_map({"#FF0000"},{"#FF0000","#ff0000"}));
    REQUIRE_THROWS(color_map({"#FF0000","#ff0000"},{"#FF0000"}));
    REQUIRE_THROWS(color_map({"red"},{"#FF0000"}));
}
TEST_CASE("Void Splitter removes one instance and preserves witnesses and painted copies", "[void_splitter]") {
    Model live;
    auto* source=part(live,1,Vec3d(54,65,0));
    source->volumes[0]->mmu_segmentation_facets.set_triangle_from_string(0,"4");
    source->config.set_key_value("wall_loops",new ConfigOptionInt(3));
    source->add_instance()->set_offset(Vec3d(154,65,0));
    source->instances[1]->set_rotation(Vec3d(0,0,.5));
    auto* witness=part(live,2,Vec3d(340,120,0));
    const auto object_id=source->id(),selected_id=source->instances[0]->id(),copy_id=source->instances[1]->id(),witness_id=witness->id();
    const auto copy_matrix=source->instances[1]->get_matrix();
    Model plan(live);remove_source_instance(plan,object_id,selected_id);
    REQUIRE(live.objects[0]->instances.size()==2);
    REQUIRE(plan.objects.size()==2);
    REQUIRE(plan.objects[0]->id()==object_id);
    REQUIRE(plan.objects[0]->instances.size()==1);
    REQUIRE(plan.objects[0]->instances[0]->id()==copy_id);
    REQUIRE(plan.objects[0]->instances[0]->get_matrix().isApprox(copy_matrix));
    REQUIRE(plan.objects[0]->volumes[0]->mmu_segmentation_facets.equals(source->volumes[0]->mmu_segmentation_facets));
    REQUIRE(plan.objects[0]->config.opt_int("wall_loops")==3);
    REQUIRE(plan.objects[1]->id()==witness_id);
    REQUIRE(plan.objects[1]->instances[0]->get_offset().isApprox(Vec3d(340,120,0)));
    REQUIRE_THROWS(remove_source_instance(plan,object_id,selected_id));
}
TEST_CASE("Void Splitter validates arranged color beds without changing their source", "[void_splitter]") {
    Model kit;part(kit,1,Vec3d(20,20,0));part(kit,2,Vec3d(327.2,20,0));
    auto config=printer();
    const auto placements=validate_kit(kit,2,config,{3,1});
    REQUIRE(placements.size()==2);
    REQUIRE(placements[0].plate==0);
    REQUIRE(placements[1].plate==1);
    REQUIRE(placements[1].local_offset.isApprox(Vec3d(20,20,0)));
    REQUIRE(kit.objects[1]->instances[0]->get_offset().isApprox(Vec3d(327.2,20,0)));
}
TEST_CASE("Void Splitter rejects invalid slot mixed beds and collisions", "[void_splitter]") {
    auto config=printer();Model kit;
    auto* a=part(kit,1,Vec3d(20,20,0));
    auto* b=part(kit,2,Vec3d(50,20,0));
    REQUIRE_THROWS(validate_kit(kit,1,config,{1,2}));
    b->volumes[0]->config.set_key_value("extruder",new ConfigOptionInt(1));
    b->instances[0]->set_offset(Vec3d(25,20,0));
    REQUIRE_THROWS(validate_kit(kit,1,config,{1}));
    b->instances[0]->set_offset(Vec3d(255,20,0));
    REQUIRE_THROWS(validate_kit(kit,1,config,{1}));
    b->instances[0]->set_offset(Vec3d(50,20,0));
    b->volumes[0]->config.set_key_value("extruder",new ConfigOptionInt(5));
    REQUIRE_THROWS(validate_kit(kit,1,config,{1,2}));
    a->instances[0]->set_offset(Vec3d(20,20,300));
    REQUIRE_THROWS(validate_kit(kit,1,config,{1,2}));
}
TEST_CASE("Void Splitter respects excluded bed rectangles", "[void_splitter]") {
    auto config=printer();Model kit;part(kit,1,Vec3d(20,20,0));
    config.set_key_value("bed_exclude_area",new ConfigOptionPoints({Vec2d(15,15),Vec2d(40,15),Vec2d(40,40),Vec2d(15,40)}));
    REQUIRE_THROWS(validate_kit(kit,1,config,{1}));
}
TEST_CASE("Void Splitter source eligibility rejects annotations and non-printable instances", "[void_splitter]") {
    Model model;auto* source=part(model,1,Vec3d(20,20,0));
    REQUIRE(eligible_source(*source,0)); // A single solid can be reviewed for a guided seam.
    source->volumes[0]->mmu_segmentation_facets.set_triangle_from_string(0,"4");
    REQUIRE(eligible_source(*source,0));
    source->instances[0]->printable=false;REQUIRE_FALSE(eligible_source(*source,0));
    source->instances[0]->printable=true;source->printable=false;REQUIRE_FALSE(eligible_source(*source,0));
    source->printable=true;
    source->volumes[0]->supported_facets.set_triangle_from_string(0,"4");REQUIRE_FALSE(eligible_source(*source,0));
    source->volumes[0]->supported_facets.reset();
    source->volumes[0]->seam_facets.set_triangle_from_string(0,"4");REQUIRE_FALSE(eligible_source(*source,0));
    source->volumes[0]->seam_facets.reset();
    source->volumes[0]->fuzzy_skin_facets.set_triangle_from_string(0,"4");REQUIRE_FALSE(eligible_source(*source,0));
    source->volumes[0]->fuzzy_skin_facets.reset();
    source->add_volume(make_cube(1,1,1),ModelVolumeType::PARAMETER_MODIFIER);REQUIRE_FALSE(eligible_source(*source,0));
}
TEST_CASE("Void Splitter commits and rolls back without losing live recovery identity", "[void_splitter]") {
    Model live;auto* source=part(live,1,Vec3d(20,20,0));
    const auto model_id=live.id(),object_id=source->id();
    live.set_object_backup_id(*source,777);
    Model before(live);Model plan(live);
    part(plan,2,Vec3d(40,40,0));
    assign_preserving_recovery(live,plan);
    REQUIRE(live.id()==model_id);
    REQUIRE(live.objects[0]->id()==object_id);
    REQUIRE(live.get_object_backup_id(*live.objects[0])==777);
    REQUIRE(live.get_object_backup_id(*live.objects[1])>=778);
    assign_preserving_recovery(live,before);
    REQUIRE(live.objects.size()==1);
    REQUIRE(live.id()==model_id);
    REQUIRE(live.get_object_backup_id(*live.objects[0])==777);
}

TEST_CASE("Unpainted multipart sources retain separate volume identities and generated pins", "[void_splitter]") {
    Model model;
    auto* source = part(model, 1, Vec3d(20,20,0));
    auto* second = source->add_volume(make_cube(4,4,4));
    second->config.set_key_value("extruder", new ConfigOptionInt(2));
    REQUIRE(eligible_source(*source,0));
    std::vector<KitPlacement> placements(4);
    set_source_volumes(placements, *source, {1,0,-1,1});
    CHECK(placements[0].source_volume == 1);
    CHECK(placements[1].source_volume == 0);
    CHECK(placements[2].source_volume == -1);
    CHECK_THROWS(set_source_volumes(placements,*source,{1,2,-1,1}));
    CHECK_THROWS(set_source_volumes(placements,*source,{1,1,-1,1}));
    CHECK_THROWS(set_source_volumes(placements,*source,{1,0}));
    second->seam_facets.set_triangle_from_string(0,"4");
    CHECK_FALSE(eligible_source(*source,0));
}
TEST_CASE("Small diagonal parts sharing bounding boxes can have separated footprints", "[void_splitter]") {
    Model kit;
    auto diagonal = [&](double y) {
        auto* obj = kit.add_object();
        obj->add_volume(make_cube(8, 0.8, 0.5));
        auto* inst = obj->add_instance();
        inst->set_rotation(Vec3d(0,0,0.7853981633974483));
        inst->set_offset(Vec3d(20,y,0));
        return inst;
    };
    diagonal(20);
    auto* second = diagonal(22);
    auto config = printer();
    config.set_key_value("bed_exclude_area",new ConfigOptionPoints({Vec2d(24,20),Vec2d(25,20),Vec2d(25,21),Vec2d(24,21)}));
    REQUIRE(validate_kit(kit,1,config,{1}).size() == 2);
    second->set_offset(Vec3d(20,20.2,0));
    REQUIRE_THROWS(validate_kit(kit,1,config,{1}));
}


TEST_CASE("Void Splitter profile snapshot includes optional settings and palette order", "[void_splitter]") {
    auto original = DynamicPrintConfig::full_print_config();
    original.set_key_value("filament_colour", new ConfigOptionStrings({"#7653AB","#28BCAE"}));
    const DynamicPrintConfig snapshot(original);
    REQUIRE(snapshot == original);
    original.set_key_value("filament_colour", new ConfigOptionStrings({"#28BCAE","#7653AB"}));
    CHECK_FALSE(snapshot == original);
    original = snapshot;
    original.set_key_value("layer_height",new ConfigOptionFloat(0.731));
    CHECK_FALSE(snapshot == original);
}
