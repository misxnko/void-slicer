#pragma once

// Carrying a project's choices across a printer switch.
//
// A project is made of things the user chose for the part (which material and colour sits in
// which slot, layer height, walls, infill, supports, brim, seam ...) and things that belong to
// the machine (speeds, accelerations, start G-code ...). Switching printer used to replace both:
// the process became whatever that printer had last used and the filaments whatever it defaults
// to. capture_project_carry() remembers the first kind before the switch and
// apply_project_carry() puts it back on the presets of the new printer, leaving the machine
// side to the new printer's own profiles.

#include <algorithm>
#include <cmath>
#include <limits>
#include <string>
#include <vector>

#include "libslic3r/PresetBundle.hpp"

namespace Slic3r::GUI {

// Process settings that describe the part rather than the machine.
inline const std::vector<std::string>& project_carry_process_keys()
{
    static const std::vector<std::string> keys = {
        "layer_height", "initial_layer_print_height",
        "wall_loops", "wall_generator", "wall_sequence", "detect_thin_wall", "only_one_wall_top",
        "top_shell_layers", "top_shell_thickness", "bottom_shell_layers", "bottom_shell_thickness",
        "top_surface_pattern", "bottom_surface_pattern",
        "sparse_infill_density", "sparse_infill_pattern", "infill_combination",
        "enable_support", "support_type", "support_style", "support_threshold_angle", "support_on_build_plate_only",
        "raft_layers",
        "brim_type", "brim_width", "brim_object_gap", "skirt_loops",
        "seam_position", "ironing_type", "spiral_mode", "fuzzy_skin", "print_sequence",
    };
    return keys;
}

struct ProjectCarry
{
    bool                     valid = false;
    std::string              printer_name;
    // One entry per project filament slot.
    std::vector<std::string> filament_names;
    std::vector<std::string> filament_aliases;
    std::vector<std::string> filament_types;
    std::vector<std::string> filament_colours;
    std::vector<std::string> filament_multi_colours;
    std::string              process_name;
    std::string              process_alias;
    double                   layer_height = 0.;
    // The part settings as they were, edits included, and which of them to carry.
    DynamicPrintConfig       process_values;
    std::vector<std::string> process_keys;
};

struct ProjectCarryResult
{
    size_t      filaments_kept       = 0; // slots that hold the same preset, or its equivalent for the new printer
    size_t      filaments_other_type = 0; // slots for which the new printer has no preset of that material
    size_t      settings_carried     = 0; // process settings that had to be changed on the new preset
    bool        process_switched     = false;
    std::string process_name;
};

namespace project_carry_detail {

inline std::string filament_type_of(const Preset& preset)
{
    const auto* types = preset.config.option<ConfigOptionStrings>("filament_type");
    return types && !types->values.empty() ? types->values.front() : std::string();
}

inline std::vector<double> floats_of(const DynamicPrintConfig& config, const char* key)
{
    const ConfigOption* opt = config.option(key);
    if (const auto* plain = dynamic_cast<const ConfigOptionFloats*>(opt))
        return plain->values;
    if (const auto* nullable = dynamic_cast<const ConfigOptionFloatsNullable*>(opt))
        return nullable->values;
    return {};
}

inline bool usable(const Preset& preset)
{
    return preset.is_compatible && preset.is_visible && !preset.is_default && !preset.is_external;
}

inline bool same_shape(const ConfigOption& a, const ConfigOption& b)
{
    if (a.type() != b.type())
        return false;
    const auto* va = dynamic_cast<const ConfigOptionVectorBase*>(&a);
    const auto* vb = dynamic_cast<const ConfigOptionVectorBase*>(&b);
    if ((va == nullptr) != (vb == nullptr))
        return false;
    return va == nullptr || va->size() == vb->size();
}

} // namespace project_carry_detail

// Call before the printer preset changes.
inline ProjectCarry capture_project_carry(const PresetBundle& bundle)
{
    using namespace project_carry_detail;
    ProjectCarry carry;
    carry.printer_name = bundle.printers.get_edited_preset().name;

    for (const std::string& name : bundle.filament_presets) {
        const Preset* preset = bundle.filaments.find_preset(name, false);
        carry.filament_names.push_back(name);
        carry.filament_aliases.push_back(preset ? preset->alias : std::string());
        carry.filament_types.push_back(preset ? filament_type_of(*preset) : std::string());
    }
    if (const auto* colours = bundle.project_config.option<ConfigOptionStrings>("filament_colour"))
        carry.filament_colours = colours->values;
    if (const auto* colours = bundle.project_config.option<ConfigOptionStrings>("filament_multi_colour"))
        carry.filament_multi_colours = colours->values;

    const Preset& process = bundle.prints.get_edited_preset();
    carry.process_name  = process.name;
    carry.process_alias = process.alias;
    if (process.config.has("layer_height"))
        carry.layer_height = process.config.opt_float("layer_height");

    carry.process_keys = project_carry_process_keys();
    // What the user edited and has not saved goes along too, whatever it is.
    for (const std::string& key : bundle.prints.current_dirty_options())
        if (std::find(carry.process_keys.begin(), carry.process_keys.end(), key) == carry.process_keys.end())
            carry.process_keys.push_back(key);
    carry.process_keys.erase(std::remove_if(carry.process_keys.begin(), carry.process_keys.end(),
                                            [&process](const std::string& key) { return !process.config.has(key); }),
                             carry.process_keys.end());
    carry.process_values.apply_only(process.config, carry.process_keys);

    carry.valid = true;
    return carry;
}

// A layer height the new printer's nozzle cannot do would only be rejected later; bring it into range.
inline void fit_project_carry_to_printer(ProjectCarry& carry, const DynamicPrintConfig& printer_config)
{
    using namespace project_carry_detail;
    double lowest = 0., highest = 0.;
    for (double v : floats_of(printer_config, "min_layer_height"))
        if (v > 0.)
            lowest = std::max(lowest, v);
    for (double v : floats_of(printer_config, "max_layer_height"))
        if (v > 0.)
            highest = highest == 0. ? v : std::min(highest, v);
    if (highest > 0. && lowest > highest)
        return; // nonsense limits; leave the values alone

    for (const char* key : {"layer_height", "initial_layer_print_height"}) {
        auto* opt = carry.process_values.option<ConfigOptionFloat>(key);
        if (opt == nullptr)
            continue;
        if (lowest > 0. && opt->value < lowest)
            opt->value = lowest;
        if (highest > 0. && opt->value > highest)
            opt->value = highest;
    }
    if (const auto* opt = carry.process_values.option<ConfigOptionFloat>("layer_height"))
        carry.layer_height = opt->value;
}

// The preset of the new printer that stands for the one a slot held: the same preset if it still
// fits, else the same product for this printer (presets share an alias across printers), else
// the same material, a generic one for preference. Empty when the printer has nothing of that material.
inline std::string equivalent_filament(const PresetBundle& bundle, const ProjectCarry& carry, size_t slot)
{
    using namespace project_carry_detail;
    const std::string& name  = carry.filament_names[slot];
    const std::string& alias = carry.filament_aliases[slot];
    const std::string& type  = carry.filament_types[slot];

    const Preset* best       = nullptr;
    int           best_score = 0;
    for (const Preset& preset : bundle.filaments()) {
        if (!usable(preset))
            continue;
        int score = 0;
        if (preset.name == name)
            score = 100;
        else if (!alias.empty() && preset.alias == alias)
            score = 80;
        else if (!type.empty() && filament_type_of(preset) == type) {
            score = 10;
            if (preset.is_system)
                score += 5;
            if (preset.name.find("Generic") != std::string::npos || preset.alias.find("Generic") != std::string::npos)
                score += 20;
            // "Generic PLA" before "Generic PLA Silk", "Generic PLA-CF" ...
            const std::string& label = preset.alias.empty() ? preset.name : preset.alias;
            if (label.size() <= std::string("Generic ").size() + type.size())
                score += 10;
        }
        if (score > best_score) {
            best_score = score;
            best       = &preset;
        }
    }
    return best ? best->name : std::string();
}

// The process of the new printer that stands for the one the project used: the same one if it
// still fits, else the same product for this printer, else the one closest in layer height
// (the one already selected wins a tie, so a remembered choice survives when it is as good).
inline std::string equivalent_process(const PresetBundle& bundle, const ProjectCarry& carry)
{
    using namespace project_carry_detail;
    const std::string current = bundle.prints.get_edited_preset().name;

    const Preset* best       = nullptr;
    double        best_score = -std::numeric_limits<double>::max();
    for (const Preset& preset : bundle.prints()) {
        if (!usable(preset))
            continue;
        double score = 0.;
        if (preset.name == carry.process_name)
            score = 1000.;
        else if (!carry.process_alias.empty() && preset.alias == carry.process_alias)
            score = 900.;
        else {
            const double height = preset.config.has("layer_height") ? preset.config.opt_float("layer_height") : 0.;
            score = carry.layer_height > 0. ? -std::abs(height - carry.layer_height) * 1000. : 0.;
            if (preset.name == current)
                score += 0.4; // less than the smallest real step in layer height (0.01 mm scores 10)
            else if (preset.is_system)
                score += 0.2;
        }
        if (score > best_score) {
            best_score = score;
            best       = &preset;
        }
    }
    return best ? best->name : std::string();
}

// Call after the new printer is selected and the compatible presets have been chosen for it.
inline ProjectCarryResult apply_project_carry(PresetBundle& bundle, const ProjectCarry& carry)
{
    using namespace project_carry_detail;
    ProjectCarryResult result;
    if (!carry.valid)
        return result;

    // Filaments: the slots the project had keep their material and colour.
    const size_t slots = std::min(carry.filament_names.size(), bundle.filament_presets.size());
    for (size_t slot = 0; slot < slots; ++slot) {
        const std::string name = equivalent_filament(bundle, carry, slot);
        if (name.empty()) {
            ++result.filaments_other_type;
            continue;
        }
        bundle.filament_presets[slot] = name;
        ++result.filaments_kept;
    }
    if (slots > 0 && bundle.filaments.get_edited_preset().name != bundle.filament_presets.front())
        bundle.filaments.select_preset_by_name(bundle.filament_presets.front(), false);

    const auto restore_colours = [&bundle, slots](const char* key, const std::vector<std::string>& saved) {
        auto* colours = bundle.project_config.option<ConfigOptionStrings>(key);
        if (colours == nullptr)
            return;
        for (size_t slot = 0; slot < slots && slot < saved.size() && slot < colours->values.size(); ++slot)
            colours->values[slot] = saved[slot];
    };
    restore_colours("filament_colour", carry.filament_colours);
    restore_colours("filament_multi_colour", carry.filament_multi_colours);

    // Process: the nearest profile of the new printer, then the part settings on top of it.
    const std::string process = equivalent_process(bundle, carry);
    if (!process.empty() && process != bundle.prints.get_edited_preset().name)
        result.process_switched = bundle.prints.select_preset_by_name(process, false);

    DynamicPrintConfig& target = bundle.prints.get_edited_preset().config;
    for (const std::string& key : carry.process_keys) {
        const ConfigOption* from = carry.process_values.option(key);
        const ConfigOption* to   = target.option(key);
        if (from == nullptr || to == nullptr || !same_shape(*from, *to) || *from == *to)
            continue;
        target.set_key_value(key, from->clone());
        ++result.settings_carried;
    }
    result.process_name = bundle.prints.get_edited_preset().name;
    return result;
}

// One line for the notification shown after the switch.
inline std::string project_carry_summary(const ProjectCarry& carry, const ProjectCarryResult& result)
{
    std::string text = "Kept from " + carry.printer_name + ": ";
    text += std::to_string(result.filaments_kept) + (result.filaments_kept == 1 ? " filament" : " filaments") + " with colours";
    if (result.settings_carried > 0)
        text += ", " + std::to_string(result.settings_carried) + (result.settings_carried == 1 ? " print setting" : " print settings");
    text += ". Process: " + result.process_name + ".";
    if (result.filaments_other_type > 0)
        text += " " + std::to_string(result.filaments_other_type) +
                (result.filaments_other_type == 1 ? " slot has" : " slots have") +
                " no matching material on this printer; check the filament list.";
    return text;
}

} // namespace Slic3r::GUI
