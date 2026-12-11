#include <catch2/catch_all.hpp>

#include <cstdlib>
#include <fstream>
#include <string>
#include <utility>
#include <vector>

#include <boost/filesystem.hpp>
#include <nlohmann/json.hpp>

#include "libslic3r/PrintConfig.hpp"
#include "slic3r/Utils/OctoPrint.hpp"
#include "slic3r/Utils/Moonraker.hpp"
#include "slic3r/Utils/PrintHost.hpp"
#include "slic3r/Utils/SnapmakerU1.hpp"

using namespace Slic3r;
using namespace Slic3r::SnapmakerU1;
using nlohmann::json;

namespace {

Toolhead toolhead(int index, bool loaded, const std::string& type = {}, const std::string& color = {}, const std::string& sub = {})
{
    Toolhead t;
    t.index    = index;
    t.loaded   = loaded;
    t.type     = type;
    t.color    = color;
    t.sub_type = sub;
    return t;
}

FilamentUse use(int index, const std::string& type, const std::string& color)
{
    return FilamentUse{index, type, color};
}

} // namespace

TEST_CASE("Snapmaker U1 map table text", "[snapmaker_u1]")
{
    using P = std::vector<std::pair<int, int>>;
    CHECK(build_map_table(P{}) == "[]");
    CHECK(build_map_table(P{{0, 2}, {1, 0}}) == "[[0, 2], [1, 0]]");
    CHECK(build_map_table(P{{1, 0}, {0, 2}}) == "[[0, 2], [1, 0]]");
    CHECK(build_map_table(P{{0, 4}, {-1, 1}, {2, 3}}) == "[[2, 3]]");
}

TEST_CASE("Snapmaker U1 material families", "[snapmaker_u1]")
{
    CHECK(materials_match("PLA", "PLA+"));
    CHECK(materials_match("PLA", "pla silk"));
    CHECK(materials_match("PLA Silk", "PLA"));
    CHECK_FALSE(materials_match("PLA", "PLA-CF"));
    CHECK(materials_match("PLA-CF", "PLA CF"));
    CHECK_FALSE(materials_match("PLA", "PETG"));
    CHECK(materials_match("PETG", "PETG"));
    CHECK_FALSE(materials_match("PETG", "PETG-CF"));
    CHECK(materials_match("ABS", "ASA"));
    CHECK(materials_match("TPU", "TPU 95A"));
    CHECK_FALSE(materials_match("", ""));
}

TEST_CASE("Snapmaker U1 auto assign", "[snapmaker_u1]")
{
    SECTION("printer not read: filament i goes to toolhead i, clamped")
    {
        const auto r = auto_assign({use(0, "PLA", "#FF0000"), use(1, "PLA", "#00FF00"), use(5, "PLA", "#0000FF")}, {});
        REQUIRE(r.size() == 3);
        CHECK(r[0] == std::make_pair(0, 0));
        CHECK(r[1] == std::make_pair(1, 1));
        CHECK(r[2] == std::make_pair(5, 3));
    }
    SECTION("same material, closest colour")
    {
        const std::vector<Toolhead> t{toolhead(0, true, "PLA", "FF0000"), toolhead(1, true, "PLA", "0000FF"), toolhead(2, true, "PETG", "00FF00"),
                                      toolhead(3, false)};
        const auto r = auto_assign({use(0, "PLA", "#0000F0"), use(1, "PETG", "#101010")}, t);
        CHECK(r[0] == std::make_pair(0, 1));
        CHECK(r[1] == std::make_pair(1, 2));
    }
    SECTION("a toolhead nobody took wins over a closer one that is taken")
    {
        const std::vector<Toolhead> t{toolhead(0, true, "PLA", "FF0000"), toolhead(1, true, "PLA", "FE0000"), toolhead(2, false), toolhead(3, false)};
        const auto r = auto_assign({use(0, "PLA", "#FF0000"), use(1, "PLA", "#FF0000")}, t);
        CHECK(r[0].second == 0);
        CHECK(r[1].second == 1);
    }
    SECTION("tie in colour goes to the filament's own toolhead")
    {
        const std::vector<Toolhead> t{toolhead(0, true, "PLA", "FFFFFF"), toolhead(1, true, "PLA", "FFFFFF"), toolhead(2, true, "PLA", "FFFFFF"),
                                      toolhead(3, true, "PLA", "FFFFFF")};
        const auto r = auto_assign({use(2, "PLA", "#FFFFFF")}, t);
        CHECK(r[0].second == 2);
    }
    SECTION("no loaded toolhead of that material: own index")
    {
        const std::vector<Toolhead> t{toolhead(0, true, "PETG", "FFFFFF"), toolhead(1, false), toolhead(2, false), toolhead(3, false)};
        const auto r = auto_assign({use(0, "PLA", "#FFFFFF"), use(1, "ABS", "#000000")}, t);
        CHECK(r[0].second == 0);
        CHECK(r[1].second == 1);
    }
    SECTION("a plain PLA filament prefers a plain spool over a silk one of the same colour")
    {
        const std::vector<Toolhead> t{toolhead(0, true, "PLA", "FF0000", "Silk"), toolhead(1, true, "PLA", "FF0000", "Basic")};
        const auto r = auto_assign({use(0, "PLA", "#FF0000")}, t);
        CHECK(r[0].second == 1);
    }
    SECTION("carbon fibre variants are not plain PLA")
    {
        const std::vector<Toolhead> t{toolhead(0, true, "PLA", "FF0000", "CF"), toolhead(1, true, "PLA", "00FF00")};
        const auto r = auto_assign({use(0, "PLA", "#FF0000")}, t);
        CHECK(r[0].second == 1);
    }
}

TEST_CASE("Snapmaker U1 toolhead reply", "[snapmaker_u1]")
{
    const std::string body = R"({"result":{"status":{"print_task_config":{
        "filament_exist":[true,false,true,true],
        "filament_type":["PLA","NONE","PETG","PLA"],
        "filament_sub_type":["Silk","NONE","NONE","CF"],
        "filament_color_rgba":["FF0000FF","FFFFFFFF","00ff00ff","0000FF80"],
        "filament_vendor":["Acme","NONE","","Zed"],
        "auto_bed_leveling":true,"flow_calibrate":false,"time_lapse_camera":true,"shaper_calibrate":false}}}})";
    std::vector<Toolhead> t;
    Prefs                 p;
    std::string           error;
    REQUIRE(parse_toolheads(body, t, p, error));
    REQUIRE(t.size() == 4);
    CHECK(t[0].loaded);
    CHECK(t[0].type == "PLA");
    CHECK(t[0].sub_type == "Silk");
    CHECK(t[0].color == "FF0000");
    CHECK(t[0].vendor == "Acme");
    CHECK_FALSE(t[1].loaded);
    CHECK(t[2].color == "00FF00");
    CHECK(t[2].sub_type.empty());
    CHECK(t[3].sub_type == "CF");
    CHECK(p.has_values);
    CHECK(p.bed_level);
    CHECK_FALSE(p.flow_calibrate);
    CHECK(p.time_lapse);

    CHECK_FALSE(parse_toolheads("not json", t, p, error));
    CHECK_FALSE(parse_toolheads(R"({"result":{"status":{}}})", t, p, error));
}

TEST_CASE("Snapmaker U1 start request and reply", "[snapmaker_u1]")
{
    StartOptions o;
    o.map_table      = "[[0, 2], [1, 0]]";
    o.bed_level      = true;
    o.flow_calibrate = false;
    o.time_lapse     = true;
    o.print_plate    = 2;
    const json req   = json::parse(build_start_request(7, "dir/benchy.gcode", o));
    CHECK(req["jsonrpc"] == "2.0");
    CHECK(req["method"] == "server.files.start_local_print");
    CHECK(req["id"] == 7);
    CHECK(req["params"]["path"] == "dir/benchy.gcode");
    CHECK(req["params"]["print_plate"] == 2);
    CHECK(req["params"]["options"]["map_table"] == "[[0, 2], [1, 0]]");
    CHECK(req["params"]["options"]["bed_level"].is_number_integer());
    CHECK(req["params"]["options"]["bed_level"] == 1);
    CHECK(req["params"]["options"]["flow_calibrate"] == 0);
    CHECK(req["params"]["options"]["time_lapse_camera"] == 1);

    std::string msg;
    CHECK(parse_start_reply(R"({"jsonrpc":"2.0","result":{"state":"success","message":"Print started"},"id":7})", 7, msg) == ReplyKind::Success);
    CHECK(msg == "Print started");
    CHECK(parse_start_reply(R"({"jsonrpc":"2.0","result":{"state":"error","message":"Printer is busy, cannot start print"},"id":7})", 7, msg) ==
          ReplyKind::Failure);
    CHECK(msg == "Printer is busy, cannot start print");
    CHECK(parse_start_reply(R"({"jsonrpc":"2.0","error":{"code":-32601,"message":"Method not found"},"id":7})", 7, msg) == ReplyKind::Failure);
    CHECK(msg.find("Method not found") != std::string::npos);
    CHECK(msg.find("firmware") != std::string::npos);
    CHECK(parse_start_reply(R"({"jsonrpc":"2.0","result":{"state":"success"},"id":8})", 7, msg) == ReplyKind::NotOurs);
    CHECK(parse_start_reply(R"({"jsonrpc":"2.0","method":"notify_status_update","params":[{}]})", 7, msg) == ReplyKind::NotOurs);
    CHECK(parse_start_reply("garbage", 7, msg) == ReplyKind::NotOurs);

    CHECK(stored_path_from_upload_reply(R"({"item":{"path":"a/b.gcode","root":"gcodes"},"print_started":false})") == "a/b.gcode");
    CHECK(stored_path_from_upload_reply(R"({"files":{}})").empty());
}

TEST_CASE("Snapmaker U1 host detection", "[snapmaker_u1]")
{
    auto make = [](PrintHostType type, const std::string& host, const std::string& agent, const std::string& model) {
        DynamicPrintConfig c;
        c.set_key_value("host_type", new ConfigOptionEnum<PrintHostType>(type));
        c.set_key_value("print_host", new ConfigOptionString(host));
        c.set_key_value("printer_agent", new ConfigOptionString(agent));
        c.set_key_value("printer_model", new ConfigOptionString(model));
        return c;
    };
    CHECK(is_snapmaker_u1_host(make(htOctoPrint, "10.0.0.5", "snapmaker", "")));
    CHECK(is_snapmaker_u1_host(make(htMoonraker, "10.0.0.5", "", "Snapmaker U1")));
    CHECK_FALSE(is_snapmaker_u1_host(make(htMoonraker, "", "snapmaker", "Snapmaker U1")));
    CHECK_FALSE(is_snapmaker_u1_host(make(htPrusaLink, "10.0.0.5", "snapmaker", "Snapmaker U1")));
    CHECK_FALSE(is_snapmaker_u1_host(make(htOctoPrint, "10.0.0.5", "", "Some Other Printer")));
}

// End-to-end checks against tools/void-build/fake_u1.py. They only run when the environment names a fake
// server on 127.0.0.1: VOID_FAKE_U1_PORT=<port>, VOID_FAKE_U1_EXPECT=ok|no_method.
TEST_CASE("Snapmaker U1 against the fake printer", "[snapmaker_u1_live]")
{
    const char* port_env = std::getenv("VOID_FAKE_U1_PORT");
    if (port_env == nullptr)
        SKIP("VOID_FAKE_U1_PORT is not set");
    const std::string port   = port_env;
    const char*       expect = std::getenv("VOID_FAKE_U1_EXPECT");
    const bool        expect_ok = expect == nullptr || std::string(expect) != "no_method";

    Connection c;
    c.host = "127.0.0.1:" + port;

    std::vector<Toolhead> toolheads;
    Prefs                 prefs;
    std::string           error;
    REQUIRE(fetch_toolheads(c, toolheads, prefs, error));
    REQUIRE(toolheads.size() == 4);
    CHECK(prefs.has_values);

    StartOptions o;
    o.map_table = "[[0, 2], [1, 0]]";
    {
        // A file that is not on the printer: the printer's own message comes back.
        std::string err;
        CHECK_FALSE(start_print(c, "missing.gcode", o, err));
        CHECK(err.find(expect_ok ? "File not found" : "Method not found") != std::string::npos);
    }

    // a dead port: fetch fails fast with a message and without throwing
    {
        Connection dead;
        dead.host = "127.0.0.1:1";
        std::vector<Toolhead> t;
        Prefs                 p;
        std::string           e;
        CHECK_FALSE(fetch_toolheads(dead, t, p, e));
        CHECK_FALSE(e.empty());
        CHECK(t.empty());
        std::string e2;
        CHECK_FALSE(start_print(dead, "x.gcode", o, e2));
        CHECK_FALSE(e2.empty());
    }

    const boost::filesystem::path file = boost::filesystem::temp_directory_path() / "void_u1_test_upload.gcode";
    {
        std::ofstream f(file.string(), std::ios::binary);
        f << "; fake gcode\nG28\n";
    }

    auto make_upload = [&](const std::string& name) {
        PrintHostUpload up;
        up.source_path   = file;
        up.upload_path   = boost::filesystem::path(name);
        up.post_action   = PrintHostPostUploadAction::StartPrint;
        up.extended_info = {{"u1_start", "1"}, {"u1_map_table", "[[0, 3], [1, 1]]"}, {"u1_bed_level", "1"}, {"u1_flow_calibrate", "0"}, {"u1_time_lapse", "1"}};
        return up;
    };

    for (const bool moonraker : {false, true}) {
        DynamicPrintConfig cfg;
        cfg.set_key_value("print_host", new ConfigOptionString("127.0.0.1:" + port));
        cfg.set_key_value("printhost_apikey", new ConfigOptionString(""));
        cfg.set_key_value("printhost_cafile", new ConfigOptionString(""));
        cfg.set_key_value("printhost_ssl_ignore_revoke", new ConfigOptionBool(false));
        std::unique_ptr<PrintHost> host;
        if (moonraker)
            host = std::make_unique<Moonraker>(&cfg);
        else
            host = std::make_unique<OctoPrint>(&cfg);

        std::vector<wxString> errors;
        const bool ok = host->upload(
            make_upload(moonraker ? "from_moonraker.gcode" : "from_octoprint.gcode"), [](Http::Progress, bool&) {},
            [&](wxString e) { errors.push_back(e); }, [](wxString, wxString) {});
        INFO((moonraker ? "Moonraker" : "OctoPrint"));
        CHECK(ok == expect_ok);
        if (expect_ok) {
            CHECK(errors.empty());
        } else {
            REQUIRE(errors.size() == 1);
            CHECK(errors[0].Contains("uploaded"));
            CHECK(errors[0].Contains("NOT started"));
        }
    }
    {
        // The file the loop above uploaded, started directly.
        std::string err;
        CHECK(start_print(c, "from_moonraker.gcode", o, err) == expect_ok);
    }
    boost::filesystem::remove(file);
}
