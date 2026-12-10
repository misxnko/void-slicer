#include <catch2/catch_test_macros.hpp>
#include "slic3r/GUI/ProjectFilamentSelection.hpp"

using namespace Slic3r;

TEST_CASE("Changing printer preserves filament indices and colours even before importing a model", "[void_slicer][project_filaments]")
{
    PresetBundle bundle;
    AppConfig settings;
    const auto printer = bundle.printers.get_selected_preset_name();
    settings.set_printer_setting(printer, "filament_colors", "#FFFF00");
    const auto material = bundle.filaments.get_selected_preset_name();
    bundle.filament_presets.assign(4, material);
    auto& colors = bundle.project_config.option<ConfigOptionStrings>("filament_colour")->values;
    colors = {"#111111", "#8899AA", "#A00060", "#117755"};
    const auto original = colors;
    GUI::restore_remembered_printer_settings(bundle, settings, true);
    REQUIRE(colors == original);
    REQUIRE(bundle.filament_presets.size() == 4);
    REQUIRE(GUI::physical_filament_target(4, 1) == 4);
    auto& swatches = bundle.project_config.option<ConfigOptionStrings>("filament_multi_colour")->values;
    swatches = original;
    swatches[1] = "#8899AA,#BB2200";
    bundle.set_num_filaments(5, "#FFFFFF");
    REQUIRE(swatches[1] == "#8899AA,#BB2200");
    REQUIRE(colors[3] == original[3]);
    GUI::restore_remembered_printer_settings(bundle, settings, false);
    REQUIRE(bundle.filament_presets.size() == 1);
    REQUIRE(colors == std::vector<std::string>{"#FFFF00"});
    REQUIRE(GUI::physical_filament_target(2, 4) == 4);
}
