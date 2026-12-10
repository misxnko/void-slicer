#pragma once
#include <algorithm>
#include <optional>
#include <stdexcept>
#include <utility>

namespace Slic3r { namespace GUI {
inline std::optional<std::pair<int, int>> next_platecycler_batch(
    int first, int last, int total, bool continue_batches, bool send_accepted)
{
    if (first < 1 || first > last || last > total)
        throw std::runtime_error("Invalid PlateCycler plate range");
    if (!send_accepted || !continue_batches || last == total) return std::nullopt;
    const int width = last - first + 1;
    return std::make_pair(last + 1, std::min(total, last + width));
}
} }
