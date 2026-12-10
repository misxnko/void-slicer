#pragma once

#include "libslic3r/PresetBundle.hpp"
#include "libslic3r/AppConfig.hpp"

namespace Slic3r::GUI {

// Filament assignments address project slots independently of the installed tool count.
inline size_t physical_filament_target(size_t project_slots, size_t nozzle_count)
{
    return std::max(project_slots, nozzle_count);
}

inline void restore_remembered_printer_settings(PresetBundle& bundle, AppConfig& config, bool keep_project_slots)
{
    if (!keep_project_slots) {
        bundle.update_selections(config);
        return;
    }

    const auto process = config.get_printer_setting(bundle.printers.get_selected_preset_name(), PRESET_PRINT_NAME);
    const Preset* preset = process.empty() ? nullptr : bundle.prints.find_preset(process);
    if (preset && preset->is_visible && bundle.prints.select_preset_by_name(process, false))
        bundle.update_compatible(PresetSelectCompatibleType::Always);
}

} // namespace Slic3r::GUI
