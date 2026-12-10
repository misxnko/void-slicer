#ifndef slic3r_GUI_VoidTheme_hpp_
#define slic3r_GUI_VoidTheme_hpp_

// Void Slicer colour palette: the single source for the native UI levers
// (StateColor dark map, GUI_App::init_label_colours, Button styles, BitmapCache
// SVG recolour, ImGui). Header-only constants, no dependencies, so it can be
// included from .cpp files only. Keep this header OUT of widely included headers.
//
// resources/web/include/global.css (:root variables of the WebView pages) is kept
// in step with these values BY HAND. If you change a colour here, change it there.

namespace Slic3r { namespace GUI { namespace VoidTheme {

// Hex strings, constructible as wxColour("#rrggbb").
inline constexpr const char* BG            = "#15111D"; // window / deepest background
inline constexpr const char* PANEL         = "#1C1726"; // panels, sidebar, dialogs
inline constexpr const char* PANEL_ALT     = "#241D31"; // raised panels, title bars, inputs
inline constexpr const char* BORDER        = "#352B47"; // borders and separators
inline constexpr const char* MINT          = "#80E7BB"; // primary accent
inline constexpr const char* MINT_HOVER    = "#A3F0D1"; // accent hovered (lighter)
inline constexpr const char* MINT_PRESSED  = "#5FC79B"; // accent pressed (darker)
inline constexpr const char* ON_MINT       = "#15111D"; // text drawn on a mint fill
inline constexpr const char* PURPLE        = "#8A55C8"; // secondary accent (selected tab)
inline constexpr const char* TEXT          = "#ECE8F4"; // normal text
inline constexpr const char* TEXT_DIM      = "#A69DB8"; // dimmed text
inline constexpr const char* WARNING       = "#F1754E"; // warning orange (unchanged from Orca)

// Same colours as 0xRRGGBB integers (for std::make_pair(int, state) style arrays).
inline constexpr unsigned BG_RGB           = 0x15111D;
inline constexpr unsigned PANEL_RGB        = 0x1C1726;
inline constexpr unsigned PANEL_ALT_RGB    = 0x241D31;
inline constexpr unsigned BORDER_RGB       = 0x352B47;
inline constexpr unsigned MINT_RGB         = 0x80E7BB;
inline constexpr unsigned MINT_HOVER_RGB   = 0xA3F0D1;
inline constexpr unsigned MINT_PRESSED_RGB = 0x5FC79B;
inline constexpr unsigned PURPLE_RGB       = 0x8A55C8;
inline constexpr unsigned TEXT_RGB         = 0xECE8F4;
inline constexpr unsigned TEXT_DIM_RGB     = 0xA69DB8;

// 0..1 float channels for ImGui / GL code.
inline constexpr float R(unsigned rgb) { return float((rgb >> 16) & 0xFF) / 255.f; }
inline constexpr float G(unsigned rgb) { return float((rgb >> 8) & 0xFF) / 255.f; }
inline constexpr float B(unsigned rgb) { return float(rgb & 0xFF) / 255.f; }

}}} // namespace Slic3r::GUI::VoidTheme

#endif
