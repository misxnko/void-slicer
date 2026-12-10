#include "PluginHostPlateCycler.hpp"
#include "slic3r/plugin/PluginManager.hpp"
#include "slic3r/plugin/PythonPluginInterface.hpp"
#include "slic3r/GUI/ActionRegistry.hpp"
#include "slic3r/GUI/GUI_App.hpp"
#include "slic3r/GUI/GUI.hpp"
#include "slic3r/GUI/GUI_Utils.hpp"
#include "slic3r/GUI/MainFrame.hpp"
#include "slic3r/GUI/PartPlate.hpp"
#include "slic3r/GUI/Plater.hpp"
#include "slic3r/GUI/SelectMachine.hpp"
#include "slic3r/GUI/PlateCyclerBatch.hpp"
#include "slic3r/GUI/PlateCyclerHistory.hpp"
#include "slic3r/GUI/MsgDialog.hpp"
#include "slic3r/GUI/Widgets/DialogButtons.hpp"
#include "slic3r/GUI/Widgets/Label.hpp"
#include "slic3r/GUI/I18N.hpp"
#include "libslic3r/PresetBundle.hpp"
#include "libslic3r/Model.hpp"
#include "libslic3r/Utils.hpp"
#include <wx/filedlg.h>
#include <wx/msgdlg.h>
#include <wx/spinctrl.h>
#include <wx/checkbox.h>
#include <wx/listctrl.h>
#include <wx/stattext.h>
#include <wx/button.h>
#include <wx/sizer.h>
#include "libslic3r/Format/bbs_3mf.hpp"
#include <boost/filesystem.hpp>
#include <boost/uuid/random_generator.hpp>
#include <boost/uuid/uuid_io.hpp>
#include <nlohmann/json.hpp>
#include <boost/filesystem/fstream.hpp>
#include <boost/log/trivial.hpp>
#include <wx/timer.h>
#include <wx/event.h>
#include <wx/utils.h>
#include <map>
#include <cstddef>
#include <algorithm>
#include <ctime>
#include <iterator>
#include <vector>
#include <stdexcept>
#include <memory>
#include <string>
#include <utility>

namespace Slic3r { namespace platecycler {
namespace fs = boost::filesystem;
using json = nlohmann::json;
using namespace GUI;
namespace {

// These assets can outlive the Python plugin: PrintJob keeps its own reference
// until the native upload/start operation has finished. Never recursively erase
// a plugin-selected path; only the fixed, internally generated files are removed.
struct Assets {
    fs::path root;
    explicit Assets(fs::path path) : root(std::move(path)) {}
    ~Assets() {
        boost::system::error_code ec;
        for (const auto* name : {"sliced.3mf", "combined.gcode", "combined.partial", "prepared.gcode.3mf", "recovery-request.json"})
            fs::remove(root / name, ec);
        fs::remove(root, ec);
        fs::remove(root.parent_path(), ec);
    }
};

fs::path history_path() { return fs::path(data_dir()) / "platecycler_history.jsonl"; }

std::string history_read_text()
{
    boost::system::error_code ec;
    if (!fs::is_regular_file(history_path(), ec)) return {};
    boost::filesystem::ifstream in(history_path(), std::ios::binary);
    return std::string(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
}

// Never throws: a history problem must not get in the way of saving or sending.
void history_append(const PlateCyclerHistoryEntry& entry)
{
    try {
        const std::string text = platecycler_history_append_trimmed(history_read_text(), platecycler_history_line(entry));
        if (const auto result = write_file_atomically(into_u8(from_path(history_path())), text, true))
            BOOST_LOG_TRIVIAL(warning) << "PlateCycler history was not written: " << result.message();
    } catch (const std::exception& exception) {
        BOOST_LOG_TRIVIAL(warning) << "PlateCycler history was not written: " << exception.what();
    } catch (...) {
        BOOST_LOG_TRIVIAL(warning) << "PlateCycler history was not written";
    }
}

std::string history_project_name()
{
    try {
        auto* plater = wxGetApp().plater();
        std::string name = plater ? into_u8(plater->get_project_name()) : std::string();
        if (name.size() > 4 && name.compare(name.size() - 4, 4, ".3mf") == 0) name.resize(name.size() - 4);
        return name.empty() ? "Untitled" : name;
    } catch (...) {
        return "Untitled";
    }
}

struct Session : wxEvtHandler, std::enable_shared_from_this<Session> {
    std::string owner;
    std::string print_action;
    std::string build_action;
    std::string model;
    std::shared_ptr<Assets> assets;
    wxTimer timer{this};
    SelectMachineDialog* dialog{nullptr};
    json build_request;
    std::string published;
    fs::path save_to;
    std::string error;
    bool ready{false};
    bool building{false};
    bool active{true};
    bool sent{false};
    int idle_ticks{0};
    int first_plate{1};
    int last_plate{0};
    bool continue_batches{false};
    bool pending_queue{false};
    bool current_plate_only{false};
    bool queue_changed{false};
    std::vector<std::size_t> queue_project_ids;
    int loops{1};
    int cooldown{10};
    bool final_eject{true};

    Session() { Bind(wxEVT_TIMER, [this](wxTimerEvent&) { poll(); }); }
    ~Session() override { timer.Stop(); }
    void toolbar(bool enabled) {
        if (wxGetApp().mainframe)
            wxGetApp().mainframe->set_plugin_print_action(owner,
                AppAction::compose_id("plugin_script_action", print_action, owner), enabled);
    }
    bool slices_valid() const {
        auto* plater = wxGetApp().plater();
        if (!plater) return false;
        auto& plates = plater->get_partplate_list();
        if (current_plate_only) {
            if (first_plate < 1 || first_plate > plates.get_plate_count()) return false;
            auto* plate = plates.get_plate(first_plate - 1);
            return plate && plate->is_slice_result_ready_for_export();
        }
        return plates.get_plate_count() > 0 && plates.is_all_slice_results_ready_for_print();
    }
    std::vector<std::size_t> current_project_ids() const {
        auto* plater = wxGetApp().plater();
        if (!plater) return {};
        std::vector<std::size_t> ids{std::size_t(plater->get_partplate_list().get_plate_count())};
        for (const auto* object : plater->model().objects) {
            ids.push_back(object->id().id);
            for (const auto* instance : object->instances) ids.push_back(instance->id().id);
        }
        return ids;
    }
    void poll() {
        // The Plater is torn down after set_closing(true); never touch it from here afterwards.
        if (!active || wxGetApp().is_closing() || !PluginManager::instance().is_plugin_loaded(owner)) {
            timer.Stop();
            return;
        }
        auto* plater = wxGetApp().plater();
        const bool valid = slices_valid();
        if ((pending_queue || current_plate_only) && current_project_ids() != queue_project_ids) queue_changed = true;
        if (pending_queue && !valid) queue_changed = true;
        if (queue_changed) {
            ready = false;
            error = "The project changed. Choose Slice for PlateCycler again and select the plates to print.";
            toolbar(false);
            return;
        }
        if (valid && !ready) { ready = true; error.clear(); toolbar(!building && !sent); }
        else if (!valid && ready) { ready = false; toolbar(false); }
        if (!valid && !plater->is_background_process_slicing()) {
            // The native slicer owns its error/cancel presentation. Do not open a
            // second plugin settings dialog when its slice operation did not finish.
            if (++idle_ticks > 8) error = "Slicing did not finish. Resolve the slicer's error or cancellation and slice again.";
        } else idle_ticks = 0;
    }
    void export_slices() {
        if (!active || !slices_valid())
            throw std::runtime_error(current_plate_only ? "Slice the selected plate before printing with PlateCycler" : "Slice every plate before printing with PlateCycler");
        const std::string current_model = wxGetApp().preset_bundle->full_config().opt_string("printer_model");
        if (current_model != model)
            throw std::runtime_error("The printer profile changed. Slice for PlateCycler again");
        const fs::path source = assets->root / "sliced.3mf";
        if (wxGetApp().plater()->export_3mf(source,
                SaveStrategy::Silence | SaveStrategy::SkipModel | SaveStrategy::WithGcode | SaveStrategy::SkipAuxiliary,
                PLATE_ALL_IDX) != 0)
            throw std::runtime_error("Could not prepare the sliced PlateCycler queue");
    }
    void record_history(const char* action, const std::string& file, const std::string& printer) const {
        try {
            PlateCyclerHistoryEntry entry;
            entry.time = platecycler_history_local_iso(std::time(nullptr));
            entry.action = action;
            entry.project = history_project_name();
            entry.plates_total = wxGetApp().plater()->get_partplate_list().get_plate_count();
            entry.first_plate = first_plate;
            entry.last_plate = last_plate;
            entry.loops = loops;
            entry.cooldown_min = cooldown;
            entry.final_eject = final_eject;
            entry.file = file;
            entry.printer = printer;
            history_append(entry);
        } catch (...) {
            BOOST_LOG_TRIVIAL(warning) << "PlateCycler history was not recorded";
        }
    }
    void finish_save() {
        const auto destination = std::exchange(save_to, fs::path{});
        auto* parent = wxGetApp().mainframe;
        if (!error.empty()) {
            show_error(parent, error);
            return;
        }
        const auto temporary = destination.parent_path() /
            (".platecycler-" + boost::uuids::to_string(boost::uuids::random_generator()()) + ".partial");
        try {
            fs::copy_file(assets->root / "prepared.gcode.3mf", temporary);
            if (const auto result = rename_file(into_u8(from_path(temporary)), into_u8(from_path(destination))))
                throw std::runtime_error(result.message());
        } catch (const std::exception& exception) {
            boost::system::error_code ignored;
            fs::remove(temporary, ignored);
            error = exception.what();
            show_error(parent, _L("Could not save the PlateCycler file.") + "\n" + from_u8(error));
            return;
        }
        // The file is at its destination: this is the only point where a save counts.
        record_history("saved", into_u8(from_path(destination.filename())), {});
        show_info(parent, _L("PlateCycler file saved.") + "\n" + from_path(destination), _L("PlateCycler"));
    }
    void build(int loops, int cooldown, bool final_eject, int first = 1, int last = 0, bool keep_queue = false) {
        const int total = wxGetApp().plater()->get_partplate_list().get_plate_count();
        if (current_plate_only) {
            if (last == 0) { first = first_plate; last = first_plate; }
            if (first != first_plate || last != first_plate || keep_queue)
                throw std::runtime_error("Only the sliced current plate can be printed in this session");
        }
        if (last == 0) last = total;
        if (first < 1 || first > last || last > total)
            throw std::runtime_error("Choose a valid first and last plate");
        if (building || sent || !active)
            throw std::runtime_error("This PlateCycler batch is already being prepared or sent");
        if (loops < 1 || loops > 99 || cooldown < 0 || cooldown > 60)
            throw std::runtime_error("Invalid PlateCycler batch settings");
        if (!slices_valid())
            throw std::runtime_error("The project changed. Slice for PlateCycler again");
        // Every check has passed; only now may a call change the session, so a rejected
        // call cannot corrupt the next-batch computation.
        first_plate = first;
        last_plate = last;
        continue_batches = keep_queue;
        this->loops = loops;
        this->cooldown = cooldown;
        this->final_eject = final_eject;
        building = true;
        published.clear();
        boost::system::error_code remove_error;
        for (const auto* name : {"combined.gcode", "combined.partial", "prepared.gcode.3mf", "recovery-request.json"})
            fs::remove(assets->root / name, remove_error);
        toolbar(false);
        build_request = {{"source", into_u8(from_path(assets->root / "sliced.3mf"))},
            {"destination", into_u8(from_path(assets->root / "prepared.gcode.3mf"))},
            {"combined", into_u8(from_path(assets->root / "combined.gcode"))},
            {"printer_model", model}, {"loops", loops}, {"cooldown", cooldown}, {"final_eject", final_eject},
            {"first_plate", first_plate}, {"last_plate", last_plate}};
        const std::weak_ptr<Session> weak = shared_from_this();
        const auto keeper = shared_from_this();
        auto launch = PluginManager::instance().launch_script_capability(owner, build_action,
            [weak, keeper](const ScriptCompletion& completion) {
                const bool ok = !completion.cancelled && completion.error.empty() &&
                    completion.result.status == PluginResult::Success;
                const std::string message = completion.cancelled ? "Batch preparation cancelled" :
                    (!completion.error.empty() ? completion.error : completion.result.message);
                wxGetApp().CallAfter([weak, keeper, ok, message] {
                    auto session = weak.lock();
                    if (!session || !session->active) return;
                    session->building = false;
                    session->error = ok && !session->published.empty() ? "" :
                        (message.empty() ? "PlateCycler batch preparation failed" : message);
                    if (session->dialog)
                        session->dialog->complete_platecycler(session->error.empty() ? session->published : "",
                            session->assets, session->error);
                    else {
                        session->toolbar(session->ready && !session->sent);
                        if (!session->save_to.empty())
                            session->finish_save();
                    }
                });
            });
        if (!launch.launched_async) {
            building = false;
            throw std::runtime_error("Could not start PlateCycler batch preparation");
        }
    }
};

std::map<std::string, std::shared_ptr<Session>> sessions;
std::shared_ptr<Session> get(const std::string& owner) {
    if (owner.empty()) throw std::runtime_error("A plugin callback context is required");
    const auto found = sessions.find(owner);
    if (found == sessions.end() || !found->second->active)
        throw std::runtime_error("Slice for PlateCycler first");
    return found->second;
}
} // namespace

void begin(const std::string& owner, const std::string& root, const std::string& print_action, const std::string& build_action, bool current_plate_only)
{
    if (owner.empty()) throw std::runtime_error("A plugin callback context is required");
    auto* plater = wxGetApp().plater();
    if (!plater || !wxGetApp().preset_bundle) throw std::runtime_error("The project is not ready");
    auto existing = sessions.find(owner);
    if (existing != sessions.end() && (existing->second->building || existing->second->dialog))
        throw std::runtime_error("Close the current print dialog before slicing another batch");
    const fs::path storage = fs::canonical(PluginManager::instance().get_storage_dir(owner));
    const fs::path requested = fs::canonical(into_path(from_u8(root)));
    const fs::path relative = fs::relative(requested, storage);
    std::vector<std::string> parts;
    for (const auto& part : relative) parts.push_back(part.string());
    if (parts.size() != 3 || parts[0] != "sessions" || parts[2] != "job" || !fs::is_directory(requested))
        throw std::runtime_error("PlateCycler job storage must belong to the calling plugin");
    const std::string model = wxGetApp().preset_bundle->full_config().opt_string("printer_model");
    if (model != "Bambu Lab A1" && model != "Bambu Lab A1 mini")
        throw std::runtime_error("PlateCycler requires an A1 or A1 mini profile");
    auto session = std::make_shared<Session>();
    session->owner = owner;
    session->print_action = print_action;
    session->build_action = build_action;
    session->model = model;
    session->current_plate_only = current_plate_only;
    if (current_plate_only) {
        auto* plate = plater->get_partplate_list().get_curr_plate();
        if (!plate || !plate->has_printable_instances())
            throw std::runtime_error("Add a printable object to the current plate first");
        session->first_plate = plater->get_partplate_list().get_curr_plate_index() + 1;
        session->last_plate = session->first_plate;
        session->queue_project_ids = session->current_project_ids();
    }
    session->assets = std::make_shared<Assets>(requested);
    session->toolbar(false);
    sessions[owner] = session;
    plater->exit_gizmo();
    plater->update(true, true);
    if (!session->slices_valid())
        wxPostEvent(plater, SimpleEvent(current_plate_only ? EVT_GLTOOLBAR_SLICE_PLATE : EVT_GLTOOLBAR_SLICE_ALL));
    plater->select_view_3D("Preview");
    session->timer.Start(250);
    session->poll();
}

bool can_save(const std::string& owner)
{
    const auto found = sessions.find(owner);
    return found != sessions.end() && found->second->active && found->second->ready &&
        !found->second->building && !found->second->dialog && !found->second->sent;
}

void show_save(const std::string& owner)
{
    auto session = get(owner);
    session->poll();
    if (!can_save(owner))
        throw std::runtime_error("Slice for PlateCycler before saving the batch.");

    auto* plater = wxGetApp().plater();
    const int plate_count = plater->get_partplate_list().get_plate_count();
    wxDialog options(wxGetApp().mainframe, wxID_ANY, _L("Save PlateCycler file"));
    auto* layout = new wxBoxSizer(wxVERTICAL);
    auto* grid = new wxFlexGridSizer(2, 6, 12);
    auto add_number = [&](const wxString& label, int low, int high, int value) {
        grid->Add(new wxStaticText(&options, wxID_ANY, label), 0, wxALIGN_CENTER_VERTICAL);
        auto* field = new wxSpinCtrl(&options, wxID_ANY, wxEmptyString, wxDefaultPosition,
            wxDefaultSize, wxSP_ARROW_KEYS, low, high, value);
        grid->Add(field);
        return field;
    };
    const int low = session->current_plate_only ? session->first_plate : 1;
    const int high = session->current_plate_only ? low : plate_count;
    auto* first = add_number(_L("First plate"), low, high, session->first_plate);
    auto* last = add_number(_L("Last plate"), low, high, session->last_plate ? session->last_plate : high);
    auto* loops = add_number(_L("Queue loops"), 1, 99, session->loops);
    auto* cooldown = add_number(_L("Cooling minutes"), 0, 60, session->cooldown);
    auto* eject = new wxCheckBox(&options, wxID_ANY, _L("Eject last plate"));
    eject->SetValue(session->final_eject);
    // Offer (never apply silently) to carry on after the plates the last batch for this project stopped at.
    if (const auto offer = platecycler_continue_offer(platecycler_history_read(history_read_text()),
            history_project_name(), plate_count, session->current_plate_only)) {
        const auto& previous = offer->previous;
        auto* row = new wxBoxSizer(wxVERTICAL);
        row->Add(new wxStaticText(&options, wxID_ANY, from_u8("Last batch for this project: " +
            platecycler_history_range_text(previous.first_plate, previous.last_plate, previous.plates_total) +
            " (" + previous.action + " " + platecycler_history_time_text(previous.time) + ")")));
        auto* carry_on = new wxButton(&options, wxID_ANY, wxString::Format(_L("Continue from plate %d"), offer->from_plate));
        const int from = offer->from_plate, to = offer->to_plate;
        carry_on->Bind(wxEVT_BUTTON, [first, last, from, to](wxCommandEvent&) { first->SetValue(from); last->SetValue(to); });
        row->Add(carry_on, 0, wxTOP, options.FromDIP(6));
        layout->Add(row, 0, wxLEFT | wxRIGHT | wxTOP, options.FromDIP(14));
    }
    layout->Add(grid, 0, wxALL | wxEXPAND, options.FromDIP(14));
    layout->Add(eject, 0, wxLEFT | wxRIGHT | wxBOTTOM, options.FromDIP(14));
    layout->Add(options.CreateSeparatedButtonSizer(wxOK | wxCANCEL), 0, wxALL | wxEXPAND, options.FromDIP(10));
    options.SetSizerAndFit(layout);
    wxGetApp().UpdateDlgDarkUI(&options);
    if (options.ShowModal() != wxID_OK) return;
    if (first->GetValue() > last->GetValue())
        throw std::runtime_error("Choose a last plate at or after the first plate.");

    wxFileDialog picker(wxGetApp().mainframe, _L("Save PlateCycler file"), wxEmptyString,
        "PlateCycler batch.gcode.3mf", _L("PlateCycler print package (*.gcode.3mf)") + "|*.gcode.3mf",
        wxFD_SAVE | wxFD_OVERWRITE_PROMPT);
    if (picker.ShowModal() != wxID_OK) return;
    // Give the file the extension the package needs: "x" and "x.gcode" and "x.3mf" all
    // become "x.gcode.3mf" (keeping the typed name's stem).
    wxString chosen = picker.GetPath();
    {
        const wxString lowered = chosen.Lower();
        if (!lowered.EndsWith(".gcode.3mf")) {
            if (lowered.EndsWith(".3mf")) chosen.RemoveLast(4);
            if (chosen.Lower().EndsWith(".gcode")) chosen += ".3mf";
            else chosen += ".gcode.3mf";
        }
    }
    // The dialog only confirmed an overwrite of the name the user typed. If the corrected
    // name is another file that already exists, ask again before replacing it.
    if (chosen != picker.GetPath()) {
        boost::system::error_code exists_error;
        if (fs::exists(into_path(chosen), exists_error)) {
            wxMessageDialog confirm(wxGetApp().mainframe,
                from_path(into_path(chosen)) + "\n\n" + _L("This file already exists. Replace it?"),
                _L("Save PlateCycler file"), wxYES_NO | wxNO_DEFAULT | wxICON_QUESTION);
            wxGetApp().UpdateDlgDarkUI(&confirm);
            if (confirm.ShowModal() != wxID_YES) return;
        }
    }
    session->poll();
    if (!can_save(owner))
        throw std::runtime_error("The sliced batch changed. Slice for PlateCycler again.");
    session->export_slices();
    session->save_to = into_path(chosen);
    try {
        session->build(loops->GetValue(), cooldown->GetValue(), eject->GetValue(),
            first->GetValue(), last->GetValue());
    } catch (...) {
        session->save_to.clear();
        session->toolbar(session->ready && !session->sent);
        throw;
    }
}

void show_print(const std::string& owner)
{
    auto session = get(owner);
    if (session->building || session->dialog || session->sent)
        throw std::runtime_error("This PlateCycler batch is already being prepared or sent");
    session->poll();
    if (session->queue_changed) throw std::runtime_error(session->error);
    session->export_slices();
    SelectMachineDialog dialog(wxGetApp().plater());
    session->dialog = &dialog;
    const std::weak_ptr<Session> weak = session;
    dialog.configure_platecycler([weak](int loops, int cooldown, bool eject, int first, int last, bool keep_queue) {
        auto current = weak.lock();
        if (!current || !current->active) throw std::runtime_error("PlateCycler was unloaded");
        current->build(loops, cooldown, eject, first, last, keep_queue);
    }, [weak] {
        if (auto current = weak.lock()) {
            current->sent = true;
            current->toolbar(false);
            // Fires when the batch is handed to the print job, i.e. when it is actually being sent.
            std::string printer;
            try { if (current->dialog) printer = current->dialog->platecycler_printer_name(); } catch (...) {}
            current->record_history("sent", {}, printer);
        }
    },
        session->first_plate, session->last_plate, session->continue_batches, session->loops, session->cooldown, session->final_eject, session->current_plate_only);
    dialog.set_print_type(PrintFromType::FROM_NORMAL);
    dialog.prepare(PLATE_ALL_IDX);
    const int result = dialog.ShowModal();
    session->dialog = nullptr;
    if (result == wxID_OK && session->sent) {
        wxGetApp().plater()->select_view_3D("3D");
        wxGetApp().mainframe->select_tab(TAB_ID_PREPARE);
        session->pending_queue = false;
        const int total = wxGetApp().plater()->get_partplate_list().get_plate_count();
        if (auto next = next_platecycler_batch(session->first_plate, session->last_plate, total,
                session->continue_batches, result == wxID_OK && session->sent)) {
            session->first_plate = next->first;
            session->last_plate = next->second;
            // PrintJob retains the previous assets until upload finalization ends.
            const auto root = session->assets->root.parent_path().parent_path() /
                boost::uuids::to_string(boost::uuids::random_generator()()) / "job";
            fs::create_directories(root);
            session->assets = std::make_shared<Assets>(root);
            session->published.clear();
            session->sent = false;
            session->queue_project_ids = session->current_project_ids();
            session->pending_queue = true;
        }
    }
    session->toolbar(session->ready && !session->building && !session->sent);
}

namespace {
class HistoryDialog : public DPIDialog {
public:
    HistoryDialog(wxWindow* parent)
        : DPIDialog(parent, wxID_ANY, _L("PlateCycler History"), wxDefaultPosition, wxDefaultSize, wxCAPTION | wxCLOSE_BOX)
    {
        SetBackgroundColour(*wxWHITE);
        SetFont(Label::Body_14);
        auto* column = new wxBoxSizer(wxVERTICAL);
        m_empty = new wxStaticText(this, wxID_ANY, _L("Nothing has been saved or sent yet."));
        m_list = new wxListCtrl(this, wxID_ANY, wxDefaultPosition, wxSize(FromDIP(820), FromDIP(320)),
            wxLC_REPORT | wxLC_SINGLE_SEL | wxLC_HRULES);
        const struct { const char* title; int width; } columns[] = {{"When", 110}, {"Event", 60}, {"Project", 170},
            {"Plates", 140}, {"Loops", 50}, {"Cooling", 70}, {"File / printer", 190}};
        for (int i = 0; i < 7; ++i) m_list->InsertColumn(i, _L(columns[i].title), wxLIST_FORMAT_LEFT, FromDIP(columns[i].width));
        column->Add(m_empty, 0, wxALL, FromDIP(14));
        column->Add(m_list, 1, wxEXPAND | wxALL, FromDIP(12));
        fill();

        auto* buttons = new DialogButtons(this, {"Clear history", "Close"}, "Close", 1);
        buttons->GetButtonFromIndex(0)->Bind(wxEVT_BUTTON, [this](wxCommandEvent&) { clear(); });
        buttons->GetButtonFromIndex(1)->Bind(wxEVT_BUTTON, [this](wxCommandEvent&) { EndModal(wxID_CLOSE); });
        column->Add(buttons, 0, wxEXPAND);
        m_clear = buttons->GetButtonFromIndex(0);
        m_clear->Enable(m_list->GetItemCount() > 0);
        SetSizerAndFit(column);
        Layout();
        wxGetApp().UpdateDlgDarkUI(this);
        // The dark pass leaves list rows in the dim grey used for disabled text.
        m_list->SetTextColour(GetForegroundColour());
    }

private:
    wxStaticText* m_empty{nullptr};
    wxListCtrl* m_list{nullptr};
    Button* m_clear{nullptr};

    void on_dpi_changed(const wxRect&) override {}

    void fill()
    {
        m_list->DeleteAllItems();
        for (const auto& entry : platecycler_history_newest_first(platecycler_history_read(history_read_text()))) {
            const long row = m_list->InsertItem(m_list->GetItemCount(), from_u8(platecycler_history_time_text(entry.time)));
            m_list->SetItem(row, 1, entry.action == "saved" ? _L("Saved") : _L("Sent"));
            m_list->SetItem(row, 2, from_u8(entry.project));
            m_list->SetItem(row, 3, from_u8(platecycler_history_range_text(entry.first_plate, entry.last_plate, entry.plates_total)));
            m_list->SetItem(row, 4, wxString::Format("%d", entry.loops));
            m_list->SetItem(row, 5, wxString::Format(_L("%d min"), entry.cooldown_min));
            m_list->SetItem(row, 6, from_u8(entry.action == "saved" ? entry.file : entry.printer));
        }
        const bool any = m_list->GetItemCount() > 0;
        m_list->Show(any);
        m_empty->Show(!any);
    }

    void clear()
    {
        MessageDialog confirm(this, _L("Delete the whole PlateCycler history? This cannot be undone."),
            _L("Clear history"), wxYES_NO | wxNO_DEFAULT | wxICON_QUESTION);
        if (confirm.ShowModal() != wxID_YES) return;
        boost::system::error_code ec;
        fs::remove(history_path(), ec);
        if (ec) {
            BOOST_LOG_TRIVIAL(warning) << "PlateCycler history was not deleted: " << ec.message();
            show_error(this, _L("Could not delete the PlateCycler history."));
        }
        fill();
        m_clear->Enable(m_list->GetItemCount() > 0);
        Layout();
        Fit();
    }
};
} // namespace

void show_history()
{
    HistoryDialog dialog(wxGetApp().mainframe);
    dialog.ShowModal();
}

json request(const std::string& owner) {
    auto session = get(owner);
    if (!session->building) throw std::runtime_error("No PlateCycler batch preparation is active");
    return session->build_request;
}
void publish(const std::string& owner, const std::string& path) {
    auto session = get(owner);
    const fs::path expected = session->assets->root / "prepared.gcode.3mf";
    if (!session->building || !fs::is_regular_file(expected) ||
        fs::canonical(into_path(from_u8(path))) != fs::canonical(expected) || fs::file_size(expected) == 0)
        throw std::runtime_error("The prepared PlateCycler package is not valid for this job");
    session->published = path;
}
json status(const std::string& owner) {
    auto session = get(owner);
    session->poll();
    return {{"ready",session->ready},{"building",session->building},{"sent",session->sent},
        {"dialog_open",session->dialog != nullptr},{"error",session->error},{"published",session->published},{"printer_model",session->model},{"first_plate",session->first_plate},{"last_plate",session->last_plate},{"continue_batches",session->continue_batches},{"current_plate_only",session->current_plate_only}};
}
void export_batch(const std::string& owner, int loops, int cooldown, bool final_eject, int first_plate, int last_plate) {
    auto session = get(owner);
    if (session->building || session->dialog || session->sent)
        throw std::runtime_error("This PlateCycler batch is already being prepared or sent");
    session->export_slices();
    session->build(loops,cooldown,final_eject,first_plate,last_plate);
}
void close(const std::string& owner) {
    const auto found = sessions.find(owner);
    if (found == sessions.end()) return;
    auto session = found->second;
    session->active = false;
    session->timer.Stop();
    if (session->dialog && session->dialog->IsModal()) session->dialog->EndModal(wxID_CANCEL);
    sessions.erase(found);
}
void close_all() {
    // Move the map out first: EndModal() can re-enter code that looks sessions up.
    auto closing = std::exchange(sessions, {});
    for (auto& [owner, session] : closing) {
        session->active = false;
        session->timer.Stop();
        if (session->dialog && session->dialog->IsModal()) session->dialog->EndModal(wxID_CANCEL);
    }
    // Sessions still referenced by an in-flight build callback stay alive with a stopped timer;
    // that callback already checks `active` before touching anything.
}
} } // namespace Slic3r::platecycler
