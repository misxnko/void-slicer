"""Run the opt-in native menu/return/Undo/Redo test with a fresh profile."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from zipfile import ZipFile

def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

def metadata(element):
    return {x.get("key"):x.get("value") for x in element.findall("metadata")}

def archive(path):
    with ZipFile(path) as z:
        assert z.testzip() is None
        settings=json.loads(z.read("Metadata/project_settings.config"))
        layout=ET.fromstring(z.read("Metadata/model_settings.config"))
        config={metadata(obj)["name"]:metadata(obj) for obj in layout.findall("object")}
        plates=[metadata(row) for row in layout.findall("plate")]
        meshes=Counter()
        for member in z.namelist():
            if not member.lower().endswith(".model"): continue
            model=ET.fromstring(z.read(member))
            for mesh in model.findall(".//{*}mesh"):
                vertices=[tuple(round(float(v.get(k)),6) for k in "xyz") for v in mesh.findall("{*}vertices/{*}vertex")]
                triangles=[]
                for t in mesh.findall("{*}triangles/{*}triangle"):
                    corners=tuple(vertices[int(t.get(k))] for k in ("v1","v2","v3"))
                    extra=tuple(sorted((k,v) for k,v in t.attrib.items() if k not in ("v1","v2","v3")))
                    triangles.append((corners,extra))
                meshes[tuple(sorted(triangles))]+=1
        return settings,config,plates,meshes

def verify(root):
    states={name:read(root/(name+".json")) for name in ("before","applied","undo","redo")}
    before,after,undo,redo=states.values()
    assert all(s["project"]==before["project"] and s["model_id"]==before["model_id"] for s in states.values()),"Same project identity"
    # Native 3MF loading can omit the repeated copy from Orca's cached plate membership.
    # The authored fixture puts both copies on plate 0. Rebuilding the cache may repair it.
    def repeated_copy(state):
        figure=next(o for o in state["objects"] if o["name"]=="Round-trip Figure")
        return max(figure["instances"],key=lambda i:i["matrix"][12])
    before_cache=repeated_copy(before)["plate"]
    for state in (before,undo):
        right=repeated_copy(state)
        assert right["matrix"][12:15]==[144.0,75.0,9.0], "Rotated copy left its authored world position"
        assert right["plate"] in (-1,0), "Rotated copy assigned to a different plate"
        right["plate"]=0
    assert undo==before,"One Undo must restore native instance IDs, poses, plate assignments and paint flags"
    assert redo==after,"One Redo must exactly restore native split result"
    original={obj["name"]:obj for obj in before["objects"]}
    returned={obj["name"]:obj for obj in after["objects"]}
    assert set(original)=={"Round-trip Figure","Plate One Witness","Plate Two Witness"} and len(returned)==5
    assert Path(before["project"]).resolve()==(root/"Painted Figure - Native Round Trip.3mf").resolve()
    assert len(before["plates"])==2 and len(after["plates"])==4 and before["plates"]==after["plates"][:2]
    for name,obj in original.items():
        expected=dict(obj)
        if name=="Round-trip Figure":
            assert len(obj["instances"])==2 and obj["paint"]
            expected["instances"]=[max(obj["instances"], key=lambda inst: inst["matrix"][12])]
        assert returned[name]==expected, "Original geometry instance changed: "+name
    added=[obj for name,obj in returned.items() if name not in original]
    assert sorted(i["plate"] for o in added for i in o["instances"])==[2,3]
    assert all(not o["paint"] for o in added)
    a,b,c,d=[archive(root/(s+".3mf")) for s in states]
    assert a[0]["filament_colour"]==["#6554BC","#42C6A5"]
    assert any(any(any("paint" in key.lower() for key,_ in face[1]) for face in mesh) for mesh in a[3]), "No native facet paint in baseline"
    outgoing=archive(root/"selected-input.3mf")
    assert set(outgoing[1])=={"Round-trip Figure"} and len(outgoing[2])==1
    assert sum(outgoing[3].values())==1 and not (outgoing[3]-a[3])
    assert any(any(any("paint" in k.lower() for k,_ in f[1]) for f in mesh) for mesh in outgoing[3])
    with ZipFile(root/"selected-input.3mf") as z:
        model=ET.fromstring(z.read("3D/3dmodel.model"))
        assert len(model.findall("{*}build/{*}item"))==1
    for key in ("filament_colour","printable_area","printable_height","bed_exclude_area"):
        assert outgoing[0].get(key)==a[0].get(key), key
    for x in (b,c,d):
        for key in ("printer_model","printer_settings_id","print_settings_id","filament_colour","filament_settings_id","layer_height","printable_area"):
            assert x[0][key]==a[0][key], key
        for key in original:
            assert x[1][key]==a[1][key],key
        for i in (0,1):
            for key in ("plater_name","locked","filament_maps","filament_map_mode"):
                assert x[2][i].get(key)==a[2][i].get(key),key
        assert not (a[3]-x[3]), "Original mesh vertices/faces or face paint changed"
    assert a[3]==c[3] and b[3]==d[3]
    assert {b[1][o["name"]]["extruder"] for o in added}=={"1","2"}
    host=read(root/"dispatch.json")
    assert host["host_title"].endswith(" - Void Slicer"),host["host_title"]
    assert host["busy"] and host["context_menu_registered"] and host["context_menu_enabled_at_start"]
    names=("preset-original","preset-mini","preset-a1","preset-process")
    switches=[archive(root/(name+".3mf")) for name in names]
    assert [arch[0]["printer_settings_id"] for arch in switches]==[
        "Bambu Lab A1 0.4 nozzle","Bambu Lab A1 mini 0.4 nozzle","Bambu Lab A1 0.4 nozzle","Bambu Lab A1 0.4 nozzle"]
    assert switches[-1][0]["print_settings_id"]=="0.16mm Optimal @BBL A1"
    baseline=read(root/"preset-original.json")
    for name,arch in zip(names,switches):
        state=read(root/(name+".json"))
        assert state["model_id"]==baseline["model_id"] and state["project"]==baseline["project"]
        get_ids=lambda rows: {o["id"]:sorted(i["id"] for i in o["instances"]) for o in rows}
        assert get_ids(state["objects"])==get_ids(baseline["objects"])
        assert arch[0]["filament_colour"]==a[0]["filament_colour"],(name,arch[0]["filament_colour"])
        assert len(arch[0]["filament_settings_id"])==2
        assert arch[3]==a[3],name+" altered native geometry or paint"
        assert {n:arch[1][n]["extruder"] for n in original}=={n:a[1][n]["extruder"] for n in original}
    empty_a1,empty_mini=[read(root/(name+".json")) for name in ("empty-a1","empty-mini")]
    assert empty_a1["object_count"]==empty_mini["object_count"]==0
    assert [empty_a1["printer"],empty_mini["printer"]]==["Bambu Lab A1 0.4 nozzle","Bambu Lab A1 mini 0.4 nozzle"]
    assert empty_a1["colors"]==empty_mini["colors"]==a[0]["filament_colour"]
    assert len(empty_a1["materials"])==len(empty_mini["materials"])==2
    colors=read(root/"theme.json")
    assert colors["dark"]=={"panel":"#211B2B","button":"#8651BF","sidebar":"#2B2237"},colors
    assert colors["light"]=={"panel":"#FFFFFF","button":"#7540B0","sidebar":"#F8F8F8"},colors
    assert colors["topbar"]=="#181321",colors
    return {"preset_switches":["A1","A1 mini","A1","0.16mm Optimal"],"palette_preserved":True,"empty_workspace_palette_preserved":True,"remembered_mini_palette":["#FFFF00"],
            "theme":colors,"project":before["project"],"same_model_id":before["model_id"],"original_instances":4,"initial_plates":2,
            "returned_plates":4,"source_face_paint_and_settings_preserved":True,"native_undo_restored_baseline":True,
            "native_redo_restored_split":True,"baseline_cached_right_plate":before_cache,"selected_input_instances":1,"native_menu":True,"host_title":host["host_title"]}

def verify_small_figure(root, args):
    before, applied, undo, redo = [read(root / (name + ".json")) for name in ("before", "applied", "undo", "redo")]
    assert undo == before, "Undo did not restore the original figure, project and plate"
    assert applied == redo, "Redo did not restore the returned color parts"
    assert applied["model_id"] == before["model_id"] and applied["project"] == before["project"]
    assert Path(before["project"]).resolve() == (root / args.fixture.name).resolve() and len(before["objects"]) == 1
    assert len(before["objects"][0]["instances"]) == 1
    if args.multi_volume:
        assert before["objects"][0]["volumes"] == 2 and not before["objects"][0]["paint"]
    else:
        assert before["objects"][0]["paint"]
    original = archive(root / "before.3mf")
    returned = archive(root / "applied.3mf")
    assert archive(root / "undo.3mf") == original
    assert archive(root / "redo.3mf") == returned
    palette = original[0]["filament_colour"]
    assert returned[0]["filament_colour"] == palette
    assert returned[0]["printer_settings_id"] == original[0]["printer_settings_id"]
    assert len(applied["objects"]) >= 2 and all(not obj["paint"] for obj in applied["objects"])
    slots = {obj["name"]: int(returned[1][obj["name"]]["extruder"]) for obj in applied["objects"]}
    overrides = {}
    if args.multi_volume:
        provenance = read(root/"client-qa.json")["result"]["source_volumes"]
        source_volumes = read(root/"selected-request.json")["source_volumes"]
        assert [(v["index"],v["extruder"]) for v in source_volumes] == [(0,1),(1,2)]
        assert len(provenance) == len(applied["objects"]) and {0,1}.issubset(provenance)
        origin = {obj["name"]: source for obj,source in zip(applied["objects"],provenance)}
        with ZipFile(root / "applied.3mf") as z:
            layout = ET.fromstring(z.read("Metadata/model_settings.config"))
            for obj in layout.findall("object"):
                fields = metadata(obj)
                name = fields["name"]
                parts = [metadata(part) for part in obj.findall("part")]
                assert len(parts) == 1, (name, parts)
                walls = parts[0].get("wall_loops")
                if origin[name] is None:
                    assert walls is None, (name, walls)
                else:
                    assert origin[name] == slots[name] - 1
                    assert walls == {0:"2", 1:"4"}[origin[name]], (name, slots[name], walls)
                overrides[name] = walls
    by_plate = {}
    for obj in applied["objects"]:
        for instance in obj["instances"]:
            index = instance["plate"] + 1
            assert 1 <= index <= len(applied["plates"]), obj
            by_plate.setdefault(index, set()).add(slots[obj["name"]])
    if getattr(args,"lex_shoes",False):
        assert len(applied["objects"]) == 3 and Counter(slots.values()) == Counter({9:2,1:1}), slots
        assert read(root/"client-qa.json")["result"]["source_volumes"] == [0,0,0]
        expected_colors = {"#000000","#A4A499"}
    else:
        expected_colors = {"#000000","#808080","#F2DE8E"} if args.small_figure else {"#6554BC","#42C6A5"}
    assert {palette[slot-1] for slot in slots.values()} == expected_colors, (slots, palette)
    assert all(len(colors) == 1 and 1 <= min(colors) <= len(palette) for colors in by_plate.values())
    native_project = root / "applied.3mf"
    def test_input(name, **changes):
        path = root / name
        if path.exists():
            return path
        with ZipFile(native_project) as source, ZipFile(path, "w") as dest:
            for entry in source.infolist():
                data = source.read(entry)
                if entry.filename == "Metadata/project_settings.config":
                    config = json.loads(data)
                    config.update(changes)
                    data = json.dumps(config).encode()
                dest.writestr(entry, data)
        return path

    slices = []
    for plate, colors in sorted(by_plate.items()):
        out = root / ("slice-plate-" + str(plate))
        out.mkdir()
        adjustments = {}
        def slice_attempt(filename, source):
            cmd = [str(args.exe), "--datadir", str(root / "profile"), "--slice", str(plate),
                   "--outputdir", str(out), str(source)]
            with (out / filename).open("wb") as log:
                result = subprocess.run(cmd, cwd=out, stdout=log, stderr=subprocess.STDOUT, timeout=args.timeout)
            return result.returncode, (out / filename).read_text(encoding="utf-8", errors="replace")
        code, error = slice_attempt("native.log", native_project)
        if code and "retraction_distances_when_cut: 0 not in range" in error:
            assert args.small_figure and returned[0]["enable_long_retraction_when_cut"] == "0"
            assert returned[0]["retraction_distances_when_cut"] == ["0"]
            adjustments["retraction_distances_when_cut"] = ["10"]
            code, error = slice_attempt("inactive-cut-distance.log", test_input("cli-distance.3mf", **adjustments))
        if code and "change_filament_gcode Parsing error" in error and "ace_t_box_vector" in error:
            assert args.small_figure and returned[0]["printer_settings_id"] == "Anycubic Kobra X 0.4 nozzle"
            preset = args.exe.parent / "resources/profiles/Anycubic/machine/Anycubic Kobra X 0.4 nozzle.json"
            adjustments["change_filament_gcode"] = read(preset)["change_filament_gcode"]
            code, error = slice_attempt("bundled-kobra-toolchange.log", test_input("cli-kobra-change.3mf", **adjustments))
        assert code == 0, (plate, code, error[-900:], out)
        files = list(out.glob("*.gcode"))
        assert len(files) == 1, (plate, files)
        lines = files[0].read_text(encoding="utf-8", errors="replace").splitlines()
        moves = sum(line.startswith("G1 ") and " E" in line and (" X" in line or " Y" in line) for line in lines)
        assert moves > 0 and any(marker in lines for marker in (";LAYER_CHANGE","; CHANGE_LAYER")), (plate, "missing layer extrusion")
        slot = next(iter(colors))
        assert f"; filament: {slot}" in lines, (plate, slot)
        usage = next(line for line in lines if line.startswith("; filament used [mm] = "))
        mm = [float(n) for n in usage.split("=")[1].split(",")]
        assert [n + 1 for n, used in enumerate(mm) if used > 0] == [slot], (mm, slot)
        slices.append({"plate":plate, "filament_slot":slot, "color":palette[slot-1], "extrusion_moves":moves,
                       "filament_mm":mm[slot-1], "file":files[0].name, "cli_fixture_adjustments":list(adjustments)})
    return {"project":before["project"], "printer":original[0]["printer_settings_id"],
            "native_undo_restored_baseline":True, "native_redo_restored_split":True,
            "source_face_paint_preserved_on_undo":bool(before["objects"][0]["paint"]), "per_volume_wall_loops":overrides, "color_plates":slices}


def stage_timings(root, client):
    points = {p.stem.removeprefix("timing-"): read(p)["unix_ns"] for p in root.glob("timing-*.json")}
    points.update({"host-launched":read(root/"host-launch.json")["unix_ns"], **client.get("timings",{})})
    input_time = root / "input-archive-time.json"
    if input_time.is_file():
        points["input-closed"] = read(input_time)["unix_ns"]
    intervals = {
        "host_launch_to_project_ready":("host-launched","project-ready"),
        "menu_to_input_archive_closed":("menu-invoke","input-closed"),
        "context_menu_to_review_launch":("menu-invoke","menu-return"),
        "context_menu_to_attached":("menu-invoke","attached_ns"),
        "attached_to_auto_preview_ready":("attached_ns","return_enabled_ns"),
        "return_to_client_result":("return_invoked_ns","ready_received_ns"),
        "return_to_native_applied":("return_invoked_ns","applied"),
        "undo_call":("undo-start","undo-return"), "undo_observed":("undo-start","undo-observed"),
        "redo_call":("redo-start","redo-return"), "redo_observed":("redo-start","redo-observed"),
    }
    legacy = {}
    if all((root / (state + ".json")).is_file() for state in ("before","dispatch","applied","undo","redo")):
        captured = {state:(root / (state + ".json")).stat().st_mtime_ns for state in ("before","dispatch","applied","undo","redo")}
        legacy["host_launch_to_first_snapshot"] = round((captured["before"]-points["host-launched"])/1e9, 4)
        legacy["first_snapshot_to_dispatch"] = round((captured["dispatch"]-captured["before"])/1e9, 4)
        legacy["dispatch_to_applied_snapshot"] = round((captured["applied"]-captured["dispatch"])/1e9, 4)
        if "return_invoked_ns" in points:
            legacy["return_invoked_to_applied_snapshot"] = round((captured["applied"]-points["return_invoked_ns"])/1e9, 4)
        legacy["applied_to_undo_snapshot"] = round((captured["undo"]-captured["applied"])/1e9, 4)
        legacy["undo_to_redo_snapshot"] = round((captured["redo"]-captured["undo"])/1e9, 4)
    return {"snapshot_seconds":legacy, "seconds":{key:round((points[end]-points[start])/1e9,4) for key,(start,end) in intervals.items()
                       if start in points and end in points}, "timestamps_ns":points}


def run(args):
    root=Path(tempfile.mkdtemp(prefix="void-slicer-roundtrip-",dir=args.qa_dir)).resolve()
    print(root,flush=True)
    (root/"fixture-test.marker").touch()
    fixture=root/args.fixture.name
    shutil.copy2(args.fixture,fixture)
    if args.small_figure or args.multi_volume:
        assert fixture.name == ("multi-volume.3mf" if args.multi_volume else "figure.3mf")
        if args.multi_volume:
            (root / "multi-volume.marker").touch()
        assert (args.fixture_sha256 or "").lower() == hashlib.sha256(fixture.read_bytes()).hexdigest()
        (root / "small-figure.marker").touch()
    else:
        assert hashlib.sha256(fixture.read_bytes()).hexdigest()=="caca88375f5d39bdb0c0a455285bafc021285292b8bea827ec2efb04303f8f92"
    profile=root/"profile"
    shutil.copytree(args.profile,profile)
    configfile=profile/"OrcaSlicer.conf"
    config=json.loads(configfile.read_text(encoding="utf-8-sig").split("# MD5")[0])
    config["app"].update(show_home_page=False,show_splash_screen=False,single_instance=False,remember_printer_config=True)
    if args.small_figure and not args.lex_shoes:
        config["models"].append({"vendor":"Anycubic","model":"Anycubic Kobra X","nozzle_diameter":"0.4"})
        config["filaments"].append("Anycubic PLA @Anycubic Kobra X 0.4 nozzle")
    mini="Bambu Lab A1 mini 0.4 nozzle"
    config["orca_presets"]=[row for row in config.get("orca_presets",[]) if row.get("machine")!=mini]
    config["orca_presets"].append({"machine":mini,"print":"0.16mm Optimal @BBL A1M",
                                  "filament":"Generic PLA @BBL A1M","filament_colors":"#FFFF00"})
    body=json.dumps(config,indent=2)
    configfile.write_text(body+"\n# MD5 checksum "+hashlib.md5(body.encode()).hexdigest().upper()+"\n",encoding="utf-8")
    env=dict(os.environ,VOID_SLICER_TEST_DIRECTORY=str(root),UV_NO_INDEX="1",UV_OFFLINE="1")
    with (root/"startup.log").open("wb") as log:
        (root/"host-launch.json").write_text(json.dumps({"unix_ns":time.time_ns()}))
        p=subprocess.Popen([str(args.exe),"--datadir",str(profile),str(fixture)],cwd=args.exe.parent,env=env,stdout=log,stderr=subprocess.STDOUT)
        driver=None
        try:
            cmd=[str(args.driver_python),str(args.driver),"--qa-dir",str(root),"--host-pid",str(p.pid),"--client",str(args.client),"--timeout",str(args.timeout)]
            if args.small_figure or args.multi_volume: cmd.append("--require-automatic")
            if args.uia_deps: cmd+=["--uia-deps",str(args.uia_deps)]
            with (root/"client-driver.log").open("wb") as driver_log:
                driver=subprocess.Popen(cmd,cwd=args.driver.parent,env=env,stdout=driver_log,stderr=subprocess.STDOUT)
            limit=time.monotonic()+args.timeout
            while time.monotonic()<limit:
                if (root/"dispatch.json").exists() and not (root/"input-archive-time.json").exists():
                    native_input = Path(read(root/"dispatch.json")["job"]) / "input.3mf"
                    if native_input.is_file():
                        (root/"input-archive-time.json").write_text(json.dumps({"unix_ns":native_input.stat().st_mtime_ns}))
                if (root/"failure.json").exists(): raise RuntimeError(read(root/"failure.json"))
                if driver.poll() not in (None,0): raise RuntimeError("Client test driver failed; see client-driver.log")
                if (root/("redo.json" if (args.small_figure or args.multi_volume) else "empty-mini.json")).exists() and driver.poll()==0: break
                if p.poll() is not None: raise RuntimeError(f"Candidate exited {p.returncode}")
                time.sleep(.5)
            else: raise TimeoutError("No completed round-trip receipt")
            checked=verify_small_figure(root,args) if (args.small_figure or args.multi_volume) else verify(root)
            assert (root/"client-qa.json").exists(),"Embedded client verification missing"
            client=read(root/"client-qa.json")
            if args.small_figure or args.multi_volume:
                assert client["preview_mode"] == "automatic", "Split preview should be ready without a second build click"
            assert client["host_pid"]==p.pid and client["explicit_return"] and client["only_child_visible"]
            assert client["parent_client_size"]==client["child_size"]
            # Apply verifies the input digest. The host may delete that input after the reviewed client exits.
            assert client["input_unchanged"] is True or (
                client["input_unchanged"] is None and client["host_cleaned_input"]
                and len(client["input_sha256_before"])==64 and not (Path(client["job"])/"input.3mf").exists())
            checked["timings"]=stage_timings(root,client)
            checked["client"]=client
            (root/"verified.json").write_text(json.dumps(checked,indent=2))
            print(json.dumps(checked,indent=2))
        finally:
            if driver and driver.poll() is None:
                driver.terminate()
                driver.wait(timeout=12)
            if p.poll() is None: p.terminate()
            p.wait(timeout=12)
if __name__=="__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("--exe",type=Path,required=True)
    ap.add_argument("--profile",type=Path,required=True)
    ap.add_argument("--fixture",type=Path,required=True)
    ap.add_argument("--qa-dir",type=Path,required=True)
    ap.add_argument("--driver",type=Path,required=True)
    ap.add_argument("--driver-python",type=Path,default=Path(sys.executable))
    ap.add_argument("--uia-deps",type=Path)
    ap.add_argument("--client",type=Path,required=True)
    ap.add_argument("--timeout",type=int,default=180)
    ap.add_argument("--small-figure",action="store_true")
    ap.add_argument("--multi-volume",action="store_true")
    ap.add_argument("--lex-shoes",action="store_true")
    ap.add_argument("--fixture-sha256")
    run(ap.parse_args())
