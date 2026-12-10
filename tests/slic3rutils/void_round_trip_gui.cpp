#include "slic3r/GUI/GUI_App.hpp"
#include "slic3r/GUI/GUI.hpp"
#include "slic3r/GUI/GLCanvas3D.hpp"
#include "slic3r/GUI/Plater.hpp"
#include "slic3r/GUI/PartPlate.hpp"
#include "slic3r/GUI/MainFrame.hpp"
#include "slic3r/GUI/GUI_ObjectList.hpp"
#include "slic3r/GUI/PresetComboBoxes.hpp"
#include "slic3r/GUI/BBLTopbar.hpp"
#include "slic3r/GUI/Tab.hpp"
#include "slic3r/GUI/Widgets/StateColor.hpp"
#include <wx/dialog.h>
#include <wx/dcmemory.h>
#include <glad/gl.h>
#include "slic3r/GUI/Selection.hpp"
#include "slic3r/GUI/VoidSplitterBridge.hpp"
#include "libslic3r/Utils.hpp"
#include "libslic3r/PresetBundle.hpp"
#include <boost/filesystem.hpp>
#include <boost/filesystem/fstream.hpp>
#include <nlohmann/json.hpp>
#include <wx/menu.h>
#include <chrono>
#include <wx/timer.h>
#include <wx/utils.h>

namespace Slic3r { namespace GUI {
namespace {
namespace fs = boost::filesystem;
using Json = nlohmann::json;

class RoundTripTest : public wxTimer {
public:
    explicit RoundTripTest(fs::path directory) : root(std::move(directory)) { Start(500); }
    void Notify() override {
        if (executing) return;
        executing = true;
        try {
            tick();
        } catch (const std::exception &e) {
            Stop();
            save("failure", {{"stage", stage}, {"error", e.what()}});
        }
        executing = false;
    }
private:
    fs::path root;
    int stage = 0;
    bool executing = false;

    void save(const std::string &name, const Json &value) {
        const fs::path temp = root / (name + ".tmp");
        { fs::ofstream stream(temp); stream << value.dump(2); }
        fs::rename(temp, root / (name + ".json"));
    }
    void mark(const std::string &name) {
        const auto now = std::chrono::system_clock::now().time_since_epoch();
        save("timing-" + name, {{"unix_ns", std::chrono::duration_cast<std::chrono::nanoseconds>(now).count()}});
    }
    void capture(Plater &plater, const std::string &name) {
        auto &model = plater.model();
        Json data = {{"project",into_u8(plater.get_project_filename(".3mf"))}, {"model_id",model.id().id},
                     {"objects",Json::array()}, {"plates",Json::array()}};
        auto &list = plater.get_partplate_list();
        for (int i = 0; i < list.get_plate_count(); ++i) {
            auto *plate = list.get_plate(i);
            data["plates"].push_back({{"name",plate->get_plate_name()}, {"locked",plate->is_locked()}});
        }
        for (size_t o = 0; o < model.objects.size(); ++o) {
            const auto *object = model.objects[o];
            Json row = {{"name",object->name}, {"id",object->id().id}, {"paint",object->is_mm_painted()}, {"volumes",object->volumes.size()}, {"instances",Json::array()}};
            for (size_t i = 0; i < object->instances.size(); ++i) {
                const auto *instance = object->instances[i];
                const auto &matrix = instance->get_matrix().matrix();
                std::vector<double> values(matrix.data(), matrix.data()+16);
                row["instances"].push_back({{"id",instance->id().id}, {"matrix",values},
                                            {"plate",list.find_instance_belongs(int(o),int(i))}});
            }
            data["objects"].push_back(std::move(row));
        }
        if (!plater.export_3mf_copy(root / (name + ".3mf")))
            throw std::runtime_error("Cannot export verification project");
        save(name,data);
    }
    static PlaterPresetComboBox *printer_combo(wxWindow *window) {
        if (auto *combo=dynamic_cast<PlaterPresetComboBox*>(window))
            if (combo->get_type()==Preset::TYPE_PRINTER) return combo;
        for (auto *child:window->GetChildren())
            if (auto *combo=printer_combo(child)) return combo;
        return nullptr;
    }
    static void choose_printer(const std::string &name) {
        auto *combo=printer_combo(wxGetApp().mainframe);
        if (!combo) throw std::runtime_error("Prepare printer selector missing");
        for (unsigned i=0;i<combo->GetCount();++i) {
            if (into_u8(combo->GetItemAlias(i))!=name && into_u8(combo->GetString(i))!=name) continue;
            combo->SetSelection(i);
            wxCommandEvent event(wxEVT_COMBOBOX,combo->GetId());
            event.SetEventObject(combo);
            event.SetInt(i);
            combo->GetEventHandler()->ProcessEvent(event);
            return;
        }
        throw std::runtime_error("Printer missing from Prepare selector: "+name);
    }
    void capture_empty(Plater &plater, const std::string &name) {
        if (!plater.model().objects.empty()) throw std::runtime_error("Expected an empty Prepare workspace");
        const auto &bundle=*wxGetApp().preset_bundle;
        const auto *colors=bundle.project_config.option<ConfigOptionStrings>("filament_colour");
        if (!colors) throw std::runtime_error("Project palette missing");
        save(name,{{"printer",bundle.printers.get_selected_preset_name()},{"colors",colors->values},
                   {"materials",bundle.filament_presets},{"object_count",plater.model().objects.size()}});
    }
    void theme() {
        auto rgb=[](const wxColour &color) {return into_u8(color.GetAsString(wxC2S_HTML_SYNTAX));};
        auto sample=[&]() {
            return Json{{"panel",rgb(StateColor::darkModeColorFor(wxColour("#FFFFFF")))},
                        {"button",rgb(StateColor::darkModeColorFor(wxColour("#7540B0")))},
                        {"sidebar",rgb(StateColor::darkModeColorFor(wxColour("#F8F8F8")))}};
        };
        const bool was_dark=StateColor::darkModeColorFor(*wxWHITE)!=*wxWHITE;
        StateColor::SetDarkMode(false);
        const auto light=sample();
        StateColor::SetDarkMode(true);
        const auto dark=sample();
        StateColor::SetDarkMode(was_dark);
        auto *bar=wxGetApp().mainframe->topbar();
        wxBitmap sample_bitmap(24,24);
        wxMemoryDC dc(sample_bitmap);
        bar->GetArtProvider()->DrawBackground(dc,bar,wxRect(0,0,24,24));
        wxColour painted;
        if (!dc.GetPixel(12,12,&painted)) throw std::runtime_error("Cannot sample native toolbar paint");
        dc.SelectObject(wxNullBitmap);
        save("theme",{{"light",light},{"dark",dark},{"topbar",rgb(painted)}});
    }
    void capture_canvas(GLCanvas3D &canvas, const std::string &name) {
        canvas.set_as_dirty();
        canvas.render();
        GLint viewport[4] = {};
        glGetIntegerv(GL_VIEWPORT, viewport);
        const int width = viewport[2], height = viewport[3];
        if (width <= 0 || height <= 0)
            throw std::runtime_error("The selection test did not render a viewport");
        std::vector<unsigned char> pixels(size_t(width) * height * 4);
        glReadBuffer(GL_FRONT);
        glReadPixels(viewport[0], viewport[1], width, height, GL_RGBA, GL_UNSIGNED_BYTE, pixels.data());
        glReadBuffer(GL_BACK);
        wxImage image(width, height);
        auto *rgb = image.GetData();
        for (int y = 0; y < height; ++y)
            for (int x = 0; x < width; ++x) {
                const auto *pixel = &pixels[(size_t(height - 1 - y) * width + x) * 4];
                std::copy_n(pixel, 3, rgb + (size_t(y) * width + x) * 3);
            }
        if (!image.SaveFile(from_path(root / (name + ".png")), wxBITMAP_TYPE_PNG))
            throw std::runtime_error("Could not save the selection test image");
    }
    void tick() {
        auto *plater = wxGetApp().plater();
        if (!plater || plater->is_loading_project() || plater->is_background_process_slicing()) return;
        if (stage==0) {
            for (auto *window : wxTopLevelWindows) {
                auto *dialog = dynamic_cast<wxDialog*>(window);
                if (dialog && dialog->IsModal()) {
                    const auto title=dialog->GetTitle().Lower();
                    if (title.Contains("version") || title.Contains("update") || title.Contains("release notes"))
                        throw std::runtime_error("Unsolicited startup dialog: "+into_u8(title));
                    return;
                }
            }
            const bool single_source_fixture = fs::exists(root/"small-figure.marker");
            const bool multi = fs::exists(root/"multi-volume.marker");
            const std::string fixture = single_source_fixture ? (multi ? "multi-volume.3mf" : "figure.3mf") : "Painted Figure - Native Round Trip.3mf";
            if (fs::path(into_u8(plater->get_project_filename(".3mf"))).filename() != fixture) return;
            const auto &objects = plater->model().objects;
            if (objects.size() != (single_source_fixture ? 1u : 3u)) return;
            size_t selected = 0;
            while (selected<objects.size() && objects[selected]->name!=(single_source_fixture ? (multi ? "Multi-volume fixture" : "UMesh_Pop_Star_Vibes_0916121308_generate5_2.stl") : "Round-trip Figure")) ++selected;
            if (selected==objects.size() || objects[selected]->instances.size()!=(single_source_fixture ? 1u : 2u))
                throw std::runtime_error("Unrecognized fixture");
            const auto &copies = objects[selected]->instances;
            const size_t left = (single_source_fixture || copies[0]->get_offset().x()<copies[1]->get_offset().x()) ? 0 : 1;
            if (fs::exists(root/"selection-render.marker")) {
                auto &canvas = *plater->canvas3D();
                canvas.get_selection().clear();
                canvas.zoom_to_volumes();
                capture_canvas(canvas, "unselected");
                canvas.get_selection().add_instance(unsigned(selected), unsigned(left), true);
                capture_canvas(canvas, "selected");
                save("selection-render", {{"show_outline", wxGetApp().show_outline()}});
                Stop();
                return;
            }
            plater->canvas3D()->get_selection().add_instance(unsigned(selected),unsigned(left),true);
            wxGetApp().obj_list()->update_selections();
            std::vector<int> selected_objects, selected_volumes;
            wxGetApp().obj_list()->get_selection_indexes(selected_objects,selected_volumes);
            if (selected_objects != std::vector<int>{int(selected)} || !selected_volumes.empty()) return;
            if (!void_splitter::available(*plater)) return;
            mark("project-ready");
            capture(*plater,"before");
            auto *menu = plater->object_menu();
            menu->UpdateUI(plater);
            const int id = menu->FindItem("Split with Void Splitter");
            if (id==wxNOT_FOUND || !menu->IsEnabled(id)) throw std::runtime_error("Native menu item missing or disabled");
            wxCommandEvent event(wxEVT_MENU,id);
            event.SetEventObject(menu);
            mark("menu-invoke");
            if (!menu->GetEventHandler()->ProcessEvent(event)) throw std::runtime_error("Native menu did not handle command");
            mark("menu-return");
            auto dispatch = void_splitter::status();
            if (!dispatch.value("busy",false)) throw std::runtime_error("Native menu did not start a review");
            const auto job_path=into_path(from_u8(dispatch.at("job").get<std::string>()));
            fs::copy_file(job_path/"input.3mf",root/"selected-input.3mf");
            fs::copy_file(job_path/"request.json",root/"selected-request.json");
            dispatch["context_menu_registered"] = true;
            dispatch["context_menu_enabled_at_start"] = true;
            dispatch["host_title"] = into_u8(wxGetApp().mainframe->GetTitle());
            save("dispatch",dispatch);
        } else if (stage==1) {
            const auto status = void_splitter::status();
            if (status.value("busy",false)) return;
            if (status.value("state",std::string())!="applied") throw std::runtime_error(status.dump());
            if (!plater->can_undo()) return;
            mark("applied");
            capture(*plater,"applied");
            mark("undo-start");
            plater->undo();
            mark("undo-return");
        } else if (stage==2) {
            if (!plater->can_redo()) return;
            mark("undo-observed");
            capture(*plater,"undo");
            mark("redo-start");
            plater->redo();
            mark("redo-return");
        } else if (stage==3) {
            mark("redo-observed");
            capture(*plater,"redo");
            if (fs::exists(root/"small-figure.marker")) { Stop(); return; }
            plater->undo();
        } else if (stage==4) {
            capture(*plater,"preset-original");
            theme();
            choose_printer("Bambu Lab A1 mini");
        } else if (stage==5) {
            capture(*plater,"preset-mini");
            choose_printer("Bambu Lab A1");
        } else if (stage==6) {
            capture(*plater,"preset-a1");
            if (!wxGetApp().get_tab(Preset::TYPE_PRINT)->select_preset("0.16mm Optimal @BBL A1"))
                throw std::runtime_error("Could not select the secondary process preset");
        } else if (stage==7) {
            capture(*plater,"preset-process");
            plater->delete_all_objects_from_model();
        } else if (stage==8) {
            capture_empty(*plater,"empty-a1");
            choose_printer("Bambu Lab A1 mini");
        } else {
            capture_empty(*plater,"empty-mini");
            Stop();
        }
        ++stage;
    }
};
}
void start_void_round_trip_test() {
    wxString value;
    if (!wxGetEnv("VOID_SLICER_TEST_DIRECTORY",&value) || value.empty()) return;
    const auto root=into_path(value);
    boost::system::error_code ec;
    if (!root.is_absolute() || !fs::is_regular_file(root/"fixture-test.marker",ec) || ec) return;
    if (!fs::equivalent(root/"profile",fs::path(data_dir()),ec) || ec) return;
    static RoundTripTest test(root);
}
} }
