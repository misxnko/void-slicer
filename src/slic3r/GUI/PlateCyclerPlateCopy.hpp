#ifndef slic3r_PlateCyclerPlateCopy_hpp_
#define slic3r_PlateCyclerPlateCopy_hpp_
#include "libslic3r/Model.hpp"
#include <map>
#include <set>
#include <stdexcept>
#include <utility>

namespace Slic3r { namespace GUI {
// Copy only the instances that belong to this plate.
inline std::set<std::pair<int, int>> copy_plate_instances(Model& model,
    const std::set<std::pair<int, int>>& members, const Vec3d& offset)
{
    std::map<int, std::set<int>> objects;
    for (const auto& member : members) {
        if (member.first < 0 || member.first >= int(model.objects.size()) || member.second < 0 ||
            member.second >= int(model.objects[member.first]->instances.size()))
            throw std::runtime_error("The plate contains an invalid object instance");
        objects[member.first].insert(member.second);
    }
    std::set<std::pair<int, int>> copies;
    for (const auto& item : objects) {
        auto* copy = model.add_object(*model.objects[item.first]);
        const int object_id = int(model.objects.size()) - 1;
        for (size_t i = copy->instances.size(); i-- > 0;)
            if (!item.second.count(int(i))) copy->delete_instance(i);
        for (size_t i = 0; i < copy->instances.size(); ++i) {
            auto* instance = copy->instances[i];
            instance->set_offset(instance->get_offset() + offset);
            copies.emplace(object_id, int(i));
        }
    }
    return copies;
}
} }
#endif
