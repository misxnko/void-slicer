#pragma once
// PlateCycler job history: pure parsing/formatting/decision logic (no wx, no file access) so it
// can be unit-tested. The file is one JSON object per line; only the fields below are ever
// written (never printer serial numbers, access codes or addresses).
#include <nlohmann/json.hpp>
#include <cstddef>
#include <ctime>
#include <optional>
#include <string>
#include <vector>

namespace Slic3r { namespace GUI {

constexpr std::size_t platecycler_history_limit = 200;

struct PlateCyclerHistoryEntry {
    std::string time;           // local ISO 8601, e.g. 2026-12-10T09:01:05
    std::string action;         // "saved" | "sent"
    std::string project;        // project file name without folder, or "Untitled"
    int  plates_total{0};
    int  first_plate{0};
    int  last_plate{0};
    int  loops{1};
    int  cooldown_min{0};
    bool final_eject{true};
    std::string file;           // saved only: file name, no folder
    std::string printer;        // sent only: printer display name (optional)
};

inline std::string platecycler_history_line(const PlateCyclerHistoryEntry& e)
{
    nlohmann::json j = {{"time", e.time}, {"action", e.action}, {"project", e.project},
        {"plates_total", e.plates_total}, {"first_plate", e.first_plate}, {"last_plate", e.last_plate},
        {"loops", e.loops}, {"cooldown_min", e.cooldown_min}, {"final_eject", e.final_eject}};
    if (e.action == "saved" && !e.file.empty()) j["file"] = e.file;
    if (e.action == "sent" && !e.printer.empty()) j["printer"] = e.printer;
    // ensure_ascii keeps the line single-line and encoding-proof; invalid UTF-8 is replaced, never thrown.
    return j.dump(-1, ' ', true, nlohmann::json::error_handler_t::replace);
}

// A line that is not a complete, plausible entry yields nullopt (it is skipped, never fatal).
inline std::optional<PlateCyclerHistoryEntry> platecycler_history_parse(const std::string& line)
{
    try {
        const nlohmann::json j = nlohmann::json::parse(line);
        if (!j.is_object()) return std::nullopt;
        PlateCyclerHistoryEntry e;
        e.time    = j.at("time").get<std::string>();
        e.action  = j.at("action").get<std::string>();
        e.project = j.at("project").get<std::string>();
        if (e.action != "saved" && e.action != "sent") return std::nullopt;
        if (e.time.empty()) return std::nullopt;
        e.plates_total = j.at("plates_total").get<int>();
        e.first_plate  = j.at("first_plate").get<int>();
        e.last_plate   = j.at("last_plate").get<int>();
        e.loops        = j.at("loops").get<int>();
        e.cooldown_min = j.at("cooldown_min").get<int>();
        e.final_eject  = j.at("final_eject").get<bool>();
        if (j.contains("file") && j["file"].is_string()) e.file = j["file"].get<std::string>();
        if (j.contains("printer") && j["printer"].is_string()) e.printer = j["printer"].get<std::string>();
        if (e.first_plate < 1 || e.first_plate > e.last_plate || e.last_plate > e.plates_total) return std::nullopt;
        return e;
    } catch (...) {
        return std::nullopt;
    }
}

// All readable entries of a history file's text, oldest first (file order). Corrupt lines are skipped.
inline std::vector<PlateCyclerHistoryEntry> platecycler_history_read(const std::string& text)
{
    std::vector<PlateCyclerHistoryEntry> out;
    std::size_t start = 0;
    while (start <= text.size()) {
        std::size_t end = text.find('\n', start);
        if (end == std::string::npos) end = text.size();
        std::string line = text.substr(start, end - start);
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (!line.empty())
            if (auto entry = platecycler_history_parse(line)) out.push_back(std::move(*entry));
        start = end + 1;
    }
    return out;
}

// File text after appending `line`, keeping only the newest `limit` readable lines.
inline std::string platecycler_history_append_trimmed(const std::string& existing, const std::string& line,
                                                      std::size_t limit = platecycler_history_limit)
{
    std::vector<std::string> lines;
    std::size_t start = 0;
    while (start <= existing.size()) {
        std::size_t end = existing.find('\n', start);
        if (end == std::string::npos) end = existing.size();
        std::string one = existing.substr(start, end - start);
        if (!one.empty() && one.back() == '\r') one.pop_back();
        if (platecycler_history_parse(one)) lines.push_back(std::move(one));
        start = end + 1;
    }
    lines.push_back(line);
    const std::size_t keep_from = lines.size() > limit ? lines.size() - limit : 0;
    std::string out;
    for (std::size_t i = keep_from; i < lines.size(); ++i) out += lines[i] + "\n";
    return out;
}

inline std::vector<PlateCyclerHistoryEntry> platecycler_history_newest_first(std::vector<PlateCyclerHistoryEntry> entries)
{
    return {entries.rbegin(), entries.rend()};
}

// "plates 2-5 of 8" (en dash); a single plate reads "plate 3 of 8".
inline std::string platecycler_history_range_text(int first, int last, int total)
{
    if (first == last) return "plate " + std::to_string(first) + " of " + std::to_string(total);
    return "plates " + std::to_string(first) + "\xE2\x80\x93" + std::to_string(last) + " of " + std::to_string(total);
}

// "2026-12-10T09:01:05" -> "10 Dec 09:01" (unparsable text is returned unchanged).
inline std::string platecycler_history_time_text(const std::string& iso)
{
    static const char* const months[] = {"Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"};
    if (iso.size() < 16 || iso[4] != '-' || iso[7] != '-' || iso[13] != ':') return iso;
    try {
        const int month = std::stoi(iso.substr(5, 2));
        const int day   = std::stoi(iso.substr(8, 2));
        if (month < 1 || month > 12) return iso;
        return std::to_string(day) + " " + months[month - 1] + " " + iso.substr(11, 5);
    } catch (...) {
        return iso;
    }
}

inline std::string platecycler_history_local_iso(std::time_t when)
{
    std::tm local{};
#ifdef _WIN32
    if (localtime_s(&local, &when) != 0) return {};
#else
    if (!localtime_r(&when, &local)) return {};
#endif
    char buffer[32];
    if (std::strftime(buffer, sizeof buffer, "%Y-%m-%dT%H:%M:%S", &local) == 0) return {};
    return buffer;
}

struct PlateCyclerContinueOffer {
    int  from_plate{0};   // first plate of the follow-up batch
    int  to_plate{0};     // last plate of the follow-up batch (= plate count)
    PlateCyclerHistoryEntry previous;
};

// Offer to continue when the newest entry for this project stopped before its last plate and the
// project still has that many plates. `entries` are oldest first. "Untitled" projects are never
// matched (unrelated untitled projects share the name).
inline std::optional<PlateCyclerContinueOffer> platecycler_continue_offer(
    const std::vector<PlateCyclerHistoryEntry>& entries, const std::string& project, int plate_count, bool current_plate_only)
{
    if (current_plate_only || project.empty() || project == "Untitled") return std::nullopt;
    for (auto it = entries.rbegin(); it != entries.rend(); ++it) {
        if (it->project != project) continue;
        if (it->last_plate >= it->plates_total || it->plates_total != plate_count) return std::nullopt;
        return PlateCyclerContinueOffer{it->last_plate + 1, it->plates_total, *it};
    }
    return std::nullopt;
}

} }
