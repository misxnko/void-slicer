#pragma once
#include "libslic3r/Model.hpp"
#include "libslic3r/PrintConfig.hpp"
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <optional>
#include <cctype>
#include <set>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace Slic3r { namespace GUI { namespace void_splitter {
inline bool eligible_source(const ModelObject& object,size_t instance) {
    if (!object.printable || instance >= object.instances.size() || !object.instances[instance]->printable ||
        object.volumes.empty() || object.has_custom_layering() || !object.layer_config_ranges.empty() ||
        !object.brim_points.empty() || !object.sla_support_points.empty() || !object.sla_drain_holes.empty() ||
        !object.cut_connectors.empty() || object.is_cut())
        return false;
    return std::all_of(object.volumes.begin(), object.volumes.end(), [](const ModelVolume* volume) {
        return volume && volume->is_model_part() && !volume->mesh().empty() &&
            !volume->is_text() && !volume->is_svg() && !volume->is_cut_connector() &&
            volume->supported_facets.empty() && volume->seam_facets.empty() && volume->fuzzy_skin_facets.empty() &&
            volume->texture_displacement_facets_all_empty();
    });
}
inline std::string rgb(std::string value) {
    if ((value.size() != 7 && value.size() != 9) || value[0] != '#' || !std::all_of(value.begin()+1,value.end(),[](unsigned char c){return std::isxdigit(c);}))
        throw std::runtime_error("Void Splitter returned an invalid filament color");
    value.resize(7); // Orca profiles may include an alpha byte after the filament RGB.
    std::transform(value.begin(),value.end(),value.begin(),[](unsigned char c){return char(std::toupper(c));});
    return value;
}
inline std::vector<int> color_map(const std::vector<std::string>& returned, const std::vector<std::string>& active) {
    if (returned.empty() || returned.size()>4) throw std::runtime_error("The returned kit must use one to four filament colors");
    std::vector<int> mapping; std::set<std::string> unique;
    for (auto value: returned) {
        value=rgb(value);
        if (!unique.insert(value).second) throw std::runtime_error("Void Splitter returned duplicate color slots");
        int match=-1;
        for (size_t i=0;i<active.size();++i) if (rgb(active[i])==value) {
            if (match!=-1) throw std::runtime_error("Two active filament slots have the same color; give them distinct colors before splitting");
            match=int(i)+1;
        }
        if (match<1) throw std::runtime_error("A returned color is absent from the active project; the original has been kept");
        mapping.push_back(match);
    }
    return mapping;
}
struct KitPlacement {
    int plate;
    Vec3d local_offset;
    int source_volume = -1; // Generated connectors have no source-volume overrides.
};
void set_source_volumes(std::vector<KitPlacement>& placements, const ModelObject& source,
                        const std::vector<int>& indices);

std::vector<KitPlacement> validate_kit(Model& kit, int plate_count, const DynamicPrintConfig& config,
    const std::vector<int>& mapping);
inline std::pair<int,int> find_source(Model& model, ObjectID object_id, ObjectID instance_id) {
    for(size_t o=0;o<model.objects.size();++o)if(model.objects[o]->id()==object_id)
        for(size_t i=0;i<model.objects[o]->instances.size();++i)if(model.objects[o]->instances[i]->id()==instance_id)return {int(o),int(i)};
    throw std::runtime_error("The original model or instance is no longer in this project");
}
inline void remove_source_instance(Model& model, ObjectID object_id, ObjectID instance_id) {
    const auto where=find_source(model,object_id,instance_id);
    if(model.objects[where.first]->instances.size()==1)model.delete_object(where.first);
    else model.objects[where.first]->delete_instance(where.second);
}
inline void assign_preserving_recovery(Model& live,const Model& replacement) {
    // Copy assignment intentionally retains the destination's recovery directory,
    // object backup-ID map and next backup ID. Moving a temporary Model would erase them.
    live=replacement;
}

// ---- Create Cradle (Void Care) helpers. Pure functions, no wx. ----

// Layer height for the generated cradle. The reference is 0.28 mm on a 0.4 mm nozzle and scales with the
// nozzle (0.28 * nozzle / 0.4), rounded to 0.01 mm. It never exceeds 75% of the nozzle (Print validation
// rejects layers taller than the nozzle allows) nor the printer's max_layer_height when that is > 0.
inline double cradle_layer_height(double nozzle_diameter, double max_layer_height = 0.) {
    constexpr double reference = 0.28;
    if (!std::isfinite(nozzle_diameter) || nozzle_diameter <= 0) return reference;
    double height = std::round(reference * (nozzle_diameter / 0.4) * 100.0 + 1e-6) / 100.0;
    height = std::min(height, std::floor(nozzle_diameter * 0.75 * 100.0 + 1e-6) / 100.0);
    if (std::isfinite(max_layer_height) && max_layer_height > 0) height = std::min(height, max_layer_height);
    return std::max(0.01, height);
}

// ---- Cradle options (the "Create Cradle with Options" dialog and the worker's settings.json) ----
constexpr double cradle_default_clearance_mm = 1.35;
constexpr double cradle_default_shell_mm = 1.55;
constexpr double cradle_default_scoop_mm = 24.0;

struct CradleOptions {
    std::string style = "auto";        // auto|flat|block|tall|long|organic
    std::string orientation = "auto";  // auto|as-is|front|side
    double clearance_mm = cradle_default_clearance_mm;  // 0.45 - 4
    double shell_mm = cradle_default_shell_mm;          // 1.2 - 4; the default value means "choose for the nozzle"
    double finger_scoop_mm = cradle_default_scoop_mm;   // 16 - 44
    double depth_mm = 0.0;                              // 0 = automatic, else 1 - 40
};

// Wall thickness as a whole number of perimeter widths (line width about 1.125 x nozzle, at least 3 lines),
// clamped to 1.2 - 4 mm and never below the 1.55 mm default for nozzles up to 0.4 mm.
inline double cradle_shell_for_nozzle(double nozzle_diameter) {
    if (!std::isfinite(nozzle_diameter) || nozzle_diameter <= 0.4 + 1e-9) return cradle_default_shell_mm;
    const double width = 1.125 * nozzle_diameter;
    const double lines = std::max(3.0, std::ceil(cradle_default_shell_mm / width - 1e-9));
    const double shell = std::round(lines * width * 100.0 + 1e-6) / 100.0;
    return std::max(1.2, std::min(4.0, std::max(cradle_default_shell_mm, shell)));
}

// Empty string when every field is valid, else one plain sentence naming the field and its range.
inline std::string validate_cradle_options(const CradleOptions& o) {
    static const char* styles[] = {"auto", "flat", "block", "tall", "long", "organic"};
    static const char* orientations[] = {"auto", "as-is", "front", "side"};
    const auto in = [](double v, double lo, double hi) { return std::isfinite(v) && v >= lo && v <= hi; };
    if (std::find(std::begin(styles), std::end(styles), o.style) == std::end(styles))
        return "Style must be Auto, Flat, Block, Tall, Long or Organic.";
    if (std::find(std::begin(orientations), std::end(orientations), o.orientation) == std::end(orientations))
        return "Orientation must be Auto, As placed, Front up or Side up.";
    if (!in(o.clearance_mm, 0.45, 4.0)) return "Clearance must be between 0.45 and 4 mm.";
    if (!in(o.shell_mm, 1.2, 4.0)) return "Wall must be between 1.2 and 4 mm.";
    if (!in(o.finger_scoop_mm, 16.0, 44.0)) return "Finger scoop must be between 16 and 44 mm.";
    if (!(o.depth_mm == 0.0 || in(o.depth_mm, 1.0, 40.0))) return "Rim depth must be 0 (automatic) or between 1 and 40 mm.";
    return {};
}

struct CradleSettings {
    bool ok = false;
    std::string json;   // contents of settings.json
    std::string error;  // set when !ok
};
// Builds settings.json for the worker (BRIDGE.md protocol 1; rotation and grips_xy_mm are omitted).
// A wall left at the 1.55 mm default is replaced by the nozzle-derived value. full == false (plain "Create
// Cradle") writes only protocol and shell_mm, and shell_mm only when the nozzle changes it.
inline CradleSettings make_cradle_settings(const CradleOptions& options, double nozzle_diameter, bool full) {
    CradleSettings out;
    CradleOptions o = options;
    if (std::abs(o.shell_mm - cradle_default_shell_mm) < 1e-9) o.shell_mm = cradle_shell_for_nozzle(nozzle_diameter);
    out.error = validate_cradle_options(o);
    if (!out.error.empty()) return out;
    const auto num = [](double v) { char b[32]; std::snprintf(b, sizeof b, "%.10g", v); return std::string(b); };
    out.json = "{\n  \"protocol\": 1";
    // The worker treats every value present in the file as set by the user, and those win over the
    // style's own choices. So a value left at its default is left out and the style decides it.
    const auto differs = [](double v, double d) { return std::abs(v - d) > 1e-9; };
    if (full && differs(o.clearance_mm, cradle_default_clearance_mm))
        out.json += ",\n  \"clearance_mm\": " + num(o.clearance_mm);
    if (differs(o.shell_mm, cradle_default_shell_mm))
        out.json += ",\n  \"shell_mm\": " + num(o.shell_mm);
    if (full && differs(o.finger_scoop_mm, cradle_default_scoop_mm))
        out.json += ",\n  \"finger_scoop_mm\": " + num(o.finger_scoop_mm);
    if (full && differs(o.depth_mm, 0.0))
        out.json += ",\n  \"depth_mm\": " + num(o.depth_mm);
    if (full)
        out.json += ",\n  \"orientation\": \"" + o.orientation + "\",\n  \"style\": \"" + o.style + "\"";
    out.json += "\n}\n";
    out.ok = true;
    return out;
}

// Candidate cradle centres inside [lo, hi]: the bed centre first, then a coarse grid ordered
// nearest-to-centre first (ties keep grid order, so the result is deterministic).
inline std::vector<Vec2d> cradle_candidate_centers(const Vec2d& lo, const Vec2d& hi, const Vec2d& size) {
    std::vector<Vec2d> out;
    const Vec2d half = size / 2.;
    const Vec2d cmin = lo + half, cmax = hi - half, mid = (lo + hi) / 2.;
    if (!lo.allFinite() || !hi.allFinite() || !size.allFinite() || cmin.x() > cmax.x() + 1e-9 || cmin.y() > cmax.y() + 1e-9)
        return out;
    const double step = std::max(10.0, std::max(hi.x() - lo.x(), hi.y() - lo.y()) / 16.0);
    const auto axis = [step](double a, double b) {
        std::vector<double> values;
        const int n = std::max(1, int(std::ceil((b - a) / step)));
        for (int i = 0; i <= n; ++i) values.push_back(a + (b - a) * double(i) / double(n));
        return values;
    };
    std::vector<Vec2d> grid;
    for (double y : axis(cmin.y(), cmax.y()))
        for (double x : axis(cmin.x(), cmax.x())) {
            const Vec2d point(x, y);
            if ((point - mid).norm() > 1e-9) grid.push_back(point);
        }
    std::stable_sort(grid.begin(), grid.end(), [&mid](const Vec2d& a, const Vec2d& b) {
        return (a - mid).squaredNorm() < (b - mid).squaredNorm();
    });
    out.push_back(mid);
    out.insert(out.end(), grid.begin(), grid.end());
    return out;
}

// Returns the first candidate centre for which fits(centre) is true, or nothing.
template<class Fits>
std::optional<Vec2d> find_cradle_position(const Vec2d& lo, const Vec2d& hi, const Vec2d& size, Fits&& fits) {
    for (const Vec2d& center : cradle_candidate_centers(lo, hi, size))
        if (fits(center)) return center;
    return std::nullopt;
}

// Cradle errors come from validate_kit, whose wording is written for the Void Splitter kit.
inline std::string cradle_error_text(std::string text) {
    static const std::pair<const char*, const char*> replacements[] = {
        {"Void Splitter returned an invalid kit", "Void Care returned an invalid cradle"},
        {"Void Splitter requires", "Void Care requires"},
        {"A returned part", "The cradle"},
        {"The returned kit", "The cradle"},
        {"The reviewed kit", "The cradle"},
    };
    for (const auto& [from, to] : replacements) {
        const size_t at = text.find(from);
        if (at != std::string::npos) text.replace(at, std::char_traits<char>::length(from), to);
    }
    return text;
}

struct CareReport {
    bool ok = false;
    std::string message;                // success notification text, or the one-sentence failure reason
    std::vector<std::string> warnings;  // approximate-fit and note lines already contained in message
};
// Interprets the report written by VoidCare.exe. exit_code < 0 means "unknown".
// Never throws; malformed input produces ok == false and an actionable message.
CareReport parse_care_report(const std::string& text, bool report_present, int exit_code);
} } }
