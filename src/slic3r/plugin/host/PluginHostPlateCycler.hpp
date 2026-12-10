#pragma once

#include <nlohmann/json_fwd.hpp>
#include <memory>
#include <string>

namespace Slic3r {
namespace GUI { class Plater; }
namespace platecycler {
void begin(const std::string& owner, const std::string& root, const std::string& print_action, const std::string& build_action, bool current_plate_only = false);
void show_print(const std::string& owner);
bool can_save(const std::string& owner);
void show_save(const std::string& owner);
// Opens the job history (batches saved or sent) in a themed dialog.
void show_history();
nlohmann::json request(const std::string& owner);
void publish(const std::string& owner, const std::string& path);
nlohmann::json status(const std::string& owner);
void export_batch(const std::string& owner, int loops, int cooldown, bool final_eject, int first_plate = 1, int last_plate = 0);
void close(const std::string& owner);
// Stops every session's timer and forgets the sessions. Call before the Plater is destroyed
// (MainFrame::shutdown); sessions read the Plater from their timer.
void close_all();
} // namespace platecycler
} // namespace Slic3r
