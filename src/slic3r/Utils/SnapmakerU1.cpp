#include "SnapmakerU1.hpp"

#include <chrono>
#include <exception>
#include <sstream>
#include <type_traits>

#include <boost/algorithm/string/predicate.hpp>
#include <boost/algorithm/string/trim.hpp>
#include <boost/asio/io_context.hpp>
#include <boost/asio/ip/tcp.hpp>
#include <boost/asio/ssl/context.hpp>
#include <boost/asio/ssl/stream_base.hpp>
#include <boost/asio/steady_timer.hpp>
#include <boost/beast/core.hpp>
#include <boost/beast/core/flat_buffer.hpp>
#include <boost/beast/core/buffers_to_string.hpp>
#include <boost/beast/core/tcp_stream.hpp>
#include <boost/beast/ssl/ssl_stream.hpp>
#include <boost/beast/websocket.hpp>
#include <boost/beast/websocket/ssl.hpp>
#include <boost/log/trivial.hpp>
#include <nlohmann/json.hpp>
#include <openssl/ssl.h>

#include "AsioUtils.hpp"
#include "Http.hpp"
#include "PrintHost.hpp"
#include "libslic3r/PrintConfig.hpp"
#include "slic3r/GUI/GUI.hpp"
#include "slic3r/GUI/I18N.hpp"

namespace Slic3r {
namespace SnapmakerU1 {

namespace beast     = boost::beast;
namespace websocket = beast::websocket;
namespace net       = boost::asio;
namespace ssl       = net::ssl;
using tcp           = net::ip::tcp;
using json          = nlohmann::json;

namespace {

const ConfigOptionString* string_option(const DynamicPrintConfig& config, const char* key)
{
    return config.option<ConfigOptionString>(key);
}

bool json_flag(const json& object, const char* key, bool fallback, bool& present)
{
    if (!object.is_object() || !object.contains(key))
        return fallback;
    const json& v = object[key];
    if (v.is_boolean()) {
        present = true;
        return v.get<bool>();
    }
    if (v.is_number()) {
        present = true;
        return v.get<double>() != 0.0;
    }
    return fallback;
}

std::string string_at(const json& array, size_t i)
{
    if (!array.is_array() || i >= array.size() || !array[i].is_string())
        return {};
    return array[i].get<std::string>();
}

struct Endpoint
{
    std::string host;
    std::string port;
    std::string target{"/websocket"};
    bool        secure{false};
};

// "192.168.1.5", "u1.local:7125", "http://[fe80::1]:7125/", "https://u1.local"
bool parse_endpoint(const std::string& text, Endpoint& ep)
{
    std::string url = boost::trim_copy(text);
    if (boost::istarts_with(url, "https://")) {
        ep.secure = true;
        url.erase(0, 8);
    } else if (boost::istarts_with(url, "http://")) {
        url.erase(0, 7);
    }
    if (const auto slash = url.find('/'); slash != std::string::npos)
        url.erase(slash);
    if (const auto at = url.rfind('@'); at != std::string::npos)
        url.erase(0, at + 1);
    if (url.empty())
        return false;

    ep.port = ep.secure ? "443" : "80";
    if (url.front() == '[') {
        const auto close = url.find(']');
        if (close == std::string::npos)
            return false;
        ep.host = url.substr(1, close - 1);
        if (close + 1 < url.size() && url[close + 1] == ':')
            ep.port = url.substr(close + 2);
    } else if (const auto colon = url.rfind(':'); colon != std::string::npos && url.find(':') == colon) {
        ep.host = url.substr(0, colon);
        ep.port = url.substr(colon + 1);
    } else {
        ep.host = url;
    }
    return !ep.host.empty() && !ep.port.empty();
}

// One WebSocket conversation on an already constructed (plain or TLS) stream.
template<class Ws>
bool exchange(net::io_context& ioc, Ws& ws, const Endpoint& ep, const Connection& connection, const std::string& request, int id,
              std::chrono::seconds reply_timeout, std::string& error, std::string& reply_message)
{
    constexpr bool secure = !std::is_same_v<std::decay_t<decltype(ws.next_layer())>, beast::tcp_stream>;

    beast::tcp_stream& stream = beast::get_lowest_layer(ws);
    net::steady_timer  deadline{ioc};
    bool               timed_out = false;
    auto arm = [&](std::chrono::seconds s) {
        deadline.expires_after(s);
        deadline.async_wait([&](beast::error_code ec) {
            if (ec)
                return;
            timed_out = true;
            beast::error_code ignored;
            stream.socket().close(ignored);
        });
    };
    struct Disarm
    {
        net::steady_timer& timer;
        net::io_context&   ioc;
        ~Disarm()
        {
            timer.cancel();
            ioc.restart();
            ioc.poll();
        }
    } disarm{deadline, ioc};

    beast::error_code ec;
    tcp::resolver     resolver{ioc};
    const auto        endpoints = resolver.resolve(ep.host, ep.port, ec);
    if (ec) {
        error = "Could not find the printer (" + ec.message() + ").";
        return false;
    }
    ec = connect_until_done(ioc, stream, endpoints, std::chrono::seconds(4));
    if (ec) {
        error = "Could not connect to the printer (" + ec.message() + ").";
        return false;
    }
    stream.expires_never();

    if constexpr (secure) {
        beast::error_code not_address;
        net::ip::make_address(ep.host, not_address);
        if (not_address)
            SSL_set_tlsext_host_name(ws.next_layer().native_handle(), ep.host.c_str());
        stream.expires_after(std::chrono::seconds(10));
        ec = run_until_done(ioc, [&](auto&& h) { ws.next_layer().async_handshake(ssl::stream_base::client, h); });
        if (ec) {
            error = "The secure connection to the printer failed (" + ec.message() + ").";
            return false;
        }
        stream.expires_never();
    }

    websocket::stream_base::timeout timeouts{};
    timeouts.handshake_timeout = std::chrono::seconds(10);
    timeouts.idle_timeout      = websocket::stream_base::none();
    timeouts.keep_alive_pings  = false;
    ws.set_option(timeouts);
    ws.set_option(websocket::stream_base::decorator([&](websocket::request_type& req) {
        req.set(beast::http::field::user_agent, "VoidSlicer");
        if (!connection.api_key.empty())
            req.set("X-Api-Key", connection.api_key);
    }));

    std::string host_header = ep.host.find(':') != std::string::npos ? "[" + ep.host + "]" : ep.host;
    if (ep.port != (secure ? "443" : "80"))
        host_header += ":" + ep.port;

    websocket::response_type upgrade;
    ec = run_until_done(ioc, [&](auto&& h) { ws.async_handshake(upgrade, host_header, ep.target, h); });
    if (ec) {
        if (upgrade.result_int() == 401 || upgrade.result_int() == 403)
            error = "The printer refused the connection (HTTP " + std::to_string(upgrade.result_int()) + "). Check the API key of this printer.";
        else if (upgrade.result_int() != 0 && upgrade.result_int() != 101)
            error = "The printer did not accept a WebSocket connection (HTTP " + std::to_string(upgrade.result_int()) + ").";
        else
            error = "The WebSocket connection to the printer failed (" + ec.message() + ").";
        return false;
    }
    ws.text(true);

    arm(reply_timeout);
    ec = run_until_done(ioc, [&](auto&& h) { ws.async_write(net::buffer(request), h); });
    if (ec) {
        error = timed_out ? "The printer did not answer in time." : "Could not send the request to the printer (" + ec.message() + ").";
        return false;
    }

    bool got_reply = false;
    bool success   = false;
    while (!got_reply) {
        beast::flat_buffer buffer;
        ec = run_until_done(ioc, [&](auto&& h) { ws.async_read(buffer, h); });
        if (ec) {
            error = timed_out ? "The printer did not answer in time. The print may or may not have started; check the printer."
                              : "The connection to the printer was lost before it answered (" + ec.message() + ").";
            return false;
        }
        std::string message;
        switch (parse_start_reply(beast::buffers_to_string(buffer.data()), id, message)) {
        case ReplyKind::NotOurs: break; // a notification or another reply
        case ReplyKind::Success:
            got_reply     = true;
            success       = true;
            reply_message = message;
            break;
        case ReplyKind::Failure:
            got_reply = true;
            error     = message;
            break;
        }
    }

    // Politely close; the print has been decided either way.
    arm(std::chrono::seconds(3));
    run_until_done(ioc, [&](auto&& h) { ws.async_close(websocket::close_code::normal, h); });
    return success;
}

} // namespace

// ---------------------------------------------------------------------------------------------------------

bool is_snapmaker_u1_host(const DynamicPrintConfig& config)
{
    const auto* host_type = config.option<ConfigOptionEnum<PrintHostType>>("host_type");
    if (host_type == nullptr || (host_type->value != htOctoPrint && host_type->value != htMoonraker))
        return false;

    const auto* host = string_option(config, "print_host");
    if (host == nullptr || boost::trim_copy(host->value).empty())
        return false;

    const auto* agent = string_option(config, "printer_agent");
    const auto* model = string_option(config, "printer_model");
    const bool  by_agent = agent != nullptr && agent->value == "snapmaker";
    const bool  by_model = model != nullptr && model->value.find("Snapmaker U1") != std::string::npos;
    return by_agent || by_model;
}

Connection connection_from_config(const DynamicPrintConfig& config)
{
    Connection c;
    if (const auto* o = string_option(config, "print_host"))
        c.host = o->value;
    if (const auto* o = string_option(config, "printhost_apikey"))
        c.api_key = o->value;
    if (const auto* o = string_option(config, "printhost_cafile"))
        c.cafile = o->value;
    if (const auto* o = config.option<ConfigOptionBool>("printhost_ssl_ignore_revoke"))
        c.ssl_revoke_best_effort = o->value;
    return c;
}

std::string make_url(const Connection& connection, const std::string& path)
{
    const std::string& host = connection.host;
    if (boost::istarts_with(host, "http://") || boost::istarts_with(host, "https://"))
        return (!host.empty() && host.back() == '/') ? host + path : host + "/" + path;
    return "http://" + host + "/" + path;
}

bool parse_toolheads(const std::string& body, std::vector<Toolhead>& toolheads, Prefs& prefs, std::string& error)
{
    toolheads.clear();
    prefs = Prefs{};

    const json doc = json::parse(body, nullptr, false, true);
    if (doc.is_discarded() || !doc.is_object()) {
        error = "The printer's answer could not be read.";
        return false;
    }
    if (!doc.contains("result") || !doc["result"].is_object() || !doc["result"].contains("status") || !doc["result"]["status"].is_object() ||
        !doc["result"]["status"].contains("print_task_config") || !doc["result"]["status"]["print_task_config"].is_object()) {
        error = "The printer did not report its toolheads.";
        return false;
    }
    const json& ptc = doc["result"]["status"]["print_task_config"];
    if (!ptc.contains("filament_exist") || !ptc["filament_exist"].is_array() || ptc["filament_exist"].empty()) {
        error = "The printer did not report its toolheads.";
        return false;
    }

    const json& exist  = ptc["filament_exist"];
    const json  absent = json::array();
    const json& type   = ptc.contains("filament_type") ? ptc["filament_type"] : absent;
    const json& sub    = ptc.contains("filament_sub_type") ? ptc["filament_sub_type"] : absent;
    const json& color  = ptc.contains("filament_color_rgba") ? ptc["filament_color_rgba"] : absent;
    const json& vendor = ptc.contains("filament_vendor") ? ptc["filament_vendor"] : absent;

    for (int i = 0; i < kToolheadCount; ++i) {
        Toolhead t;
        t.index = i;
        if (static_cast<size_t>(i) < exist.size()) {
            const json& e = exist[i];
            t.loaded      = e.is_boolean() ? e.get<bool>() : (e.is_number() && e.get<double>() != 0.0);
        }
        if (t.loaded) {
            t.type     = boost::trim_copy(string_at(type, i));
            t.sub_type = boost::trim_copy(string_at(sub, i));
            if (boost::iequals(t.type, "NONE"))
                t.type.clear();
            if (boost::iequals(t.sub_type, "NONE"))
                t.sub_type.clear();
            t.vendor = boost::trim_copy(string_at(vendor, i));
            if (boost::iequals(t.vendor, "NONE"))
                t.vendor.clear();
            std::string c = boost::trim_copy(string_at(color, i));
            if (!c.empty() && c[0] == '#')
                c.erase(0, 1);
            if (c.size() == 8)
                c.erase(6); // drop the alpha byte
            int r, g, b;
            t.color = parse_rgb(c, r, g, b) ? to_upper_ascii(c) : std::string();
        }
        toolheads.push_back(std::move(t));
    }

    bool present = false;
    prefs.bed_level        = json_flag(ptc, "auto_bed_leveling", true, present);
    prefs.flow_calibrate   = json_flag(ptc, "flow_calibrate", false, present);
    prefs.time_lapse       = json_flag(ptc, "time_lapse_camera", false, present);
    prefs.shaper_calibrate = json_flag(ptc, "shaper_calibrate", false, present);
    prefs.has_values       = present;
    return true;
}

bool fetch_toolheads(const Connection& connection, std::vector<Toolhead>& toolheads, Prefs& prefs, std::string& error)
{
    toolheads.clear();
    prefs = Prefs{};
    try {
        const std::string url = make_url(connection, "printer/objects/query?print_task_config&filament_detect");
        std::string       body;
        std::string       http_error;
        bool              ok = false;

        auto http = Http::get(url);
        if (!connection.api_key.empty())
            http.header("X-Api-Key", connection.api_key);
        if (!connection.cafile.empty())
            http.ca_file(connection.cafile);
        http.timeout_connect(4)
            .timeout_max(8)
            .on_complete([&](std::string b, unsigned status) {
                if (status == 200) {
                    body = std::move(b);
                    ok   = true;
                } else {
                    http_error = "The printer answered with HTTP " + std::to_string(status) + ".";
                }
            })
            .on_error([&](std::string, std::string err, unsigned status) {
                http_error = err.empty() ? "No answer from the printer." : err;
                if (status > 0)
                    http_error += " (HTTP " + std::to_string(status) + ")";
            })
#ifdef WIN32
            .ssl_revoke_best_effort(connection.ssl_revoke_best_effort)
#endif
            .perform_sync();

        if (!ok) {
            error = http_error;
            BOOST_LOG_TRIVIAL(warning) << "SnapmakerU1: could not read the toolheads: " << http_error;
            return false;
        }
        if (!parse_toolheads(body, toolheads, prefs, error)) {
            BOOST_LOG_TRIVIAL(warning) << "SnapmakerU1: " << error;
            return false;
        }
        return true;
    } catch (const std::exception& ex) {
        toolheads.clear();
        prefs = Prefs{};
        error = ex.what();
        BOOST_LOG_TRIVIAL(warning) << "SnapmakerU1: fetch_toolheads: " << ex.what();
        return false;
    } catch (...) {
        toolheads.clear();
        prefs = Prefs{};
        error = "Unknown error while reading the printer.";
        return false;
    }
}

bool fetch_toolheads(const DynamicPrintConfig& config, std::vector<Toolhead>& toolheads, Prefs& prefs, std::string& error)
{
    return fetch_toolheads(connection_from_config(config), toolheads, prefs, error);
}

std::string build_start_request(int id, const std::string& stored_path, const StartOptions& options)
{
    json opts = json::object();
    if (!options.map_table.empty())
        opts["map_table"] = options.map_table;
    // The firmware pastes each value into a G-code parameter with str(), so these have to be 0/1 integers.
    opts["bed_level"]         = options.bed_level ? 1 : 0;
    opts["flow_calibrate"]    = options.flow_calibrate ? 1 : 0;
    opts["time_lapse_camera"] = options.time_lapse ? 1 : 0;

    json req;
    req["jsonrpc"]         = "2.0";
    req["method"]          = "server.files.start_local_print";
    req["params"]["path"]  = stored_path;
    req["params"]["print_plate"] = options.print_plate < 1 ? 1 : options.print_plate;
    req["params"]["options"]     = std::move(opts);
    req["id"]                    = id;
    return req.dump();
}

ReplyKind parse_start_reply(const std::string& text, int id, std::string& message)
{
    message.clear();
    const json doc = json::parse(text, nullptr, false);
    if (doc.is_discarded() || !doc.is_object() || !doc.contains("id") || !doc["id"].is_number_integer() || doc["id"].get<long long>() != id)
        return ReplyKind::NotOurs;

    if (doc.contains("error") && !doc["error"].is_null()) {
        const json& e    = doc["error"];
        long long   code = 0;
        std::string text_msg;
        if (e.is_object()) {
            if (e.contains("code") && e["code"].is_number_integer())
                code = e["code"].get<long long>();
            if (e.contains("message") && e["message"].is_string())
                text_msg = e["message"].get<std::string>();
        } else if (e.is_string()) {
            text_msg = e.get<std::string>();
        }
        if (code == -32601)
            message = "The printer firmware does not support starting a print with filament mapping (" + (text_msg.empty() ? std::string("Method not found") : text_msg) +
                      "). Update the printer firmware.";
        else
            message = text_msg.empty() ? "The printer returned an error (code " + std::to_string(code) + ")." : text_msg;
        return ReplyKind::Failure;
    }

    if (doc.contains("result")) {
        const json& r = doc["result"];
        if (r.is_object() && r.contains("state") && r["state"].is_string()) {
            const std::string state = r["state"].get<std::string>();
            std::string       msg   = r.contains("message") && r["message"].is_string() ? r["message"].get<std::string>() : std::string();
            if (state == "success") {
                message = msg;
                return ReplyKind::Success;
            }
            message = msg.empty() ? "The printer did not start the print (state: " + state + ")." : msg;
            return ReplyKind::Failure;
        }
        // A result without the state field: nothing says it failed.
        return ReplyKind::Success;
    }
    return ReplyKind::NotOurs;
}

std::string stored_path_from_upload_reply(const std::string& body)
{
    const json doc = json::parse(body, nullptr, false);
    if (doc.is_discarded() || !doc.is_object())
        return {};
    // Moonraker answers an upload with a bare object; a {"result": ...} envelope is tolerated too.
    const json* root = &doc;
    if (doc.contains("result") && doc["result"].is_object())
        root = &doc["result"];
    if (root->contains("item") && (*root)["item"].is_object() && (*root)["item"].contains("path") && (*root)["item"]["path"].is_string())
        return (*root)["item"]["path"].get<std::string>();
    return {};
}

bool start_print(const Connection& connection, const std::string& stored_path, const StartOptions& options, std::string& error)
{
    error.clear();
    std::string path = stored_path;
    while (!path.empty() && path.front() == '/')
        path.erase(0, 1);
    if (path.empty()) {
        error = "No file name to print.";
        return false;
    }

    Endpoint ep;
    if (!parse_endpoint(connection.host, ep)) {
        error = "The printer address is not valid.";
        return false;
    }

    const int         id      = 1000 + static_cast<int>(std::chrono::steady_clock::now().time_since_epoch().count() % 100000);
    const std::string request = build_start_request(id, path, options);
    BOOST_LOG_TRIVIAL(info) << "SnapmakerU1: start_local_print " << request;

    try {
        net::io_context ioc;
        std::string     reply_message;
        bool            ok = false;
        if (ep.secure) {
            ssl::context ctx{ssl::context::tls_client};
            if (!connection.cafile.empty()) {
                ctx.load_verify_file(connection.cafile);
                ctx.set_verify_mode(ssl::verify_peer);
            } else {
                // Printers use self-signed certificates; the other host classes accept those as well.
                ctx.set_verify_mode(ssl::verify_none);
            }
            websocket::stream<beast::ssl_stream<beast::tcp_stream>> ws{ioc, ctx};
            ok = exchange(ioc, ws, ep, connection, request, id, std::chrono::seconds(60), error, reply_message);
        } else {
            websocket::stream<beast::tcp_stream> ws{ioc};
            ok = exchange(ioc, ws, ep, connection, request, id, std::chrono::seconds(60), error, reply_message);
        }
        if (ok)
            BOOST_LOG_TRIVIAL(info) << "SnapmakerU1: print started: " << reply_message;
        else
            BOOST_LOG_TRIVIAL(error) << "SnapmakerU1: start_local_print failed: " << error;
        return ok;
    } catch (const std::exception& ex) {
        error = std::string("Could not talk to the printer: ") + ex.what();
        BOOST_LOG_TRIVIAL(error) << "SnapmakerU1: " << error;
        return false;
    }
}

// ---------------------------------------------------------------------------------------------------------

bool wants_mapped_start(const PrintHostUpload& upload)
{
    return upload.post_action == PrintHostPostUploadAction::StartPrint && upload.extended("u1_start") == "1";
}

StartOptions start_options_from_upload(const PrintHostUpload& upload)
{
    StartOptions o;
    o.map_table      = upload.extended("u1_map_table");
    o.bed_level      = upload.extended("u1_bed_level", "1") == "1";
    o.flow_calibrate = upload.extended("u1_flow_calibrate", "0") == "1";
    o.time_lapse     = upload.extended("u1_time_lapse", "0") == "1";
    const std::string plate = upload.extended("plateindex");
    if (!plate.empty()) {
        try {
            o.print_plate = std::max(1, std::stoi(plate));
        } catch (...) {
        }
    }
    return o;
}

bool start_after_upload(const Connection& connection, const PrintHostUpload& upload, const std::string& stored_path, std::string& error)
{
    std::string path = stored_path;
    if (path.empty())
        path = upload.upload_path.generic_string();

    std::string reason;
    if (start_print(connection, path, start_options_from_upload(upload), reason)) {
        error.clear();
        return true;
    }
    error = GUI::into_u8(wxString::Format(_L("The file was uploaded to the printer, but the print was NOT started: %s"), GUI::from_u8(reason)));
    return false;
}

} // namespace SnapmakerU1
} // namespace Slic3r
