#ifndef slic3r_GUI_ZipDrop_hpp_
#define slic3r_GUI_ZipDrop_hpp_

// Pure helpers for "Zip Drop": dropping a .zip unpacks every printable model in it without a dialog.
// Header-only and std-only so the rules can be unit tested without the GUI.

#include <algorithm>
#include <cctype>
#include <cstddef>
#include <set>
#include <string>
#include <vector>

namespace Slic3r { namespace GUI {

enum class ZipEntryKind { Model, Project, Skip };

namespace zip_drop_detail {
inline std::string lower(std::string s)
{
    for (char& c : s)
        c = char(std::tolower(static_cast<unsigned char>(c)));
    return s;
}
inline bool ends_with(const std::string& s, const std::string& suffix)
{
    return s.size() >= suffix.size() && s.compare(s.size() - suffix.size(), suffix.size(), suffix) == 0;
}
} // namespace zip_drop_detail

inline ZipEntryKind zip_drop_classify(std::string entry_name)
{
    std::replace(entry_name.begin(), entry_name.end(), '\\', '/');
    if (entry_name.empty() || entry_name.back() == '/')
        return ZipEntryKind::Skip;

    std::string file_name;
    size_t      pos = 0;
    while (pos <= entry_name.size()) {
        size_t end = entry_name.find('/', pos);
        if (end == std::string::npos)
            end = entry_name.size();
        const std::string part = entry_name.substr(pos, end - pos);
        if (part == "__MACOSX" || part == "..")
            return ZipEntryKind::Skip;
        file_name = part;
        pos       = end + 1;
    }
    if (file_name.empty() || file_name.front() == '.')
        return ZipEntryKind::Skip;

    const size_t dot = file_name.rfind('.');
    if (dot == std::string::npos)
        return ZipEntryKind::Skip;
    const std::string ext = zip_drop_detail::lower(file_name.substr(dot + 1));
    if (ext == "stl" || ext == "stp" || ext == "step" || ext == "obj" || ext == "oltp" || ext == "drc" || ext == "glb" || ext == "fbx")
        return ZipEntryKind::Model;
    if (ext == "amf")
        return zip_drop_detail::ends_with(zip_drop_detail::lower(file_name), ".zip.amf") ? ZipEntryKind::Skip : ZipEntryKind::Model;
    if (ext == "3mf")
        return ZipEntryKind::Project;
    return ZipEntryKind::Skip;
}

inline std::string zip_drop_unique_name(const std::string& file_name, std::set<std::string>& used_lowercase)
{
    std::string name = file_name;
    for (char& c : name) {
        const unsigned char u = static_cast<unsigned char>(c);
        if (u < 0x20 || u == 0x7f || c == '<' || c == '>' || c == ':' || c == '"' || c == '/' || c == '\\' || c == '|' || c == '?' || c == '*')
            c = '_';
    }
    if (name.empty())
        name = "model";

    std::string result = name;
    if (used_lowercase.count(zip_drop_detail::lower(result)) != 0) {
        const size_t dot  = name.rfind('.');
        // A leading dot is not an extension separator.
        const bool   has_ext = dot != std::string::npos && dot > 0;
        const std::string stem = has_ext ? name.substr(0, dot) : name;
        const std::string ext  = has_ext ? name.substr(dot) : std::string();
        for (size_t n = 2;; ++n) {
            result = stem + " (" + std::to_string(n) + ")" + ext;
            if (used_lowercase.count(zip_drop_detail::lower(result)) == 0)
                break;
        }
    }
    used_lowercase.insert(zip_drop_detail::lower(result));
    return result;
}

struct ZipDropEntry
{
    std::string        name;
    unsigned long long size = 0;
};

struct ZipDropPlan
{
    std::vector<size_t> models;
    std::vector<size_t> projects;
    size_t              skipped   = 0;
    size_t              too_large = 0;
};

constexpr unsigned long long zip_drop_max_file_bytes  = 1ull << 30;
constexpr unsigned long long zip_drop_max_total_bytes = 4ull << 30;
constexpr size_t             zip_drop_max_files       = 500;

inline ZipDropPlan zip_drop_plan(const std::vector<ZipDropEntry>& entries)
{
    ZipDropPlan        plan;
    unsigned long long total    = 0;
    size_t             accepted = 0;
    for (size_t i = 0; i < entries.size(); ++i) {
        const ZipEntryKind kind = zip_drop_classify(entries[i].name);
        if (kind == ZipEntryKind::Skip || entries[i].size == 0) {
            ++plan.skipped;
            continue;
        }
        if (entries[i].size > zip_drop_max_file_bytes || total + entries[i].size > zip_drop_max_total_bytes ||
            accepted >= zip_drop_max_files) {
            ++plan.too_large;
            continue;
        }
        total += entries[i].size;
        ++accepted;
        (kind == ZipEntryKind::Model ? plan.models : plan.projects).push_back(i);
    }
    return plan;
}

inline bool zip_drop_is_single_project(const ZipDropPlan& p) { return p.models.empty() && p.projects.size() == 1; }

}} // namespace Slic3r::GUI

#endif
