#ifndef slic3r_SnapmakerU1_hpp_
#define slic3r_SnapmakerU1_hpp_

// Snapmaker U1 pre-print support: reading what is loaded on the four toolheads, choosing which toolhead
// prints which slicer filament, and starting the uploaded job with that choice.
//
// The U1 firmware (Snapmaker's u1-moonraker / u1-klipper) starts a local file with the JSON-RPC method
// "server.files.start_local_print", which is only registered for the WebSocket transport. Its "options"
// (MAP_TABLE, BED_LEVEL, FLOW_CALIBRATE, TIME_LAPSE_CAMERA) become parameters of
// SDCARD_PRINT_FILE_WITH_PARAMETERS. The pure helpers at the top of this header use the standard library
// only, so they can be tested without wxWidgets.

#include <algorithm>
#include <cctype>
#include <cstddef>
#include <cstdlib>
#include <limits>
#include <string>
#include <utility>
#include <vector>

namespace Slic3r {

class DynamicPrintConfig;
struct PrintHostUpload;

namespace SnapmakerU1 {

constexpr int kToolheadCount = 4;

// What one physical toolhead currently holds, as reported by the printer.
struct Toolhead
{
    int         index{0};   // 0..3
    bool        loaded{false};
    std::string type;       // "PLA", "PETG", ...
    std::string sub_type;   // "Silk", "CF", "Basic", ...
    std::string color;      // "RRGGBB" (alpha dropped), empty when unknown
    std::string vendor;
};

// The print options the printer currently has switched on (valid only when has_values).
struct Prefs
{
    bool has_values{false};
    bool bed_level{true};
    bool flow_calibrate{false};
    bool time_lapse{false};
    bool shaper_calibrate{false};
};

// One slicer filament that the plate actually uses.
struct FilamentUse
{
    int         index{0};   // 0-based slicer filament (extruder) index
    std::string type;       // "PLA", "PETG", "PLA-CF", ...
    std::string color;      // "#RRGGBB"
};

// Everything start_print needs besides the stored file name.
struct StartOptions
{
    std::string map_table;          // "[[0, 2], [1, 0]]"
    bool        bed_level{true};
    bool        flow_calibrate{false};
    bool        time_lapse{false};
    int         print_plate{1};     // 1-based plate inside a .gcode.3mf; ignored by the firmware for a plain .gcode
};

// Where the printer is. The same three values the OctoPrint and Moonraker host classes hold.
struct Connection
{
    std::string host;           // as typed: "192.168.1.50", "http://u1.local:7125", "https://..."
    std::string api_key;
    std::string cafile;
    bool        ssl_revoke_best_effort{false};
};

// ---------------------------------------------------------------------------------------------------------
// Pure helpers (header only)
// ---------------------------------------------------------------------------------------------------------

inline std::string to_upper_ascii(std::string s)
{
    for (char& c : s)
        c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
    return s;
}

// Upper case, letters and digits only: "PLA Silk" -> "PLASILK", "PLA-CF" -> "PLACF", "pla+" -> "PLA".
// A trailing "+" is dropped on purpose, so "PLA+" and "PLA" are the same material.
inline std::string normalize_material(const std::string& material)
{
    std::string out;
    for (char ch : material) {
        const unsigned char c = static_cast<unsigned char>(ch);
        if (std::isalnum(c))
            out.push_back(static_cast<char>(std::toupper(c)));
    }
    return out;
}

// The family a material is compared by. Silk, matte, "+" and similar finishes stay in the base family;
// fibre filled variants are their own family because they need a hardened nozzle.
inline std::string material_family(const std::string& material)
{
    const std::string n = normalize_material(material);
    if (n.empty())
        return {};
    auto has = [&](const char* s) { return n.find(s) != std::string::npos; };
    const bool filled = has("CF") || has("GF");

    if (has("TPU") || has("TPE") || has("FLEX"))
        return "TPU";
    if (has("PETG"))
        return filled ? "PETGCF" : "PETG";
    if (has("PLA"))
        return filled ? "PLACF" : "PLA";
    if (has("ABS") || has("ASA"))
        return "ABS";
    if (n.compare(0, 2, "PA") == 0 || has("NYLON"))
        return filled ? "PACF" : "PA";
    if (n.compare(0, 2, "PC") == 0)
        return "PC";
    if (has("PVA"))
        return "PVA";
    if (has("HIPS"))
        return "HIPS";
    if (has("PET") )
        return "PET";
    if (has("SILK"))
        return "PLA";
    return n;
}

// The surface finish a material name carries ("SILK", "MATTE", ...); empty for a plain material. Only used to
// prefer a spool with the same finish when several spools of the right family are loaded.
inline std::string material_finish(const std::string& material)
{
    const std::string n = normalize_material(material);
    std::string       out;
    for (const char* tag : {"SILK", "MATTE", "MARBLE", "WOOD", "GLITTER", "SNAPSPEED", "HIGHSPEED"})
        if (n.find(tag) != std::string::npos)
            out += tag;
    return out;
}

inline bool materials_match(const std::string& a, const std::string& b)
{
    const std::string fa = material_family(a);
    return !fa.empty() && fa == material_family(b);
}

// Accepts "#RRGGBB", "RRGGBB", "0xRRGGBB" and the same with a trailing alpha byte.
inline bool parse_rgb(const std::string& text, int& r, int& g, int& b)
{
    std::string s;
    for (char c : text)
        if (!std::isspace(static_cast<unsigned char>(c)))
            s.push_back(c);
    if (s.size() > 2 && s[0] == '0' && (s[1] == 'x' || s[1] == 'X'))
        s.erase(0, 2);
    if (!s.empty() && s[0] == '#')
        s.erase(0, 1);
    if (s.size() != 6 && s.size() != 8)
        return false;
    int v[3];
    for (int i = 0; i < 3; ++i) {
        auto hex = [](char c) -> int {
            if (c >= '0' && c <= '9') return c - '0';
            if (c >= 'a' && c <= 'f') return c - 'a' + 10;
            if (c >= 'A' && c <= 'F') return c - 'A' + 10;
            return -1;
        };
        const int hi = hex(s[i * 2]);
        const int lo = hex(s[i * 2 + 1]);
        if (hi < 0 || lo < 0)
            return false;
        v[i] = hi * 16 + lo;
    }
    r = v[0];
    g = v[1];
    b = v[2];
    return true;
}

// Squared RGB distance; a colour that cannot be read counts as very far away.
inline long long color_distance_sq(const std::string& a, const std::string& b)
{
    int ar, ag, ab, br, bg, bb;
    if (!parse_rgb(a, ar, ag, ab) || !parse_rgb(b, br, bg, bb))
        return 3LL * 255 * 255;
    const long long dr = ar - br, dg = ag - bg, db = ab - bb;
    return dr * dr + dg * dg + db * db;
}

inline int clamp_toolhead(int index)
{
    return std::max(0, std::min(index, kToolheadCount - 1));
}

// "[[0, 2], [1, 0]]" -- the Python literal the firmware parses with ast.literal_eval. Pairs are
// [slicer filament index, physical toolhead index]; entries outside 0..31 / 0..3 are left out, and the
// result is ordered by filament index.
inline std::string build_map_table(const std::vector<std::pair<int, int>>& pairs)
{
    std::vector<std::pair<int, int>> sorted;
    for (const auto& p : pairs)
        if (p.first >= 0 && p.first < 32 && p.second >= 0 && p.second < kToolheadCount)
            sorted.push_back(p);
    std::stable_sort(sorted.begin(), sorted.end(), [](const auto& a, const auto& b) { return a.first < b.first; });
    std::string out = "[";
    for (size_t i = 0; i < sorted.size(); ++i) {
        if (i > 0)
            out += ", ";
        out += "[" + std::to_string(sorted[i].first) + ", " + std::to_string(sorted[i].second) + "]";
    }
    out += "]";
    return out;
}

// Chooses a toolhead for every used filament. Result: one {filament index, toolhead} per input filament, in
// input order. Rules:
//   - printer unreadable (no toolheads given): filament i -> toolhead i, clamped to 0..3;
//   - otherwise a loaded toolhead of the same material family, preferring ones nobody took yet, then the
//     closest colour; a tie goes to the toolhead with the filament's own number; a finish that differs
//     (PLA on a silk spool) costs a small colour penalty;
//   - nothing of that material is loaded: the filament's own toolhead.
inline std::vector<std::pair<int, int>> auto_assign(const std::vector<FilamentUse>& filaments, const std::vector<Toolhead>& toolheads)
{
    std::vector<std::pair<int, int>> result;
    result.reserve(filaments.size());

    bool taken[kToolheadCount] = {false, false, false, false};
    constexpr long long kVariantPenalty = 30LL * 30LL;

    for (const FilamentUse& f : filaments) {
        const int own = clamp_toolhead(f.index);
        int       best = -1;

        if (!toolheads.empty()) {
            bool       best_free = false;
            long long  best_dist = std::numeric_limits<long long>::max();
            for (const Toolhead& t : toolheads) {
                if (t.index < 0 || t.index >= kToolheadCount || !t.loaded)
                    continue;
                if (!materials_match(f.type, t.type.empty() ? t.sub_type : t.type + " " + t.sub_type))
                    continue;
                const bool is_free = !taken[t.index];
                long long  dist    = color_distance_sq(f.color, t.color);
                if (material_finish(f.type) != material_finish(t.type + " " + t.sub_type))
                    dist += kVariantPenalty;

                bool better = false;
                if (best < 0)
                    better = true;
                else if (is_free != best_free)
                    better = is_free;
                else if (dist != best_dist)
                    better = dist < best_dist;
                else if ((t.index == own) != (best == own))
                    better = t.index == own;
                if (better) {
                    best      = t.index;
                    best_free = is_free;
                    best_dist = dist;
                }
            }
        }

        const int chosen = best >= 0 ? best : own;
        taken[chosen]    = true;
        result.emplace_back(f.index, chosen);
    }
    return result;
}

// ---------------------------------------------------------------------------------------------------------
// Printer access (SnapmakerU1.cpp)
// ---------------------------------------------------------------------------------------------------------

// True when this printer configuration describes a Snapmaker U1 that is reached through an OctoPrint or
// Moonraker host entry: printer_agent "snapmaker" or a printer_model containing "Snapmaker U1", host type
// OctoPrint or Moonraker, and a non-empty print_host.
bool is_snapmaker_u1_host(const DynamicPrintConfig& config);

Connection connection_from_config(const DynamicPrintConfig& config);

// "http://host/path" the way OctoPrint::make_url and Moonraker::make_url build it.
std::string make_url(const Connection& connection, const std::string& path);

// Parses the reply of GET /printer/objects/query?print_task_config&filament_detect. Always yields four
// toolheads when it succeeds.
bool parse_toolheads(const std::string& body, std::vector<Toolhead>& toolheads, Prefs& prefs, std::string& error);

// Reads what the printer has loaded. Short timeouts (4 s connect, 8 s total); never throws.
bool fetch_toolheads(const Connection& connection, std::vector<Toolhead>& toolheads, Prefs& prefs, std::string& error);
bool fetch_toolheads(const DynamicPrintConfig& config, std::vector<Toolhead>& toolheads, Prefs& prefs, std::string& error);

// The JSON-RPC request text for server.files.start_local_print.
std::string build_start_request(int id, const std::string& stored_path, const StartOptions& options);

enum class ReplyKind { NotOurs, Success, Failure };
// Classifies one WebSocket text message against the request id. Failure fills `message` with what the
// printer said; a JSON-RPC "Method not found" is turned into a readable sentence.
ReplyKind parse_start_reply(const std::string& text, int id, std::string& message);

// Storage-relative path of an uploaded file from a Moonraker upload reply (item.path), or empty.
std::string stored_path_from_upload_reply(const std::string& body);

// Starts an already uploaded file over WebSocket JSON-RPC and waits (up to ~60 s) for the answer.
bool start_print(const Connection& connection, const std::string& stored_path, const StartOptions& options, std::string& error);

// ---- glue used by the OctoPrint and Moonraker upload code ----

// True when the dialog asked for a started print with a toolhead mapping.
bool wants_mapped_start(const PrintHostUpload& upload);

StartOptions start_options_from_upload(const PrintHostUpload& upload);

// Runs start_print for an upload that finished. `stored_path` is what the server answered (may be empty,
// then the typed upload path is used). On failure `error` says that the file is on the printer but the
// print was not started.
bool start_after_upload(const Connection& connection, const PrintHostUpload& upload, const std::string& stored_path, std::string& error);

} // namespace SnapmakerU1
} // namespace Slic3r

#endif
