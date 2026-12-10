#pragma once

#include "libslic3r/Utils.hpp"
#include <boost/filesystem.hpp>
#include <boost/filesystem/fstream.hpp>
#include <boost/interprocess/sync/file_lock.hpp>
#include <boost/nowide/fstream.hpp>
#include <boost/nowide/cstdio.hpp>
#include <boost/uuid/detail/sha1.hpp>
#include <boost/uuid/random_generator.hpp>
#include <boost/uuid/uuid_io.hpp>
#include <nlohmann/json.hpp>
#include <cstdio>
#include <iomanip>
#include <memory>
#include <map>
#include <mutex>
#include <sstream>
#include <stdexcept>
#include <string>
#ifdef _WIN32
#include <io.h>
#else
#include <unistd.h>
#endif

namespace Slic3r { namespace GUI {

// The native NetworkAgent can report an ambiguous start failure. A persistent
// intent plus an OS-owned per-target lock must survive plugin unload and process
// exit, and a failed local start must never fall back to another start command.
class PlateCyclerStartGuard {
    using json = nlohmann::json;
    boost::filesystem::path m_path;
    std::unique_ptr<boost::interprocess::file_lock> m_lock;
    std::shared_ptr<std::mutex> m_target_mutex;
    std::unique_lock<std::mutex> m_process_lock;
    json m_document;
    std::string m_job;
    bool m_attempted{false};

    static json read(const boost::filesystem::path& path) {
        if (!boost::filesystem::exists(path)) return {{"attempts",json::array()}};
        boost::nowide::ifstream input(path.string(),std::ios::binary);
        if (!input) throw std::runtime_error("Could not read the PlateCycler delivery record");
        json result; input >> result;
        if (!result.is_object() || !result.contains("attempts") || !result["attempts"].is_array())
            throw std::runtime_error("The PlateCycler delivery record is invalid");
        return result;
    }
    static void write(const boost::filesystem::path& path, const json& document) {
        boost::filesystem::create_directories(path.parent_path());
        const std::string temporary=path.string()+".writing";
        std::FILE* file=boost::nowide::fopen(temporary.c_str(),"wb");
        if (!file) throw std::runtime_error("Could not save the PlateCycler delivery record");
        const std::string data=document.dump();
        bool ok=std::fwrite(data.data(),1,data.size(),file)==data.size() && std::fflush(file)==0;
#ifdef _WIN32
        if (ok) ok=::_commit(::_fileno(file))==0;
#else
        if (ok) ok=::fsync(::fileno(file))==0;
#endif
        if (std::fclose(file)!=0) ok=false;
        if (!ok || Slic3r::rename_file(temporary,path.string()))
            throw std::runtime_error("Could not commit the PlateCycler delivery record");
    }
    void state(const std::string& value) {
        for (auto& attempt:m_document["attempts"])
            if (attempt.value("id",std::string())==m_job) attempt["state"]=value;
        write(m_path,m_document);
    }
public:
    static bool printer_stopped(const std::string& status) {
        return status == "IDLE" || status == "FINISH" || status == "FAILED";
    }
    static bool printer_ready_for_new_start(const std::string& status, bool connected,
                                            bool info_ready, long long report_age_ms) {
        return connected && info_ready && report_age_ms >= 0 && report_age_ms < 15000 && printer_stopped(status);
    }
    static std::string target_key(const std::string& target) {
        boost::uuids::detail::sha1 hash;hash.process_bytes(target.data(),target.size());
        unsigned int words[5];hash.get_digest(words);
        std::ostringstream text;text << std::hex << std::setfill('0');
        for (auto word:words) text << std::setw(8) << word;
        return text.str();
    }
    static std::string unknown_snapshot(const boost::filesystem::path& storage,const std::string& target) {
        const json document=read(storage/"native-deliveries"/(target_key(target)+".json"));
        json unknown=json::array();
        for (const auto& attempt:document["attempts"])
            if (attempt.value("state",std::string())=="UNKNOWN") unknown.push_back(attempt.value("id",std::string()));
        return unknown.empty() ? std::string() : unknown.dump();
    }
    PlateCyclerStartGuard(const boost::filesystem::path& storage,const std::string& target,
                         const std::string& new_start_snapshot={},bool printer_ready=false) {
        const std::string key=target_key(target);
        static std::mutex registry_lock;
        static std::map<std::string,std::shared_ptr<std::mutex>> target_mutexes;
        {
            std::lock_guard<std::mutex> registry(registry_lock);
            auto& mutex=target_mutexes[key];
            if(!mutex)mutex=std::make_shared<std::mutex>();
            m_target_mutex=mutex;
        }
        m_process_lock=std::unique_lock<std::mutex>(*m_target_mutex,std::try_to_lock);
        if(!m_process_lock.owns_lock())throw std::runtime_error("Another PlateCycler batch is being sent to this printer");
        const auto lock_root=boost::filesystem::temp_directory_path()/"orca-platecycler-locks";
        boost::filesystem::create_directories(lock_root);
        const auto lock_file=lock_root/(key+".lock");
        // Path-based stream: wide on Windows, so a non-ASCII temp path (for example a Greek or
        // Cyrillic user name) opens the same file that is locked below.
        { boost::filesystem::ofstream create(lock_file,std::ios::app); if(!create)throw std::runtime_error("Could not open the PlateCycler printer lock"); }
#ifdef _WIN32
        // file_lock(const char*) opens through the ANSI API and fails for non-ASCII paths.
        // lock_file.c_str() is the native UTF-16 path here (same approach as InstanceLock.cpp).
        m_lock=std::make_unique<boost::interprocess::file_lock>(lock_file.c_str());
#else
        m_lock=std::make_unique<boost::interprocess::file_lock>(lock_file.string().c_str());
#endif
        if (!m_lock->try_lock()) throw std::runtime_error("Another PlateCycler batch is being sent to this printer");
        m_path=storage/"native-deliveries"/(key+".json");
        m_document=read(m_path);
        const std::string unknown=unknown_snapshot(storage,target);
        if (!unknown.empty()) {
            if (!printer_ready || new_start_snapshot!=unknown)
                throw std::runtime_error("Printer status or the previous PlateCycler attempt changed. Refresh the printer and try again.");
            for (auto& attempt:m_document["attempts"])
                if (attempt.value("state",std::string())=="UNKNOWN") attempt["state"]="RESOLVED";
        }
        m_job=boost::uuids::to_string(boost::uuids::random_generator()());
        m_document["attempts"].push_back({{"id",m_job},{"state","RESERVED"}});
        write(m_path,m_document);
    }
    ~PlateCyclerStartGuard() {
        if (!m_attempted) { try { state("CANCELLED"); } catch (...) {} }
        if(m_lock) { try { m_lock->unlock(); } catch (...) {} }
    }
    void attempting_start() { state("UNKNOWN");m_attempted=true; }
    void confirmed_start() { if(m_attempted)state("STARTED"); }
};
} } // namespace Slic3r::GUI
