#include <catch2/catch_test_macros.hpp>
#include "slic3r/GUI/UniversalSwitch.hpp"

using namespace Slic3r;
using namespace Slic3r::GUI;

namespace {

Preset& add_filament(PresetBundle& bundle, const std::string& name, const std::string& alias, const std::string& type)
{
    DynamicPrintConfig config = bundle.filaments.default_preset().config;
    config.option<ConfigOptionStrings>("filament_type", true)->values = {type};
    Preset& preset = bundle.filaments.load_preset("", name, config, false);
    preset.alias         = alias;
    preset.is_compatible = true;
    preset.is_visible    = true;
    return preset;
}

Preset& add_process(PresetBundle& bundle, const std::string& name, const std::string& alias, double layer_height, int walls)
{
    DynamicPrintConfig config = bundle.prints.default_preset().config;
    config.set_key_value("layer_height", new ConfigOptionFloat(layer_height));
    config.set_key_value("wall_loops", new ConfigOptionInt(walls));
    Preset& preset = bundle.prints.load_preset("", name, config, false);
    preset.alias         = alias;
    preset.is_compatible = true;
    preset.is_visible    = true;
    return preset;
}

void set_compatible(PresetCollection& presets, const std::string& name, bool compatible)
{
    Preset* preset = presets.find_preset(name, false);
    REQUIRE(preset != nullptr);
    preset->is_compatible = compatible;
}

} // namespace

TEST_CASE("A printer switch keeps each slot's material, its colour and the part settings", "[void_slicer][universal_switch]")
{
    PresetBundle bundle;
    add_filament(bundle, "Brand PLA Basic @A", "Brand PLA Basic", "PLA");
    add_filament(bundle, "Brand PETG @A", "Brand PETG", "PETG");
    add_filament(bundle, "Brand TPU @A", "Brand TPU", "TPU");
    add_filament(bundle, "Brand PLA Basic @B", "Brand PLA Basic", "PLA");
    add_filament(bundle, "Generic PETG @B", "Generic PETG", "PETG");
    add_filament(bundle, "Generic PETG-CF @B", "Generic PETG-CF", "PETG");
    add_filament(bundle, "Generic PLA @B", "Generic PLA", "PLA");
    add_process(bundle, "0.08mm Fine @A", "0.08mm Fine", 0.08, 5);
    add_process(bundle, "0.20mm Standard @B", "0.20mm Standard", 0.20, 2);
    add_process(bundle, "0.10mm Fine @B", "0.10mm Fine", 0.10, 2);

    // The project on printer A: three slots, an edited process.
    bundle.filament_presets = {"Brand PLA Basic @A", "Brand PETG @A", "Brand TPU @A"};
    bundle.project_config.option<ConfigOptionStrings>("filament_colour", true)->values = {"#112233", "#445566", "#778899"};
    REQUIRE(bundle.prints.select_preset_by_name("0.08mm Fine @A", true));
    bundle.prints.get_edited_preset().config.set_key_value("sparse_infill_density", new ConfigOptionPercent(42));
    ProjectCarry carry = capture_project_carry(bundle);
    REQUIRE(carry.valid);
    REQUIRE(carry.filament_types == std::vector<std::string>{"PLA", "PETG", "TPU"});

    // What switching to printer B leaves behind: its own defaults everywhere.
    for (const char* name : {"Brand PLA Basic @A", "Brand PETG @A", "Brand TPU @A"})
        set_compatible(bundle.filaments, name, false);
    bundle.filament_presets = {"Generic PLA @B", "Generic PLA @B", "Generic PLA @B", "Generic PLA @B"};
    bundle.project_config.option<ConfigOptionStrings>("filament_colour")->values = {"#FFFFFF", "#FFFFFF", "#FFFFFF", "#FFFFFF"};
    REQUIRE(bundle.prints.select_preset_by_name("0.20mm Standard @B", true));
    // After the selection moved: find_preset() hands out the edited copy of the selected preset.
    set_compatible(bundle.prints, "0.08mm Fine @A", false);

    const ProjectCarryResult result = apply_project_carry(bundle, carry);

    // Same product where the new printer has it, same material otherwise, plain generic before a filled one.
    REQUIRE(bundle.filament_presets[0] == "Brand PLA Basic @B");
    REQUIRE(bundle.filament_presets[1] == "Generic PETG @B");
    // Nothing of that material: the slot is left as the printer set it, and reported.
    REQUIRE(bundle.filament_presets[2] == "Generic PLA @B");
    REQUIRE(result.filaments_kept == 2);
    REQUIRE(result.filaments_other_type == 1);
    // A slot the project did not have is not touched.
    REQUIRE(bundle.filament_presets.size() == 4);
    const auto& colours = bundle.project_config.option<ConfigOptionStrings>("filament_colour")->values;
    REQUIRE(colours == std::vector<std::string>{"#112233", "#445566", "#778899", "#FFFFFF"});

    // The nearest layer height of the new printer, with the project's own values on top.
    REQUIRE(result.process_switched);
    REQUIRE(result.process_name == "0.10mm Fine @B");
    const DynamicPrintConfig& process = bundle.prints.get_edited_preset().config;
    REQUIRE(process.opt_float("layer_height") == 0.08);
    REQUIRE(process.opt_int("wall_loops") == 5);
    REQUIRE(process.option<ConfigOptionPercent>("sparse_infill_density")->value == 42);
    REQUIRE(result.settings_carried >= 3);
    REQUIRE(project_carry_summary(carry, result).find("2 filaments") != std::string::npos);
}

TEST_CASE("A carried layer height is brought into the range of the new nozzle", "[void_slicer][universal_switch]")
{
    PresetBundle bundle;
    add_process(bundle, "0.08mm Fine @A", "0.08mm Fine", 0.08, 2);
    REQUIRE(bundle.prints.select_preset_by_name("0.08mm Fine @A", true));
    ProjectCarry carry = capture_project_carry(bundle);

    DynamicPrintConfig printer;
    printer.set_key_value("min_layer_height", new ConfigOptionFloats({0.2, 0.16}));
    printer.set_key_value("max_layer_height", new ConfigOptionFloats({0.56, 0.42}));
    fit_project_carry_to_printer(carry, printer);
    REQUIRE(carry.process_values.opt_float("layer_height") == 0.2);
    REQUIRE(carry.layer_height == 0.2);

    carry.process_values.set_key_value("layer_height", new ConfigOptionFloat(0.6));
    fit_project_carry_to_printer(carry, printer);
    REQUIRE(carry.process_values.opt_float("layer_height") == 0.42);
}

TEST_CASE("A process that still fits the new printer stays, and nothing is counted as carried", "[void_slicer][universal_switch]")
{
    PresetBundle bundle;
    add_process(bundle, "My plaques 0.08", "", 0.08, 4);
    add_process(bundle, "0.08mm Fine @B", "0.08mm Fine", 0.08, 2);
    REQUIRE(bundle.prints.select_preset_by_name("My plaques 0.08", true));
    const ProjectCarry carry = capture_project_carry(bundle);
    const ProjectCarryResult result = apply_project_carry(bundle, carry);
    REQUIRE_FALSE(result.process_switched);
    REQUIRE(result.process_name == "My plaques 0.08");
    REQUIRE(result.settings_carried == 0);
    REQUIRE_FALSE(ProjectCarry().valid);
    REQUIRE(apply_project_carry(bundle, ProjectCarry()).process_name.empty());
}
