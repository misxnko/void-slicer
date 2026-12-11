"""Read-only preset index for Void Remote.

The slicer CLI does not reliably resolve `inherits` for files it is given, so presets are
flattened here (parent first, child overrides) and written out as self-contained JSON.
"""
import glob
import hashlib
import json
import os
import re
import threading

TYPES = ("machine", "process", "filament")
DROP_KEYS = {"inherits"}


class PresetError(Exception):
    pass


def read_conf(profile_dir):
    """OrcaSlicer.conf is JSON followed by a '# MD5 checksum' line."""
    path = os.path.join(profile_dir, "OrcaSlicer.conf")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        data, _ = json.JSONDecoder().raw_decode(text.lstrip())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _load_json(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def flatten(name, store, lookup_other=None, _seen=None):
    """Return the merged config for preset `name`.

    store: {name: raw_json}. lookup_other(name) may return a raw json from elsewhere (other vendor).
    Raises PresetError on a missing parent or an inheritance cycle.
    """
    chain = []
    seen = set()
    current = name
    while current:
        if current in seen:
            raise PresetError("Preset inheritance loops back to '%s'." % current)
        seen.add(current)
        raw = store.get(current)
        if raw is None and lookup_other is not None:
            raw = lookup_other(current)
        if raw is None:
            if current == name:
                raise PresetError("Preset '%s' was not found." % name)
            raise PresetError("Preset '%s' is missing its parent '%s'." % (name, current))
        chain.append(raw)
        current = raw.get("inherits") or ""
        if not isinstance(current, str):
            current = ""
    merged = {}
    for raw in reversed(chain):
        merged.update(raw)
    for key in DROP_KEYS:
        merged.pop(key, None)
    merged["name"] = name
    merged["_chain"] = [c.get("name", "") for c in chain]
    return merged


def condition_ok(condition, machine):
    """Tiny evaluator for the simple compatible_printers_condition forms. Unknown forms count as compatible."""
    if not condition or not condition.strip():
        return True
    values = {
        "printer_model": str(machine.get("printer_model", "")),
        "printer_variant": str(machine.get("printer_variant", "")),
    }
    nozzle = machine.get("nozzle_diameter")
    if isinstance(nozzle, list) and nozzle:
        values["nozzle_diameter[0]"] = str(nozzle[0])

    def atom(text):
        match = re.fullmatch(r'\s*(printer_model|printer_variant|nozzle_diameter\[0\])\s*(==|!=)\s*"?([^"]*?)"?\s*', text)
        if not match:
            return None
        key, op, expected = match.groups()
        have = values.get(key)
        if have is None:
            return None
        if key.startswith("nozzle"):
            try:
                same = float(have) == float(expected)
            except ValueError:
                same = False
        else:
            same = have == expected
        return same if op == "==" else not same

    try:
        result = False
        for group in condition.split("||"):
            parts = [atom(p) for p in group.split("&&")]
            if any(p is None for p in parts):
                return True
            result = result or all(parts)
        return result
    except Exception:
        return True


def _short_id(kind, name, user):
    return hashlib.sha1(("%s|%s|%d" % (kind, name, int(user))).encode("utf-8")).hexdigest()[:12]


def _bed(machine):
    xs, ys = [], []
    for point in machine.get("printable_area") or []:
        try:
            x, y = str(point).split("x")
            xs.append(float(x))
            ys.append(float(y))
        except ValueError:
            pass
    try:
        z = float(machine.get("printable_height", 0))
    except (TypeError, ValueError):
        z = 0.0
    if not xs:
        return [0, 0, round(z)]
    return [round(max(xs) - min(xs)), round(max(ys) - min(ys)), round(z)]


class PresetIndex:
    def __init__(self, app_dir, profile_dir):
        self.profiles_dir = os.path.join(app_dir, "resources", "profiles")
        self.profile_dir = profile_dir
        self.conf = read_conf(profile_dir)
        self._lock = threading.RLock()
        self._vendors = {}       # vendor -> {type: {name: raw}}
        self._flat = {}          # (type, name, user) -> flattened
        self._user = {t: {} for t in TYPES}   # raw user presets by type
        self._printers = None
        self._printer_by_id = {}
        self._options = {}

    # ---- loading -------------------------------------------------------------------------
    def _vendor(self, vendor):
        with self._lock:
            if vendor in self._vendors:
                return self._vendors[vendor]
            data = {t: {} for t in TYPES}
            data["model"] = {}
            base = os.path.join(self.profiles_dir, vendor)
            for kind in TYPES:
                for path in glob.glob(os.path.join(glob.escape(base), kind, "*.json")):
                    raw = _load_json(path)
                    if raw and isinstance(raw.get("name"), str):
                        data[kind][raw["name"]] = raw
            for path in glob.glob(os.path.join(glob.escape(base), "machine", "*.json")):
                raw = _load_json(path)
                if raw and raw.get("type") == "machine_model" and isinstance(raw.get("name"), str):
                    data["model"][raw["name"]] = raw
            self._vendors[vendor] = data
            return data

    def _enabled_models(self):
        out = {}
        for entry in self.conf.get("models") or []:
            if isinstance(entry, dict) and entry.get("model") and entry.get("vendor"):
                nozzles = [n for n in str(entry.get("nozzle_diameter", "")).split(";") if n]
                out[(entry["vendor"], entry["model"])] = set(nozzles)
        return out

    def _load_user(self):
        root = os.path.join(self.profile_dir, "user")
        for kind in TYPES:
            for path in sorted(glob.glob(os.path.join(glob.escape(root), "*", kind, "*.json"))):
                raw = _load_json(path)
                if raw and isinstance(raw.get("name"), str):
                    raw = dict(raw)
                    raw["from"] = "User"
                    self._user[kind][raw["name"]] = raw

    def _other_lookup(self, kind, preferred_vendors):
        def lookup(name):
            for vendor in preferred_vendors:
                raw = self._vendor(vendor)[kind].get(name)
                if raw is not None:
                    return raw
            for vendor in self._vendors:
                raw = self._vendors[vendor][kind].get(name)
                if raw is not None:
                    return raw
            return None
        return lookup

    def _find_vendor(self, kind, name):
        """Vendor that owns system preset `name`: enabled vendors first, then everything else."""
        order = [v for v, _ in self._enabled_models()]
        order = list(dict.fromkeys(order))
        for vendor in order:
            if name in self._vendor(vendor)[kind]:
                return vendor
        try:
            for vendor in sorted(os.listdir(self.profiles_dir)):
                if vendor in order or not os.path.isdir(os.path.join(self.profiles_dir, vendor)):
                    continue
                if name in self._vendor(vendor)[kind]:
                    return vendor
        except OSError:
            pass
        return None

    def flat(self, kind, name, user=False, vendor=None):
        key = (kind, name, user)
        with self._lock:
            if key in self._flat:
                return self._flat[key]
            if user:
                store = dict(self._user[kind])
                parent = store.get(name, {}).get("inherits", "")
                vend = vendor or (self._find_vendor(kind, parent) if parent else None)
                sysstore = self._vendor(vend)[kind] if vend else {}
                merged_store = dict(sysstore)
                merged_store.update(store)
                result = flatten(name, merged_store, self._other_lookup(kind, [vend] if vend else []))
                result["from"] = "User"
                result["_vendor"] = vend
            else:
                data = self._vendor(vendor)
                result = flatten(name, data[kind], self._other_lookup(kind, [vendor]))
                result["from"] = "system"
                result["_vendor"] = vendor
            result["type"] = kind
            self._flat[key] = result
            return result

    # ---- printers ------------------------------------------------------------------------
    def printers(self):
        with self._lock:
            if self._printers is not None:
                return self._printers
            self._load_user()
            found = []
            for (vendor, model), nozzles in self._enabled_models().items():
                machines = self._vendor(vendor)["machine"]
                for name, raw in sorted(machines.items()):
                    if str(raw.get("instantiation", "true")).lower() == "false":
                        continue
                    if raw.get("printer_model") != model:
                        continue
                    try:
                        flat = self.flat("machine", name, False, vendor)
                    except PresetError:
                        continue
                    variant = str(flat.get("printer_variant", ""))
                    if nozzles and variant not in nozzles:
                        continue
                    found.append(self._printer_record(flat, False, vendor))
            for name in sorted(self._user["machine"]):
                try:
                    flat = self.flat("machine", name, True)
                except PresetError:
                    continue
                found.append(self._printer_record(flat, True, flat.get("_vendor")))
            self._printers = found
            self._printer_by_id = {p["id"]: p for p in found}
            return found

    def _printer_record(self, flat, user, vendor):
        nozzle = str(flat.get("printer_variant", ""))
        if not nozzle:
            nd = flat.get("nozzle_diameter")
            nozzle = str(nd[0]) if isinstance(nd, list) and nd else ""
        return {
            "id": _short_id("machine", flat["name"], user),
            "name": flat["name"],
            "model": str(flat.get("printer_model", "")) or flat["name"],
            "nozzle": nozzle,
            "bed": _bed(flat),
            "user": user,
            "vendor": vendor,
        }

    def printer(self, printer_id):
        self.printers()
        return self._printer_by_id.get(printer_id)

    # ---- options -------------------------------------------------------------------------
    def _compatible(self, preset, machine_flat):
        names = set(machine_flat.get("_chain", []))
        names.add(machine_flat["name"])
        listed = preset.get("compatible_printers") or []
        if listed:
            return bool(names.intersection(listed))
        return condition_ok(str(preset.get("compatible_printers_condition", "")), machine_flat)

    def options(self, printer_id):
        with self._lock:
            printer = self.printer(printer_id)
            if printer is None:
                raise KeyError(printer_id)
            if printer_id in self._options:
                return self._options[printer_id]
            machine = self.flat("machine", printer["name"], printer["user"], printer["vendor"])
            vendor = printer["vendor"]
            out = {}
            for kind in ("process", "filament"):
                rows = []
                pool = []
                if vendor:
                    pool += [(n, r, False) for n, r in self._vendor(vendor)[kind].items()]
                pool += [(n, r, True) for n, r in self._user[kind].items()]
                for name, raw, user in pool:
                    if not user and str(raw.get("instantiation", "true")).lower() == "false":
                        continue
                    try:
                        flat = self.flat(kind, name, user, vendor if not user else None)
                    except PresetError:
                        continue
                    if not self._compatible(flat, machine):
                        continue
                    rows.append((name, user, flat))
                out[kind] = rows
            default_process = str(machine.get("default_print_profile", ""))
            default_fil = machine.get("default_filament_profile") or []
            if isinstance(default_fil, str):
                default_fil = [default_fil]
            processes = []
            for name, user, flat in sorted(out["process"], key=lambda r: (r[1], _layer(r[2]), r[0])):
                processes.append({"id": _short_id("process", name, user), "name": name,
                                  "layer_height": str(flat.get("layer_height", "")), "user": user, "default": False,
                                  "infill": _percent(flat.get("sparse_infill_density")),
                                  "walls": _int(flat.get("wall_loops"), 2),
                                  "supports": str(flat.get("enable_support", "0")) in ("1", "true"),
                                  "brim": str(flat.get("brim_type", "no_brim")) not in ("no_brim", "")})
            if processes:
                pick = next((p for p in processes if p["name"] == default_process), None)
                if pick is None:
                    pick = next((p for p in processes if p["layer_height"] == "0.2"), processes[0])
                pick["default"] = True
            filaments = []
            for name, user, flat in sorted(out["filament"], key=lambda r: (r[1], r[0])):
                colour = flat.get("default_filament_colour") or flat.get("filament_colour") or [""]
                colour = colour[0] if isinstance(colour, list) and colour else str(colour or "")
                ftype = flat.get("filament_type") or [""]
                ftype = ftype[0] if isinstance(ftype, list) and ftype else str(ftype)
                filaments.append({"id": _short_id("filament", name, user), "name": name, "type": ftype,
                                  "colour": colour if re.fullmatch(r"#[0-9A-Fa-f]{6}", colour or "") else "",
                                  "user": user, "default": False})
            if filaments:
                pick = next((f for d in default_fil for f in filaments if f["name"] == d), None)
                if pick is None:
                    pick = (next((f for f in filaments if f["type"] == "PLA" and ("Generic" in f["name"] or "Basic" in f["name"])), None)
                            or next((f for f in filaments if f["type"] == "PLA"), filaments[0]))
                pick["default"] = True
            result = {"processes": processes, "filaments": filaments}
            self._options[printer_id] = result
            return result

    def resolve_choice(self, printer_id, process_id, filament_id):
        """Return (machine_flat, process_flat, filament_flat) for ids from the client."""
        printer = self.printer(printer_id)
        if printer is None:
            raise PresetError("That printer is not available.")
        options = self.options(printer_id)
        proc = next((p for p in options["processes"] if p["id"] == process_id), None)
        fil = next((f for f in options["filaments"] if f["id"] == filament_id), None)
        if proc is None:
            raise PresetError("That quality preset does not fit the chosen printer.")
        if fil is None:
            raise PresetError("That filament does not fit the chosen printer.")
        vendor = printer["vendor"]
        machine = self.flat("machine", printer["name"], printer["user"], vendor)
        process = self.flat("process", proc["name"], proc["user"], None if proc["user"] else vendor)
        filament = self.flat("filament", fil["name"], fil["user"], None if fil["user"] else vendor)
        return machine, process, filament


def _percent(value):
    try:
        return int(float(str(value).strip().rstrip("%")))
    except ValueError:
        return 15


def _int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _layer(flat):
    try:
        return float(flat.get("layer_height", 0))
    except (TypeError, ValueError):
        return 0.0


# ---- overrides and writing ---------------------------------------------------------------
BRIM_VALUES = {"no_brim", "auto_brim", "outer_only", "inner_only", "outer_and_inner", "brim_ears"}


def apply_overrides(process, overrides):
    """Return a copy of the process preset with validated quick settings applied."""
    out = dict(process)
    overrides = overrides or {}
    if "enable_support" in overrides:
        out["enable_support"] = "1" if overrides["enable_support"] else "0"
    if overrides.get("sparse_infill_density") is not None:
        text = str(overrides["sparse_infill_density"]).strip().rstrip("%")
        try:
            value = int(float(text))
        except ValueError:
            raise PresetError("Infill must be a number from 0 to 100.")
        if not 0 <= value <= 100:
            raise PresetError("Infill must be a number from 0 to 100.")
        out["sparse_infill_density"] = "%d%%" % value
    if overrides.get("wall_loops") is not None:
        try:
            walls = int(overrides["wall_loops"])
        except (TypeError, ValueError):
            raise PresetError("Walls must be a whole number from 1 to 20.")
        if not 1 <= walls <= 20:
            raise PresetError("Walls must be a whole number from 1 to 20.")
        out["wall_loops"] = str(walls)
    if overrides.get("brim_type") is not None:
        if overrides["brim_type"] not in BRIM_VALUES:
            raise PresetError("That brim type is not supported.")
        out["brim_type"] = overrides["brim_type"]
    if overrides.get("layer_height") not in (None, ""):
        try:
            layer = float(overrides["layer_height"])
        except (TypeError, ValueError):
            raise PresetError("Layer height must be a number.")
        if not 0.04 <= layer <= 1.2:
            raise PresetError("Layer height must be between 0.04 and 1.2 mm.")
        out["layer_height"] = ("%.2f" % layer).rstrip("0").rstrip(".")
    return out


def write_preset(flat, kind, dest_dir, filename, colour=None):
    """Write a self-contained preset JSON the CLI accepts; returns the path."""
    data = {k: v for k, v in flat.items() if not k.startswith("_") and k not in DROP_KEYS}
    data["type"] = kind
    data["from"] = flat.get("from", "system")
    id_key = {"machine": "printer_settings_id", "process": "print_settings_id", "filament": "filament_settings_id"}[kind]
    data[id_key] = data["name"]
    data.setdefault("version", "2.4.0.0")
    if kind == "filament" and colour:
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", colour):
            raise PresetError("The colour must look like #80e7bb.")
        data["default_filament_colour"] = [colour]
        data["filament_colour"] = [colour]
    path = os.path.join(dest_dir, filename)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1)
    return path
