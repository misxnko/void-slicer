#include <catch2/catch_test_macros.hpp>
#include "slic3r/GUI/Jobs/PlateCyclerStartGuard.hpp"
#include "test_utils.hpp"
#include "slic3r/GUI/Jobs/PrintJob.hpp"
#include <cstdlib>
#include <exception>
#include <memory>
#include <stdexcept>
#include <string>
using Slic3r::GUI::PlateCyclerStartGuard;

TEST_CASE("PlateCycler unconfirmed start survives object destruction", "[platecycler]") {
    ScopedTemporaryDir storage("platecycler-start");
    { PlateCyclerStartGuard guard(storage.path(),"A1-test"); guard.attempting_start(); }
    const auto snapshot=PlateCyclerStartGuard::unknown_snapshot(storage.path(),"A1-test");
    REQUIRE_FALSE(snapshot.empty());
    REQUIRE_THROWS(PlateCyclerStartGuard(storage.path(),"A1-test"));
    REQUIRE_THROWS(PlateCyclerStartGuard(storage.path(),"A1-test",snapshot,false));
    REQUIRE_THROWS(PlateCyclerStartGuard(storage.path(),"A1-test","stale",true));
    { PlateCyclerStartGuard guard(storage.path(),"A1-test",snapshot,true); guard.attempting_start(); guard.confirmed_start(); }
    REQUIRE(PlateCyclerStartGuard::unknown_snapshot(storage.path(),"A1-test").empty());
    boost::nowide::ifstream input((storage.path()/"native-deliveries"/(PlateCyclerStartGuard::target_key("A1-test")+".json")).string());
    nlohmann::json history; input >> history;
    REQUIRE(history["attempts"].size()==2);
    REQUIRE(history["attempts"][0]["state"]=="RESOLVED");
    REQUIRE(history["attempts"][1]["state"]=="STARTED");
}
TEST_CASE("PlateCycler printer lock excludes overlapping starts", "[platecycler]") {
    ScopedTemporaryDir storage("platecycler-lock");
    PlateCyclerStartGuard first(storage.path(),"A1-test");
    REQUIRE_THROWS(PlateCyclerStartGuard(storage.path(),"A1-test"));
    REQUIRE_NOTHROW(PlateCyclerStartGuard(storage.path(),"mini-test"));
}
TEST_CASE("PlateCycler printer lock works when the temp path is not ASCII", "[platecycler]") {
    // The lock file lives under the temp directory, so a Windows user name with Greek or
    // Cyrillic letters must not stop a print from starting. Escapes keep this source ASCII.
    const boost::filesystem::path original_tmp = boost::filesystem::temp_directory_path();
    ScopedTemporaryDir storage("platecycler-nonascii");
    const boost::filesystem::path unicode_tmp = storage.path() / L"\u0395\u03bb\u03bb\u03b7\u03bd\u03b9\u03ba\u03ac-\u0418\u043c\u044f";
    boost::filesystem::create_directories(unicode_tmp);
#ifdef _WIN32
    // temp_directory_path() reads TMP/TEMP; point both at the non-ASCII folder for this case.
    const std::wstring old_tmp = [] { const wchar_t* v = _wgetenv(L"TMP"); return std::wstring(v ? v : L""); }();
    const std::wstring old_temp = [] { const wchar_t* v = _wgetenv(L"TEMP"); return std::wstring(v ? v : L""); }();
    _wputenv_s(L"TMP", unicode_tmp.c_str());
    _wputenv_s(L"TEMP", unicode_tmp.c_str());
    struct Restore {
        std::wstring tmp, temp;
        ~Restore() { _wputenv_s(L"TMP", tmp.c_str()); _wputenv_s(L"TEMP", temp.c_str()); }
    } restore{old_tmp, old_temp};
    REQUIRE(boost::filesystem::temp_directory_path().wstring().find(L"\u0395") != std::wstring::npos);
#else
    (void) original_tmp;
#endif
    {
        PlateCyclerStartGuard first(storage.path(),"A1-nonascii");
        REQUIRE_THROWS(PlateCyclerStartGuard(storage.path(),"A1-nonascii"));
        REQUIRE_NOTHROW(PlateCyclerStartGuard(storage.path(),"mini-nonascii"));
    }
    REQUIRE_NOTHROW(PlateCyclerStartGuard(storage.path(),"A1-nonascii"));
}
TEST_CASE("PlateCycler cancellation before start does not block another batch", "[platecycler]") {
    ScopedTemporaryDir storage("platecycler-cancel");
    { PlateCyclerStartGuard guard(storage.path(),"A1-test"); }
    REQUIRE(PlateCyclerStartGuard::unknown_snapshot(storage.path(),"A1-test").empty());
    REQUIRE_NOTHROW(PlateCyclerStartGuard(storage.path(),"A1-test"));
}

TEST_CASE("PlateCycler explicit print checks live readiness without a checkbox", "[platecycler]") {
    REQUIRE(PlateCyclerStartGuard::printer_ready_for_new_start("FINISH",true,true,100));
    REQUIRE(PlateCyclerStartGuard::printer_ready_for_new_start("IDLE",true,true,0));
    REQUIRE(PlateCyclerStartGuard::printer_ready_for_new_start("FAILED",true,true,14999));
    REQUIRE_FALSE(PlateCyclerStartGuard::printer_ready_for_new_start("FINISH",false,true,100));
    REQUIRE_FALSE(PlateCyclerStartGuard::printer_ready_for_new_start("FINISH",true,false,100));
    REQUIRE_FALSE(PlateCyclerStartGuard::printer_ready_for_new_start("FINISH",true,true,15000));
    REQUIRE_FALSE(PlateCyclerStartGuard::printer_ready_for_new_start("FINISH",true,true,-1));
    REQUIRE_FALSE(PlateCyclerStartGuard::printer_ready_for_new_start("RUNNING",true,true,100));
    REQUIRE_FALSE(PlateCyclerStartGuard::printer_ready_for_new_start("PAUSE",true,true,100));
}
TEST_CASE("PlateCycler recovery accepts only known stopped printer states", "[platecycler]") {
    for (const auto* state : {"IDLE","FINISH","FAILED"})
        REQUIRE(PlateCyclerStartGuard::printer_stopped(state));
    for (const auto* state : {"","RUNNING","PAUSE","PREPARE","SLICING","UNKNOWN"})
        REQUIRE_FALSE(PlateCyclerStartGuard::printer_stopped(state));
}

namespace Slic3r { namespace GUI {
struct PrintJobTestAccess {
    static std::unique_ptr<PrintJob> completed(bool accepted, bool platecycler = true) {
        std::unique_ptr<PrintJob> job(new PrintJob("synthetic-test", nullptr));
        job->job_data.single_start_attempt = platecycler;
        job->m_lifecycle_success = accepted;
        return job;
    }
};
} }

TEST_CASE("PlateCycler accepted send invokes completion exactly once", "[platecycler]") {
    auto job = Slic3r::GUI::PrintJobTestAccess::completed(true);
    int completions = 0;
    job->on_success([&] { ++completions; });
    std::exception_ptr error;
    job->finalize(false, error);
    REQUIRE(completions == 1);
    job->finalize(false, error);
    REQUIRE(completions == 1);
}
TEST_CASE("PlateCycler unsuccessful sends do not dismiss the dialog", "[platecycler]") {
    bool accepted = true, cancelled = false, native = true;
    std::exception_ptr error;
    SECTION("Cancelled send") { cancelled = true; }
    SECTION("Failed send") { accepted = false; }
    SECTION("Exception during send") { error = std::make_exception_ptr(std::runtime_error("synthetic transport error")); }
    SECTION("Normal Orca print keeps its existing event navigation") { native = false; }
    auto job = Slic3r::GUI::PrintJobTestAccess::completed(accepted, native);
    int completions = 0;
    job->on_success([&] { ++completions; });
    job->finalize(cancelled, error);
    REQUIRE(completions == 0);
}
