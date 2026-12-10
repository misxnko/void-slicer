#include "VoidSplitterBridge.hpp"
#include "libslic3r/Format/STL.hpp"
#include "libslic3r/ClipperUtils.hpp"
#include "libslic3r/TriangleMeshSlicer.hpp"
#include "Plater.hpp"
#include "Selection.hpp"
#include "GLCanvas3D.hpp"
#include "PartPlate.hpp"
#include "GUI_App.hpp"
#include "GUI.hpp"
#include "NotificationManager.hpp"
#include "GUI_Utils.hpp"
#include "MsgDialog.hpp"
#include "I18N.hpp"
#include "Widgets/Button.hpp"
#include "Widgets/ComboBox.hpp"
#include "Widgets/DialogButtons.hpp"
#include "Widgets/Label.hpp"
#include "Widgets/TextInput.hpp"
#include <wx/sizer.h>
#include <wx/stattext.h>
#include "libslic3r/PresetBundle.hpp"
#include "libslic3r/Format/bbs_3mf.hpp"
#include "libslic3r/Utils.hpp"
#include <boost/filesystem.hpp>
#include <boost/filesystem/fstream.hpp>
#include <boost/uuid/random_generator.hpp>
#include <boost/uuid/uuid_io.hpp>
#include <nlohmann/json.hpp>
#include <wx/process.h>
#include <wx/menu.h>
#include <wx/panel.h>
#include <wx/weakref.h>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <wx/stdpaths.h>
#include <wx/timer.h>
#include <wx/utils.h>
#include <fstream>
#include <memory>
#include <optional>

namespace Slic3r { namespace GUI { namespace void_splitter {
namespace fs=boost::filesystem;
using json=nlohmann::json;
std::vector<KitPlacement> validate_kit(Model& kit, int plate_count, const DynamicPrintConfig& config,
    const std::vector<int>& mapping) {
    if (plate_count<1 || plate_count>36 || kit.objects.empty() || kit.objects.size()>1000)
        throw std::runtime_error("Void Splitter returned an invalid kit or plate count");
    const auto* shape=config.option<ConfigOptionPoints>("printable_area");
    const auto* height=config.option<ConfigOptionFloat>("printable_height");
    if (!shape || !height || shape->values.size()!=4) throw std::runtime_error("Void Splitter requires a rectangular FFF printer profile");
    Vec2d lo=shape->values[0],hi=lo;
    for(const auto& point:shape->values){lo=lo.cwiseMin(point);hi=hi.cwiseMax(point);}
    if ((hi-lo).minCoeff()<=0 || !std::isfinite(height->value) || height->value<=0)
        throw std::runtime_error("The active build volume is invalid");
    for(const auto& point:shape->values) if ((point.x()!=lo.x() && point.x()!=hi.x()) || (point.y()!=lo.y() && point.y()!=hi.y()))
        throw std::runtime_error("Void Splitter requires a rectangular FFF printer profile");
    const Vec2d step=(hi-lo).cast<int>().cast<double>()*1.2;
    const int cols=int(std::ceil(std::sqrt(double(plate_count))));
    std::vector<KitPlacement> placements; std::vector<int> plate_color(plate_count,-1);
    struct Footprint {
        const ModelVolume* volume;
        Transform3d transform;
        BoundingBoxf3 bounds;
        std::optional<ExPolygons> projected;
        const ExPolygons& polygons() {
            if (!projected)
                projected = union_ex(project_mesh(volume->mesh().its, transform, [] {}));
            return *projected;
        }
    };
    auto overlap_xy = [](const BoundingBoxf3& a, const BoundingBoxf3& b) {
        return a.min.x() < b.max.x() && a.max.x() > b.min.x() &&
               a.min.y() < b.max.y() && a.max.y() > b.min.y();
    };
    std::vector<std::vector<Footprint>> footprints(plate_count);
    const auto* exclusions=config.option<ConfigOptionPoints>("bed_exclude_area");
    for(auto* object:kit.objects) {
        if (object->volumes.size()!=1 || object->instances.size()!=1 || !object->printable ||
            !object->instances[0]->printable || !object->volumes[0]->is_model_part() || object->is_mm_painted())
            throw std::runtime_error("The reviewed kit must contain individual printable single-color solid parts");
        auto* volume=object->volumes[0];
        if (volume->mesh().empty() || !volume->mesh().stats().manifold() || !(volume->mesh().stats().volume>0))
            throw std::runtime_error("The returned kit contains an empty or non-manifold part");
        const int slot=volume->extruder_id();
        if(slot<1 || slot>int(mapping.size())) throw std::runtime_error("A returned part refers to an invalid filament slot");
        const auto bb=object->instance_bounding_box(0);
        if(!bb.min.allFinite() || !bb.max.allFinite()) throw std::runtime_error("The returned kit has a non-finite transform");
        int found=-1;Vec3d origin=Vec3d::Zero();BoundingBoxf3 local;
        for(int p=0;p<plate_count;++p) {
            const Vec3d offset((p%cols)*step.x(),-(p/cols)*step.y(),0);
            const Vec3d min=bb.min-offset,max=bb.max-offset;
            if(min.x()>=lo.x()-1e-5 && min.y()>=lo.y()-1e-5 && max.x()<=hi.x()+1e-5 && max.y()<=hi.y()+1e-5 &&
                min.z()>=-1e-5 && max.z()<=height->value+1e-5) {
                if(found!=-1)throw std::runtime_error("A returned part belongs to more than one plate");
                found=p;origin=offset;local=BoundingBoxf3(min,max);
            }
        }
        if(found<0)throw std::runtime_error("A returned part does not fit the active printer build volume");
        Footprint footprint{volume, Eigen::Translation3d(-origin) * object->instances[0]->get_matrix() * volume->get_matrix(), local, {}};
        if (exclusions && exclusions->values.size() % 4 != 0)
            throw std::runtime_error("The printer bed exclusion format is unsupported");
        if (exclusions) for (size_t i = 0; i < exclusions->values.size(); i += 4) {
            Polygon exclusion;
            BoundingBoxf3 bounds;
            for (size_t j = i; j < i + 4; ++j) {
                const auto& point = exclusions->values[j];
                exclusion.points.emplace_back(Point::new_scale(point.x(), point.y()));
                bounds.merge(Vec3d(point.x(), point.y(), 0));
            }
            if (overlap_xy(local, bounds) && !intersection_ex(footprint.polygons(), ExPolygons{ExPolygon(exclusion)}).empty())
                throw std::runtime_error("A returned part overlaps a printer bed exclusion");
        }
        for (auto& other : footprints[found]) {
            if (overlap_xy(local, other.bounds) && !intersection_ex(footprint.polygons(), other.polygons()).empty())
                throw std::runtime_error("Returned kit parts overlap on the print plate");
        }
        footprints[found].push_back(std::move(footprint));
        if(plate_color[found]!=-1 && plate_color[found]!=slot)throw std::runtime_error("The returned kit mixes colors on a color plate");
        plate_color[found]=slot;
        placements.push_back({found,object->instances[0]->get_offset()-origin});
    }
    if(std::find(plate_color.begin(),plate_color.end(),-1)!=plate_color.end())throw std::runtime_error("The returned kit contains an empty plate");
    return placements;
}
void set_source_volumes(std::vector<KitPlacement>& placements, const ModelObject& source, const std::vector<int>& indices)
{
    if (indices.size() != placements.size())
        throw std::runtime_error("Void Splitter returned an incomplete source-volume map");
    std::vector<bool> represented(source.volumes.size(), false);
    for (size_t i = 0; i < indices.size(); ++i) {
        const int index = indices[i];
        if (index < -1 || index >= int(source.volumes.size()))
            throw std::runtime_error("A returned part refers to an unknown source volume");
        placements[i].source_volume = index;
        if (index >= 0) represented[size_t(index)] = true;
    }
    if (std::find(represented.begin(), represented.end(), false) != represented.end())
        throw std::runtime_error("The returned kit omits a source volume");
}
namespace {
std::string truncate_text(const std::string& text, size_t limit) {
    if (text.size() <= limit) return text;
    size_t end = limit;
    while (end > 0 && (static_cast<unsigned char>(text[end]) & 0xC0) == 0x80) --end; // do not cut a UTF-8 sequence
    return text.substr(0, end) + "...";
}
}
CareReport parse_care_report(const std::string& text, bool report_present, int exit_code)
{
    CareReport report;
    const std::string code = exit_code >= 0 ? " (exit code " + std::to_string(exit_code) + ")" : std::string();
    const std::string retry = " Try again, and reinstall Void Slicer if it keeps happening.";
    const auto fail = [&report](const std::string& message) {
        report.ok = false;
        report.message = message;
        report.warnings.clear();
        return report;
    };
    if (!report_present || text.find_first_not_of(" \t\r\n") == std::string::npos)
        return fail("Void Care stopped without writing a result" + code + "." + retry);
    json doc;
    try { doc = json::parse(text, nullptr, false); }
    catch (...) { doc = json(json::value_t::discarded); }
    if (doc.is_discarded() || !doc.is_object())
        return fail("Void Care returned a result that this Void Slicer cannot read" + code + "." + retry);
    const auto protocol = doc.find("protocol");
    if (protocol == doc.end() || !protocol->is_number() || protocol->get<double>() != 1.0) {
        const std::string found = (protocol != doc.end() && protocol->is_number()) ?
            " (it reported protocol " + protocol->dump() + ")" : std::string();
        return fail("The installed Void Care is a different version than this Void Slicer supports" + found +
                    ". Reinstall Void Slicer.");
    }
    const auto ok = doc.find("ok");
    if (ok == doc.end() || !ok->is_boolean())
        return fail("Void Care's result did not say whether the cradle was made" + code + "." + retry);
    if (!ok->get<bool>()) {
        std::string error;
        const auto field = doc.find("error");
        if (field != doc.end() && field->is_string()) error = field->get<std::string>();
        if (error.find_first_not_of(" \t\r\n") == std::string::npos)
            return fail("Void Care could not make the cradle" + code + ".");
        return fail("Void Care could not make the cradle: " + truncate_text(error, 500));
    }
    report.ok = true;
    report.message = "Void Care added a PLA cradle on a new Extra Draft plate.";
    const auto exact = doc.find("exact_fit");
    if (exact != doc.end() && exact->is_boolean() && !exact->get<bool>()) {
        const std::string line = "Warning: the fit is approximate, so check the cradle against your print before using it.";
        report.warnings.push_back(line);
        report.message += "\n" + line;
    }
    const auto note = doc.find("note");
    if (note != doc.end() && note->is_string() && note->get<std::string>().find_first_not_of(" \t\r\n") != std::string::npos) {
        const std::string line = "Note: " + truncate_text(note->get<std::string>(), 350);
        report.warnings.push_back(line);
        report.message += "\n" + line;
    }
    const auto style = doc.find("style");
    if (style != doc.end() && style->is_string() && !style->get<std::string>().empty())
        report.message += "\nStyle: " + truncate_text(style->get<std::string>(), 40);
    const auto grams = doc.find("estimated_pla_g");
    if (grams != doc.end() && grams->is_number()) {
        const double value = grams->get<double>();
        if (std::isfinite(value) && value >= 0 && value < 1e6)
            report.message += "\nEstimated PLA: " + std::to_string(std::llround(value)) + " g";
    }
    const auto reasons = doc.find("reasons");
    if (reasons != doc.end() && reasons->is_array()) {
        int shown = 0;
        for (const auto& reason : *reasons) {
            if (shown >= 3) break;
            if (!reason.is_string() || reason.get<std::string>().empty()) continue;
            report.message += "\n- " + truncate_text(reason.get<std::string>(), 200);
            ++shown;
        }
    }
    return report;
}
namespace {
std::pair<int,int> selection(Plater& plater,int object,int instance) {
    if(object<0 || instance<0) {
        const auto& current=plater.get_selection();
        if(!current.is_single_full_instance() && !current.is_single_full_object())throw std::runtime_error("Select one complete model instance");
        object=current.get_object_idx();instance=current.get_instance_idx();
    }
    auto& model=plater.model();
    if(object<0 || object>=int(model.objects.size()) || instance<0 || instance>=int(model.objects[object]->instances.size()))
        throw std::runtime_error("Select one complete model instance");
    auto* source=model.objects[object];
    if(!eligible_source(*source,size_t(instance)))
        throw std::runtime_error("Select a printable mesh or multipart object without modifiers, editable text, cut connectors, custom layers or local support/seam/texture annotations");
    if(plater.printer_technology()!=ptFFF || plater.is_background_process_slicing() || plater.is_loading_project())
        throw std::runtime_error("Finish the current load or slice before splitting an FFF model");
    return {object,instance};
}
fs::path result_file(const fs::path& root,const json& result,const char* key) {
    if(!result.contains(key) || !result[key].is_string())throw std::runtime_error("Void Splitter returned an incomplete result manifest");
    fs::path relative=into_path(from_u8(result[key].get<std::string>()));
    if(relative.empty() || relative.is_absolute() || relative.has_root_name())throw std::runtime_error("Void Splitter result paths must stay inside this job");
    fs::path path=root;
    for(const auto& part:relative) {
        if(part==".." || part==".")throw std::runtime_error("Void Splitter result paths must stay inside this job");
        path/=part;
        if(fs::is_symlink(fs::symlink_status(path)))throw std::runtime_error("Linked Void Splitter results are not accepted");
    }
    if(!fs::is_regular_file(path))throw std::runtime_error("A Void Splitter result file is missing");
    const auto canonical=fs::canonical(path),base=fs::canonical(root);
    const auto contained=fs::relative(canonical,base);
    if(contained.empty() || *contained.begin()=="..")throw std::runtime_error("A Void Splitter result escapes its job directory");
    return canonical;
}
void notify(const std::string& text,bool error=false,const fs::path& folder=fs::path()) {
    if(auto* p=wxGetApp().plater())p->get_notification_manager()->push_notification(NotificationType::CustomNotification,
        error?NotificationManager::NotificationLevel::ErrorNotificationLevel:NotificationManager::NotificationLevel::RegularNotificationLevel,text,
        folder.empty()?std::string():"Open assembly folder",folder.empty()?std::function<bool(wxEvtHandler*)>():
        std::function<bool(wxEvtHandler*)>([folder](wxEvtHandler*){wxLaunchDefaultApplication(from_path(folder));return true;}));
}
class Job:public wxEvtHandler {
public:
    wxTimer timer{this};
    Plater* plater=nullptr;
    ObjectID model_id,object_id,instance_id;
    std::vector<ObjectID> source_volume_ids;
    Model source_snapshot;
    int snapshot_instance=0;
    DynamicPrintConfig profile_snapshot;
    std::string input_digest;
    fs::path root;
    long process_id=0;
    int exit_ticks=0;
    bool result_seen=false;
    std::chrono::steady_clock::time_point result_first_seen;
    bool busy=false;
    std::string outcome="waiting";
    std::string message;
    Job(){Bind(wxEVT_TIMER,[this](wxTimerEvent&){poll();});}
    wxWeakRef<wxPanel> review_panel;
    void close_panel() {
        if (review_panel && wxGetApp().plater() == plater)
            plater->remove_dock_pane(review_panel.get());
        review_panel = nullptr;
    }
    void check_project() const {
        if(!plater || wxGetApp().plater()!=plater || plater->model().id()!=model_id)
            throw std::runtime_error("The open project changed while Void Splitter was running; the kit was kept on disk");
        if(plater->is_loading_project() || plater->is_background_process_slicing())
            throw std::runtime_error("Finish loading or slicing before returning the kit");
    }
    void unchanged(const DynamicPrintConfig& active_config) const {
        check_project();
        const auto where=find_source(plater->model(),object_id,instance_id);
        const auto* source=plater->model().objects[where.first];
        const auto* saved=source_snapshot.objects[0];
        bool same = eligible_source(*source,size_t(where.second)) && source->name == saved->name &&
            source->config.get() == saved->config.get() && source->volumes.size() == saved->volumes.size() &&
            source->instances[where.second]->get_matrix().isApprox(saved->instances[snapshot_instance]->get_matrix(),1e-10);
        for (size_t i = 0; same && i < source->volumes.size(); ++i) {
            const auto& now = *source->volumes[i];
            const auto& before = *saved->volumes[i];
            same = now.id() == source_volume_ids[i] && now.name == before.name && now.material_id() == before.material_id() &&
                now.config.get() == before.config.get() && &now.mesh() == &before.mesh() &&
                now.get_matrix().isApprox(before.get_matrix(),1e-10) &&
                now.mmu_segmentation_facets.equals(before.mmu_segmentation_facets);
        }
        if (!same)
            throw std::runtime_error("The original meshes, settings, paint or transforms changed during review");
        if(!(profile_snapshot == active_config))
            throw std::runtime_error("Printer, filament or slicing settings changed; split again using the current settings");
        std::string input=into_u8(from_path(root/"input.3mf")),digest;
        if(!bbl_calc_md5(input,digest) || digest!=input_digest)throw std::runtime_error("The exported input changed while Void Splitter was running");
    }
    void complete(const json& result) {
        check_project();
        const auto project=result_file(root,result,"project");
        const auto assembly=result_file(root,result,"assembly");const auto assembly_map=result_file(root,result,"map");
        if(project.extension()!=".3mf" || fs::file_size(project)>512ULL*1024*1024)
            throw std::runtime_error("Void Splitter returned an unsupported print project");
        if(!result.contains("colors") || !result["colors"].is_array())throw std::runtime_error("Void Splitter did not return its filament colors");
        Model kit;DynamicPrintConfig returned_config;PlateDataPtrs plates;std::vector<Preset*> presets;
        ConfigSubstitutionContext substitutions(ForwardCompatibilitySubstitutionRule::Enable);
        bool bbl=false,orca=false;Semver version;
        const auto release=[&]{release_PlateData_list(plates);for(auto* preset:presets)delete preset;presets.clear();};
        try {
            if(!load_bbs_3mf(into_u8(from_path(project)).c_str(),&returned_config,&substitutions,&kit,&plates,&presets,&bbl,&orca,&version,
                nullptr,LoadStrategy::LoadModel|LoadStrategy::LoadConfig|LoadStrategy::Silence))
                throw std::runtime_error("Could not read the reviewed Void Splitter print project");
            // Loading has finished. All remaining validation and the scene commit run on the GUI thread.
            auto config=wxGetApp().preset_bundle->full_config_secure();
            const auto active=config.option<ConfigOptionStrings>("filament_colour");
            if(!active)throw std::runtime_error("The project has no active filament colors");
            const auto mapping=color_map(result["colors"].get<std::vector<std::string>>(),active->values);
            const auto* declared=returned_config.option<ConfigOptionStrings>("filament_colour");
            if(!declared || declared->values.size()!=mapping.size())throw std::runtime_error("Kit filament metadata disagrees with the manifest");
            for(size_t i=0;i<mapping.size();++i)if(rgb(declared->values[i])!=rgb(result["colors"][i].get<std::string>()))
                throw std::runtime_error("Kit filament order disagrees with the manifest");
            const int plate_count=int(plates.size());
            auto placements=validate_kit(kit,plate_count,config,mapping);
            const auto& original = *source_snapshot.objects.front();
            std::vector<int> indices;
            if (result.contains("source_volumes")) {
                const auto& provenance = result.at("source_volumes");
                if (!provenance.is_array() || provenance.size() != placements.size())
                    throw std::runtime_error("The returned source-volume map has the wrong length");
                for (const auto& entry : provenance) {
                    if (entry.is_null()) indices.push_back(-1);
                    else if (entry.is_number_unsigned() && entry.get<uint64_t>() < original.volumes.size())
                        indices.push_back(entry.get<int>());
                    else throw std::runtime_error("The returned source-volume index is invalid");
                }
            } else if (original.volumes.size() == 1) {
                indices.assign(placements.size(), 0);
            }
            set_source_volumes(placements, original, indices);
            std::vector<std::string> names;
            for(int i=0;i<plate_count;++i)names.push_back(plates[i] && !plates[i]->plate_name.empty()?plates[i]->plate_name:"Void Splitter "+std::to_string(i+1));
            unchanged(config);
            plater->apply_void_splitter_kit(kit,placements,names,mapping,object_id,instance_id);
        } catch(...) {release();throw;}
        release();outcome="applied";message="Void Splitter kit returned to this project. Undo restores the original.";
        notify(message,false,assembly.parent_path()==assembly_map.parent_path()?assembly.parent_path():root);
    }
    void poll() {
        if(!busy) {
            if(outcome=="error"){timer.Stop();return;}
            if(process_id>0 && wxProcess::Exists(process_id))return;
            boost::system::error_code ec;
            fs::remove(root/"input.3mf",ec);fs::remove(root/"request.json",ec);
            source_snapshot=Model();timer.Stop();return;
        }
        try {
            const auto path=root/"result.json";
            if(fs::exists(path)) {
                if(fs::is_symlink(fs::symlink_status(path)) || fs::file_size(path)>65536)throw std::runtime_error("Invalid Void Splitter result manifest");
                boost::filesystem::ifstream stream(path,std::ios::binary);
                json result=json::parse(stream,nullptr,false);
                if(result.is_discarded()) {
                    // The worker may still be writing result.json; give it a few seconds before giving up.
                    const auto now=std::chrono::steady_clock::now();
                    if(!result_seen){result_seen=true;result_first_seen=now;}
                    if(now-result_first_seen<std::chrono::seconds(5))return;
                    throw std::runtime_error("Invalid Void Splitter result manifest");
                }
                if(!result.is_object() || result.value("protocol",0)!=1)throw std::runtime_error("Unsupported Void Splitter result protocol");
                const auto state=result.value("status",std::string());
                if(state=="cancelled"){outcome="cancelled";message="Void Splitter cancelled. The original is unchanged.";notify(message);}
                else if(state=="ready")complete(result);
                else if(state=="error")throw std::runtime_error(result.value("message",std::string("The split review failed")).substr(0,512));
                else throw std::runtime_error("Void Splitter did not return a reviewed kit");
                busy=false;close_panel();return;
            }
            if(!wxProcess::Exists(process_id) && ++exit_ticks>6) {
                outcome="cancelled";message="Void Splitter closed without returning a kit. The original is unchanged.";busy=false;close_panel();notify(message);
            }
        } catch(const std::exception& e) {
            message=std::string("Void Splitter: ")+e.what()+". Review files: "+into_u8(from_path(root));
            outcome="error";busy=false;close_panel();timer.Stop();notify(message,true);
        }
    }
};
// Lives for the GUI session. Only one outstanding replacement is allowed.
Job* job=nullptr;
// Removes the job directory unless it has been disarmed (used while begin() is still setting a job up).
struct JobDirGuard {
    fs::path dir;
    bool armed=true;
    explicit JobDirGuard(fs::path directory):dir(std::move(directory)){}
    JobDirGuard(const JobDirGuard&)=delete;
    JobDirGuard& operator=(const JobDirGuard&)=delete;
    ~JobDirGuard(){
        if(!armed)return;
        try{boost::system::error_code ec;fs::remove_all(dir,ec);}catch(...){}
    }
};
// True while the Splitter job of this process still needs its folder.
bool splitter_job_active() {
    return job && (job->busy || (job->outcome!="error" && wxProcess::Exists(job->process_id)));
}
void sweep_stale_folder(const fs::path& base,const std::vector<fs::path>& skip) {
    try {
        boost::system::error_code ec;
        const std::time_t cutoff=std::time(nullptr)-std::time_t(24*60*60);
        fs::directory_iterator it(base,ec),end;
        while(!ec && it!=end) {
            const fs::path entry=it->path();
            boost::system::error_code item_ec;
            if(std::find(skip.begin(),skip.end(),entry)!=skip.end()){it.increment(ec);continue;} // a job of this process is using it
            if(fs::is_directory(entry,item_ec) && !item_ec && !fs::is_symlink(fs::symlink_status(entry,item_ec))) {
                const std::time_t modified=fs::last_write_time(entry,item_ec);
                if(!item_ec && modified<cutoff)fs::remove_all(entry,item_ec);
            }
            it.increment(ec);
        }
    } catch(...) {}
}
// Deletes job folders older than 24 hours (once per process). Never throws.
void sweep_stale_jobs_once(const std::vector<fs::path>& skip) {
    static bool done=false;
    if(done)return;
    done=true;
    try {
        const fs::path base(data_dir());
        sweep_stale_folder(base/"void_care_jobs",skip);
        sweep_stale_folder(base/"void_splitter_jobs",skip);
    } catch(...) {}
}
}
bool available(Plater& plater,int object,int instance) {
    if(job && (job->busy || (job->outcome!="error" && wxProcess::Exists(job->process_id))))return false;
    try{selection(plater,object,instance);return true;}catch(...){return false;}
}
void begin(Plater& plater,int object,int instance) {
    if(job && (job->busy || (job->outcome!="error" && wxProcess::Exists(job->process_id))))
        throw std::runtime_error("Finish the current Void Splitter review and let its window close first");
    sweep_stale_jobs_once(splitter_job_active()?std::vector<fs::path>{job->root}:std::vector<fs::path>{});
    if(job)job->poll();
    plater.exit_gizmo();
    const auto selected=selection(plater,object,instance);
    if(object>=0 && instance>=0)plater.canvas3D()->get_selection().add_instance(unsigned(object),unsigned(instance),true);
    const fs::path exe=into_path(wxStandardPaths::Get().GetExecutablePath()).parent_path()/"VoidSplitter"/"Void Splitter.exe";
    if(!fs::is_regular_file(exe))throw std::runtime_error("The Void Splitter component is missing from this Void Slicer installation");
    auto config=wxGetApp().preset_bundle->full_config_secure();
    const auto* colors=config.option<ConfigOptionStrings>("filament_colour");
    if(!colors || colors->values.empty())throw std::runtime_error("The project has no filament colors");
    for(const auto& color:colors->values)rgb(color);
    auto next=std::make_unique<Job>();next->plater=&plater;next->model_id=plater.model().id();
    auto* original=plater.model().objects[selected.first];
    next->object_id=original->id();next->instance_id=original->instances[selected.second]->id();
    for (const auto* volume : original->volumes) next->source_volume_ids.push_back(volume->id());
    next->snapshot_instance=selected.second;next->source_snapshot.add_object(*original)->config.assign_config(original->config.get());
    next->root=fs::path(data_dir())/"void_splitter_jobs"/boost::uuids::to_string(boost::uuids::random_generator()());
    fs::create_directories(next->root);
    JobDirGuard directory_guard(next->root); // removes the folder if anything below throws
    Model input;auto* object_copy=input.add_object(*original);
    for(size_t i=object_copy->instances.size();i-->0;)if(int(i)!=selected.second)object_copy->delete_instance(i);
    const int plate=plater.get_partplate_list().find_instance_belongs(selected.first,selected.second);
    if(plate<0)throw std::runtime_error("The selected instance must be on a printable plate");
    object_copy->instances[0]->set_offset(object_copy->instances[0]->get_offset()-plater.get_partplate_list().get_plate(plate)->get_origin());
    std::set<std::pair<int,int>> members{{0,0}};PlateData plate_data(0,members,false);
    StoreParams parameters;parameters.path=into_u8(from_path(next->root/"input.3mf"));parameters.model=&input;parameters.config=&config;
    parameters.plate_data_list={&plate_data};parameters.strategy=SaveStrategy::Silence|SaveStrategy::SplitModel|SaveStrategy::SkipAuxiliary;
    if(!store_bbs_3mf(parameters))throw std::runtime_error("Could not export the selected model for Void Splitter");
    if(!bbl_calc_md5(parameters.path,next->input_digest))throw std::runtime_error("Could not verify the selected model export");
    json request={{"protocol",1},{"source_object_id",next->object_id.id},{"source_instance_id",next->instance_id.id},{"colors",colors->values}};
    request["source_volumes"] = json::array();
    for (size_t i = 0; i < original->volumes.size(); ++i) {
        const ModelVolume& volume = *original->volumes[i];
        request["source_volumes"].push_back({{"index", i}, {"name", volume.name}, {"extruder", std::max(1, volume.extruder_id())}});
    }
    next->profile_snapshot = std::move(config);
    boost::filesystem::ofstream(next->root/"request.json")<<request.dump(2);
    auto* panel = new wxPanel(&plater, wxID_ANY);
    next->review_panel = panel;
    panel->SetBackgroundColour(wxColour(24, 21, 31));
    plater.add_dock_pane(panel, "void_splitter_review", _L("Void Splitter"), "right", wxSize(920, 740), [owner=next.get()] {
        owner->review_panel = nullptr;
        owner->busy = false;
        owner->outcome = "cancelled";
        owner->message = "Split review closed.";
    });
    const auto handle = reinterpret_cast<std::uintptr_t>(panel->GetHandle());
    const wxString arguments="\""+from_path(exe)+"\" --platecycler-job \""+from_path(next->root)+"\" --parent-hwnd "+
        wxString::Format("%llu", static_cast<unsigned long long>(handle));
    next->process_id=wxExecute(arguments,wxEXEC_ASYNC);
    if(next->process_id<=0) {
        next->close_panel();
        throw std::runtime_error("Could not open the split review");
    }
    directory_guard.armed=false;
    if(job)delete job;job=next.release();job->busy=true;job->message="Review the split, then choose Return to Void Slicer.";
    job->timer.Start(500);notify(job->message);
}
json status() {
    return job?json{{"busy",job->busy},{"state",job->outcome},{"job",into_u8(from_path(job->root))},{"message",job->message}}:
        json{{"busy",false},{"message","No Void Splitter job"}};
}
} } }

namespace Slic3r { namespace GUI { namespace void_splitter {
namespace {

bool care_selection(Plater& plater)
{
    const auto& selection = plater.get_selection();
    return plater.printer_technology() == ptFFF && !plater.is_background_process_slicing() &&
        !plater.is_loading_project() && (selection.is_single_full_instance() || selection.is_single_full_object()) &&
        selection.get_object_idx() >= 0 && selection.get_instance_idx() >= 0;
}

int pla_slot(const DynamicPrintConfig& config)
{
    if (const auto* types = config.option<ConfigOptionStrings>("filament_type")) {
        const auto match = std::find_if(types->values.begin(), types->values.end(), [](const std::string& type) {
            return type == "PLA" || type.rfind("PLA-", 0) == 0;
        });
        if (match != types->values.end()) return int(match - types->values.begin()) + 1;
    }
    throw std::runtime_error("Add a PLA filament to the active project before creating the cradle.");
}

// A hung VoidCare.exe is stopped after this long.
constexpr std::chrono::minutes care_timeout{10};

// Exit status of the worker, shared with the wxProcess that receives it.
struct CareExit {
    std::atomic<bool> done{false};
    std::atomic<int> code{-1};
};

// Receives the worker's exit code. It owns itself: wxWidgets does not delete a handler passed to wxExecute.
class CareProcess : public wxProcess {
public:
    explicit CareProcess(std::shared_ptr<CareExit> state) : m_state(std::move(state)) {}
    void OnTerminate(int, int status) override
    {
        m_state->code = status;
        m_state->done = true;
        delete this;
    }
private:
    std::shared_ptr<CareExit> m_state;
};

// Folder of the cradle job that is still running, so a normal application exit can remove it.
// Intentionally leaked and touched with plain filesystem calls only (no wx) during process teardown.
fs::path* care_pending_directory = nullptr;
void care_exit_cleanup()
{
    try {
        if (care_pending_directory && !care_pending_directory->empty()) {
            boost::system::error_code ec;
            fs::remove_all(*care_pending_directory, ec);
        }
    } catch (...) {}
}
void care_track(const fs::path& directory)
{
    static bool registered = false;
    if (!care_pending_directory) care_pending_directory = new fs::path();
    *care_pending_directory = directory;
    if (!registered) { registered = true; std::atexit(care_exit_cleanup); }
}
void care_untrack()
{
    if (care_pending_directory) care_pending_directory->clear();
}

class CareJob : public wxEvtHandler {
public:
    wxTimer timer{this};
    wxWeakRef<Plater> plater;
    ObjectID model_id, object_id, instance_id;
    Model snapshot;
    std::vector<ObjectID> volume_ids;
    fs::path directory;
    long process = 0;
    bool busy = true;
    std::shared_ptr<CareExit> exit_state = std::make_shared<CareExit>();
    std::chrono::steady_clock::time_point started = std::chrono::steady_clock::now();
    int exit_ticks = 0;

    CareJob() { Bind(wxEVT_TIMER, [this](wxTimerEvent&) { poll(); }, timer.GetId()); }

    void clear_files() const
    {
        boost::system::error_code ec;
        for (const char* name : {"source.stl", "cradle.stl", "cradle.stl.part", "result.json", "settings.json"})
            fs::remove(directory / name, ec);
        fs::remove(directory, ec);
    }

    int exit_code() const { return exit_state->done ? exit_state->code.load() : -1; }

    void apply() {
        if (!plater || model_id != plater->model().id() || plater->is_loading_project() ||
            plater->is_background_process_slicing() || plater->printer_technology() != ptFFF)
            throw std::runtime_error("The project changed while the cradle was generating. Select the model and try again.");
        const auto [object_index, instance_index] = find_source(plater->model(), object_id, instance_id);
        const auto& source = *plater->model().objects[object_index];
        const auto& saved = *snapshot.objects.front();
        bool same = source.instances[instance_index]->get_matrix().isApprox(saved.instances.front()->get_matrix()) &&
                    source.volumes.size() == saved.volumes.size();
        for (size_t i = 0; same && i < source.volumes.size(); ++i)
            same = source.volumes[i]->id() == volume_ids[i] &&
                &source.volumes[i]->mesh() == &saved.volumes[i]->mesh() &&
                source.volumes[i]->get_matrix().isApprox(saved.volumes[i]->get_matrix()) &&
                source.volumes[i]->type() == saved.volumes[i]->type();
        if (!same) throw std::runtime_error("The selected model changed. Generate a fresh cradle.");

        // Read and judge the report first, so nothing is applied for a failed or unreadable run.
        const auto result_path = directory / "result.json";
        bool report_present = false;
        std::string report_text;
        {
            boost::system::error_code ec;
            if (fs::is_regular_file(result_path, ec) && !ec && !fs::is_symlink(fs::symlink_status(result_path, ec))) {
                const auto size = fs::file_size(result_path, ec);
                report_present = true;
                if (!ec && size <= 65536) {
                    boost::filesystem::ifstream stream(result_path, std::ios::binary);
                    report_text.assign(std::istreambuf_iterator<char>(stream), std::istreambuf_iterator<char>());
                } else {
                    report_text = "report too large"; // not JSON: reported as unreadable
                }
            }
        }
        const CareReport report = parse_care_report(report_text, report_present, exit_code());
        if (!report.ok) throw std::runtime_error(report.message);

        const auto config = wxGetApp().preset_bundle->full_config_secure();
        const int pla = pla_slot(config);
        const auto* bed = config.option<ConfigOptionPoints>("printable_area");
        if (!bed || bed->values.empty()) throw std::runtime_error("The active printer has no printable area.");
        Vec2d lo = bed->values.front(), hi = lo;
        for (const auto& point : bed->values) { lo = lo.cwiseMin(point); hi = hi.cwiseMax(point); }
        Model kit;
        const auto path = directory / "cradle.stl";
        const std::string name = source.name + " - Cradle";
        if (!fs::is_regular_file(path) || fs::is_symlink(fs::symlink_status(path)) ||
            !load_stl(into_u8(from_path(path)).c_str(), &kit, name.c_str()) || kit.objects.size() != 1)
            throw std::runtime_error("Void Care did not return a usable cradle mesh.");
        auto* cradle = kit.objects.front();
        cradle->input_file.clear();
        if (cradle->instances.empty()) cradle->add_instance();
        const auto box = cradle->instance_bounding_box(0);
        const Vec3d box_center = box.center();
        const Vec3d base_offset = cradle->instances.front()->get_offset();
        const Vec2d cradle_size((box.max - box.min).x(), (box.max - box.min).y());
        const Vec2d bed_size = hi - lo;
        const auto does_not_fit = [&]() {
            char text[200];
            std::snprintf(text, sizeof(text),
                "The cradle does not fit on this printer's usable bed area (cradle %.1f x %.1f mm, bed %.1f x %.1f mm).",
                cradle_size.x(), cradle_size.y(), bed_size.x(), bed_size.y());
            return std::runtime_error(text);
        };
        if (cradle_size.x() > bed_size.x() + 1e-5 || cradle_size.y() > bed_size.y() + 1e-5) throw does_not_fit();
        cradle->volumes.front()->config.set_key_value("extruder", new ConfigOptionInt(1));
        const std::vector<int> mapping{pla};
        std::vector<KitPlacement> placements;
        // The bed centre is tried first; if it touches a bed exclusion zone, walk a coarse grid across the bed.
        const auto position = find_cradle_position(lo, hi, cradle_size, [&](const Vec2d& center) {
            const Vec2d xy(center.x() - box_center.x(), center.y() - box_center.y());
            cradle->instances.front()->set_offset(base_offset + Vec3d(xy.x(), xy.y(), -box.min.z()));
            try {
                placements = validate_kit(kit, 1, config, mapping);
                return true;
            } catch (const std::exception& error) {
                if (std::string(error.what()).find("bed exclusion") != std::string::npos) return false;
                throw std::runtime_error(cradle_error_text(error.what()));
            }
        });
        if (!position) throw does_not_fit();
        plater->apply_void_splitter_kit(kit, placements, {"Void Care - " + source.name}, mapping,
                                        object_id, instance_id, true);
        notify(report.message);
    }

    void poll() {
        if (wxProcess::Exists(process)) {
            if (std::chrono::steady_clock::now() - started < care_timeout) return;
            timer.Stop();
            busy = false;
            care_untrack();
            wxProcess::Kill(int(process), wxSIGKILL, wxKILL_CHILDREN);
            BOOST_LOG_TRIVIAL(error) << "Void Care: worker did not finish within 10 minutes and was stopped; job folder "
                                     << into_u8(from_path(directory));
            notify("Void Care took longer than 10 minutes and was stopped. Try again, or try a smaller model.", true);
            clear_files();
            return;
        }
        // The exit code arrives separately from the process disappearing; wait briefly for it only when
        // there is no report to read.
        boost::system::error_code exists_ec;
        if (!fs::exists(directory / "result.json", exists_ec) && !exit_state->done && ++exit_ticks < 5) return;
        timer.Stop();
        busy = false;
        care_untrack();
        bool succeeded = false;
        try { apply(); succeeded = true; }
        catch (const std::exception& error) {
            BOOST_LOG_TRIVIAL(error) << "Void Care: " << error.what() << " (job folder kept at "
                                     << into_u8(from_path(directory)) << ")";
            notify(std::string("Void Care: ") + error.what(), true);
        }
        catch (...) {
            BOOST_LOG_TRIVIAL(error) << "Void Care: unexpected error (job folder kept at " << into_u8(from_path(directory)) << ")";
            notify("Void Care: the cradle could not be added to the project.", true);
        }
        if (succeeded) clear_files();
    }
};

// ---- "Create Cradle with Options" dialog ----
namespace {
const char* const care_styles[] = {"auto", "flat", "block", "tall", "long", "organic"};
const char* const care_orientations[] = {"auto", "as-is", "front", "side"};

std::string care_number_text(double value)
{
    char buffer[32];
    std::snprintf(buffer, sizeof buffer, "%g", value);
    return buffer;
}
double care_stored_number(AppConfig& config, const char* key, double fallback)
{
    const std::string text = config.get("void_care", key);
    char* end = nullptr;
    const double value = std::strtod(text.c_str(), &end);
    return (!text.empty() && end && *end == 0 && std::isfinite(value)) ? value : fallback;
}
std::string care_stored_choice(AppConfig& config, const char* key, const char* const* names, size_t count, const char* fallback)
{
    const std::string text = config.get("void_care", key);
    return std::find(names, names + count, text) != names + count ? text : std::string(fallback);
}
// Last used values; anything missing or out of range falls back to the defaults.
CradleOptions care_load_options(AppConfig& config)
{
    CradleOptions o;
    o.style = care_stored_choice(config, "style", care_styles, 6, "auto");
    o.orientation = care_stored_choice(config, "orientation", care_orientations, 4, "auto");
    o.clearance_mm = care_stored_number(config, "clearance_mm", o.clearance_mm);
    o.shell_mm = care_stored_number(config, "shell_mm", o.shell_mm);
    o.finger_scoop_mm = care_stored_number(config, "finger_scoop_mm", o.finger_scoop_mm);
    o.depth_mm = care_stored_number(config, "depth_mm", o.depth_mm);
    return validate_cradle_options(o).empty() ? o : CradleOptions{};
}
void care_store_options(AppConfig& config, const CradleOptions& o)
{
    config.set("void_care", "style", o.style);
    config.set("void_care", "orientation", o.orientation);
    config.set("void_care", "clearance_mm", care_number_text(o.clearance_mm));
    config.set("void_care", "shell_mm", care_number_text(o.shell_mm));
    config.set("void_care", "finger_scoop_mm", care_number_text(o.finger_scoop_mm));
    config.set("void_care", "depth_mm", care_number_text(o.depth_mm));
}
double care_nozzle(const DynamicPrintConfig& config)
{
    const auto* nozzles = config.option<ConfigOptionFloats>("nozzle_diameter");
    return (nozzles && !nozzles->values.empty() && std::isfinite(nozzles->values.front()) && nozzles->values.front() > 0) ?
        nozzles->values.front() : 0.4;
}

class CradleOptionsDialog : public DPIDialog {
public:
    CradleOptionsDialog(wxWindow* parent, const CradleOptions& start, double nozzle)
        : DPIDialog(parent, wxID_ANY, _L("Create Cradle with Options"), wxDefaultPosition, wxDefaultSize, wxCAPTION | wxCLOSE_BOX)
        , m_nozzle(nozzle)
    {
        SetBackgroundColour(*wxWHITE);
        SetFont(Label::Body_14);
        auto* column = new wxBoxSizer(wxVERTICAL);
        auto* grid = new wxFlexGridSizer(2, FromDIP(8), FromDIP(16));
        const auto add_choice = [&](const wxString& label, std::initializer_list<const char*> names) {
            auto* combo = new ComboBox(this, wxID_ANY, wxEmptyString, wxDefaultPosition, wxSize(FromDIP(200), -1), 0, nullptr, wxCB_READONLY);
            for (const char* name : names) combo->Append(_L(name));
            grid->Add(new wxStaticText(this, wxID_ANY, label), 0, wxALIGN_CENTER_VERTICAL);
            grid->Add(combo, 0, wxEXPAND);
            return combo;
        };
        const auto add_number = [&](const wxString& label) {
            auto* input = new ::TextInput(this, wxEmptyString, "", "", wxDefaultPosition, wxSize(FromDIP(200), -1), wxTE_PROCESS_ENTER);
            grid->Add(new wxStaticText(this, wxID_ANY, label), 0, wxALIGN_CENTER_VERTICAL);
            grid->Add(input, 0, wxEXPAND);
            return input;
        };
        m_style = add_choice(_L("Style"), {"Auto", "Flat", "Block", "Tall", "Long", "Organic"});
        m_orientation = add_choice(_L("Orientation"), {"Auto", "As placed", "Front up", "Side up"});
        m_clearance = add_number(_L("Clearance (mm, 0.45 to 4)"));
        m_wall = add_number(_L("Wall (mm, 1.2 to 4)"));
        m_scoop = add_number(_L("Finger scoop (mm, 16 to 44)"));
        m_depth = add_number(_L("Rim depth (mm, 0 = automatic, else 1 to 40)"));
        column->Add(grid, 0, wxEXPAND | wxALL, FromDIP(12));

        auto* buttons = new DialogButtons(this, {"Reset to defaults", "Create Cradle", "Cancel"}, "Create Cradle", 1);
        buttons->GetButtonFromIndex(0)->Bind(wxEVT_BUTTON, [this](wxCommandEvent&) { show(CradleOptions{}); });
        buttons->GetButtonFromIndex(1)->Bind(wxEVT_BUTTON, [this](wxCommandEvent&) { accept(); });
        buttons->GetButtonFromIndex(2)->Bind(wxEVT_BUTTON, [this](wxCommandEvent&) { EndModal(wxID_CANCEL); });
        column->Add(buttons, 0, wxEXPAND);
        SetSizerAndFit(column);
        Layout();
        show(start);
        wxGetApp().UpdateDlgDarkUI(this);
    }

    CradleOptions result;

private:
    double m_nozzle;
    ComboBox *m_style, *m_orientation;
    ::TextInput *m_clearance, *m_wall, *m_scoop, *m_depth;

    void on_dpi_changed(const wxRect&) override {}

    // A wall left at the default is shown as the value that will be used for this printer's nozzle.
    void show(const CradleOptions& o)
    {
        m_style->SetSelection(int(std::find(care_styles, care_styles + 6, o.style) - care_styles) % 6);
        m_orientation->SetSelection(int(std::find(care_orientations, care_orientations + 4, o.orientation) - care_orientations) % 4);
        m_clearance->GetTextCtrl()->SetValue(care_number_text(o.clearance_mm));
        m_wall->GetTextCtrl()->SetValue(care_number_text(
            std::abs(o.shell_mm - cradle_default_shell_mm) < 1e-9 ? cradle_shell_for_nozzle(m_nozzle) : o.shell_mm));
        m_scoop->GetTextCtrl()->SetValue(care_number_text(o.finger_scoop_mm));
        m_depth->GetTextCtrl()->SetValue(care_number_text(o.depth_mm));
    }

    static bool read(::TextInput* input, double& value)
    {
        std::string text = into_u8(input->GetTextCtrl()->GetValue());
        std::replace(text.begin(), text.end(), ',', '.');
        char* end = nullptr;
        value = std::strtod(text.c_str(), &end);
        return !text.empty() && end && *end == 0 && std::isfinite(value);
    }

    void accept()
    {
        CradleOptions o;
        o.style = care_styles[std::max(0, m_style->GetSelection())];
        o.orientation = care_orientations[std::max(0, m_orientation->GetSelection())];
        const struct { ::TextInput* input; double* value; const char* name; } fields[] = {
            {m_clearance, &o.clearance_mm, "Clearance"}, {m_wall, &o.shell_mm, "Wall"},
            {m_scoop, &o.finger_scoop_mm, "Finger scoop"}, {m_depth, &o.depth_mm, "Rim depth"}};
        for (const auto& field : fields)
            if (!read(field.input, *field.value)) {
                show_error(this, from_u8(std::string(field.name) + " must be a number."));
                return;
            }
        // The wall shown for this nozzle counts as "left at the default".
        if (std::abs(o.shell_mm - cradle_shell_for_nozzle(m_nozzle)) < 1e-9) o.shell_mm = cradle_default_shell_mm;
        const std::string problem = validate_cradle_options(o);
        if (!problem.empty()) { show_error(this, from_u8(problem)); return; }
        result = o;
        EndModal(wxID_OK);
    }
};
}

// Leaked on purpose, like the Splitter job: a static unique_ptr would destroy a live wxTimer during process exit.
CareJob* care_job = nullptr;
}

bool care_available(Plater& plater)
{
    return (!care_job || !care_job->busy) && care_selection(plater);
}

void begin_care(Plater& plater, bool with_options)
{
    {
        std::vector<fs::path> skip;
        if (splitter_job_active()) skip.push_back(job->root);
        if (care_job && care_job->busy) skip.push_back(care_job->directory);
        sweep_stale_jobs_once(skip);
    }
    if (!care_available(plater)) throw std::runtime_error("Select a complete model and finish the active slice or cradle job.");
    const auto printer_config = wxGetApp().preset_bundle->full_config_secure();
    pla_slot(printer_config);
    const double nozzle = care_nozzle(printer_config);
    CradleSettings settings = make_cradle_settings(CradleOptions{}, nozzle, false);
    if (with_options) {
        AppConfig& app_config = *wxGetApp().app_config;
        CradleOptionsDialog dialog(&plater, care_load_options(app_config), nozzle);
        if (dialog.ShowModal() != wxID_OK) return;
        care_store_options(app_config, dialog.result); // only on OK
        settings = make_cradle_settings(dialog.result, nozzle, true);
    }
    if (!settings.ok) throw std::runtime_error(settings.error);
    if (!care_available(plater)) throw std::runtime_error("The selection changed. Select the model and try again.");
    const auto exe_dir = into_path(wxStandardPaths::Get().GetExecutablePath()).parent_path();
    const auto executable = exe_dir / "VoidCare" / "VoidCare.exe";
    if (!fs::is_regular_file(executable))
        throw std::runtime_error("Void Care is missing from the application folder. Reinstall Void Slicer.");
    const auto& selection = plater.get_selection();
    const int index = selection.get_object_idx(), instance = selection.get_instance_idx();
    auto& objects = plater.model().objects;
    if (index >= int(objects.size()) || instance >= int(objects[index]->instances.size()))
        throw std::runtime_error("The selected model was moved. Select it again.");
    const auto& source = *objects[index];
    auto mesh = source.raw_mesh();
    mesh.transform(source.instances[instance]->get_matrix(), true);
    if (mesh.empty()) throw std::runtime_error("The selected object has no solid model-part mesh.");
    auto next = std::make_unique<CareJob>();
    next->plater = &plater;
    next->model_id = plater.model().id();
    next->object_id = source.id();
    next->instance_id = source.instances[instance]->id();
    for (const auto* volume : source.volumes)
        next->volume_ids.push_back(volume->id());
    auto* saved = next->snapshot.add_object(source);
    for (size_t i = saved->instances.size(); i-- > 0;)
        if (int(i) != instance) saved->delete_instance(i);
    next->directory = fs::path(data_dir()) / "void_care_jobs" /
        boost::uuids::to_string(boost::uuids::random_generator()());
    fs::create_directories(next->directory);
    try {
        const auto input = next->directory / "source.stl";
        if (!store_stl(into_u8(from_path(input)).c_str(), &mesh, true))
            throw std::runtime_error("Could not export the selected mesh.");
        const auto settings_path = next->directory / "settings.json";
        {
            boost::filesystem::ofstream stream(settings_path, std::ios::binary);
            stream << settings.json;
            if (!stream.good()) throw std::runtime_error("Could not write the Void Care settings.");
        }
        const auto settings_arg = from_path(settings_path).ToStdWstring();
        const auto exe_arg = from_path(executable).ToStdWstring();
        const auto input_arg = from_path(input).ToStdWstring();
        const auto output_arg = from_path(next->directory / "cradle.stl").ToStdWstring();
        const auto report_arg = from_path(next->directory / "result.json").ToStdWstring();
        const wchar_t* argv[] = {exe_arg.c_str(), L"--make-cradle", input_arg.c_str(),
                                 output_arg.c_str(), L"--settings", settings_arg.c_str(),
                                 L"--report", report_arg.c_str(), nullptr};
        auto* handler = new CareProcess(next->exit_state);
        next->process = wxExecute(argv, wxEXEC_ASYNC, handler);
        if (next->process <= 0) {
            delete handler;
            throw std::runtime_error("Could not start Void Care.");
        }
        next->started = std::chrono::steady_clock::now();
    } catch (...) {
        next->clear_files();
        throw;
    }
    if (care_job) delete care_job; // the previous job is finished and its timer stopped
    care_job = next.release();
    care_track(care_job->directory);
    care_job->timer.Start(400);
    BOOST_LOG_TRIVIAL(info) << "Void Care: worker started for " << source.name;
    notify("Void Care is generating the packaging cradle...");
}
} } }
