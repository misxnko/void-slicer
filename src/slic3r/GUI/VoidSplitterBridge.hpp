#pragma once
#include "libslic3r/Model.hpp"
#include "VoidSplitterModel.hpp"
#include <nlohmann/json_fwd.hpp>
namespace Slic3r { namespace GUI {
class Plater;
namespace void_splitter {
bool available(Plater& plater, int object_index=-1, int instance_index=-1);
void begin(Plater& plater, int object_index=-1, int instance_index=-1);
nlohmann::json status();
bool care_available(Plater& plater);
void begin_care(Plater& plater, bool with_options=false);
}
} }
