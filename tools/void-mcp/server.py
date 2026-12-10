"""Local MCP tools for Void Slicer and Void Care on Windows."""
import argparse
import json
import re
import shutil
import stat
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile

from defusedxml.ElementTree import fromstring
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations


MAX_INPUT_BYTES = 512 * 1024**2
MAX_ARCHIVE_BYTES = 2 * 1024**3
MAX_METADATA_BYTES = 4 * 1024**2
PLATE_GCODE = re.compile(r"Metadata/plate_(\d+)\.gcode\Z")


def project_entries(archive):
    entries = archive.infolist()
    if len(entries) > 10_000 or sum(item.file_size for item in entries) > MAX_ARCHIVE_BYTES:
        raise ValueError("The 3MF archive exceeds the supported size.")
    seen = set()
    for entry in entries:
        name = entry.filename
        key = name.casefold().rstrip("/")
        parts = key.split("/")
        if (key in seen or "\\" in name or ":" in name or stat.S_ISLNK(entry.external_attr >> 16)
                or any(part in {"", ".", ".."} for part in parts)):
            raise ValueError("The 3MF archive contains an invalid entry.")
        seen.add(key)
    if "3d/3dmodel.model" not in seen:
        raise ValueError("This file is missing the 3MF model.")
    return [entry.filename for entry in entries]


def sliced_plates(names):
    return sorted(int(match[1]) for name in names if (match := PLATE_GCODE.fullmatch(name)))


def run_worker(executable, args, work, seconds):
    with (work / "worker.log").open("wb") as log:
        process = subprocess.run(
            [str(executable), *map(str, args)],
            cwd=work, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            timeout=seconds, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    if process.returncode:
        raise ValueError(f"{executable.stem} stopped with exit code {process.returncode}.")


def create_server(app_dir, workspace):
    slicer = (app_dir / "orca-slicer.exe").resolve(strict=True)
    care = (app_dir / "VoidCare" / "VoidCare.exe").resolve(strict=True)
    workspace.mkdir(parents=True, exist_ok=True)
    workspace = workspace.resolve(strict=True)
    output = workspace / "Results"
    output.mkdir(exist_ok=True)
    if output.resolve() != output:
        raise ValueError("Results must be a regular folder inside the workspace.")
    server = FastMCP("Void Slicer", instructions=(
        "Use files the user places directly in the configured Projects folder. "
        "Results are local files in Results. Slice trusted projects only. "
        "Show users the sliced output for review in Void Slicer."
    ))

    def input_file(name, extension):
        if not name or Path(name).name != name or ":" in name or Path(name).suffix.lower() != extension:
            raise ValueError(f"Enter a {extension} filename from the Projects folder.")
        path = (workspace / name).resolve(strict=True)
        if path.parent != workspace or not path.is_file() or path.suffix.lower() != extension:
            raise ValueError("The input must be a file in the Projects folder.")
        if path.stat().st_size > MAX_INPUT_BYTES:
            raise ValueError("The file exceeds the 512 MB input limit.")
        return path

    def publish(path, ending):
        if output.resolve() != output:
            raise ValueError("Results must be a regular folder inside the workspace.")
        destination = output / f"{uuid4().hex}.{ending}"
        path.rename(destination)
        return destination.relative_to(workspace).as_posix()

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def inspect_project(filename: str) -> dict:
        """List plate numbers and sliced plates in a local Orca or Void Slicer 3MF."""
        with ZipFile(input_file(filename, ".3mf")) as archive:
            names = project_entries(archive)
            plates = []
            if "Metadata/model_settings.config" in names:
                info = archive.getinfo("Metadata/model_settings.config")
                if info.file_size > MAX_METADATA_BYTES:
                    raise ValueError("The project plate metadata exceeds 4 MB.")
                root = fromstring(archive.read(info))
                for plate in root.findall("plate"):
                    entry = plate.find("metadata[@key='plater_id']")
                    number = entry.get("value", "") if entry is not None else ""
                    if number.isascii() and number.isdigit() and len(number) < 6:
                        plates.append(int(number))
            return {"filename": filename, "plates": sorted(set(plates)), "sliced_plates": sliced_plates(names)}

    @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
    def slice_project(filename: str) -> dict:
        """Slice all plates in a trusted, saved 3MF using its embedded settings."""
        source = input_file(filename, ".3mf")
        with TemporaryDirectory(prefix="slice-", dir=workspace) as temp:
            work = Path(temp)
            snapshot = shutil.copyfile(source, work / "project.3mf")
            with ZipFile(snapshot) as archive:
                project_entries(archive)
            run_worker(slicer, [
                "--datadir", work / "profile", "--slice", "0", "--debug", "1",
                "--outputdir", work, "--export-3mf", "sliced.3mf", snapshot,
            ], work, 600)
            result = work / "sliced.3mf"
            with ZipFile(result) as archive:
                plates = sliced_plates(project_entries(archive))
            if not plates:
                raise ValueError("The slicer returned no toolpaths.")
            return {"file": publish(result, "gcode.3mf"), "sliced_plates": plates}

    @server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
    def make_cradle(filename: str, clearance_mm: float = 1.35) -> dict:
        """Make a separate cradle STL for a mesh in millimeters using Void Care."""
        source = input_file(filename, ".stl")
        if not 0.45 <= clearance_mm <= 4:
            raise ValueError("Clearance must be between 0.45 and 4 mm.")
        with TemporaryDirectory(prefix="cradle-", dir=workspace) as temp:
            work = Path(temp)
            snapshot = shutil.copyfile(source, work / "model.stl")
            settings = work / "settings.json"
            settings.write_text(json.dumps({"protocol": 1, "clearance_mm": clearance_mm}), encoding="utf-8")
            result = work / "cradle.stl"
            receipt = work / "result.json"
            run_worker(care, ["--make-cradle", snapshot, result, "--settings", settings, "--report", receipt], work, 300)
            report = json.loads(receipt.read_text(encoding="utf-8"))
            if report.get("protocol") != 1 or report.get("ok") is not True:
                raise ValueError("Void Care could not generate a cradle for this mesh.")
            with result.open("rb") as mesh:
                header = mesh.read(84)
                triangles = int.from_bytes(header[80:84], "little")
                if len(header) != 84 or not triangles or result.stat().st_size != 84 + 50 * triangles:
                    raise ValueError("Void Care returned an invalid STL.")
            return {
                "file": publish(result, "stl"),
                "exact_fit": report.get("exact_fit"),
                "note": report.get("note"),
            }

    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--application", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    options = parser.parse_args()
    create_server(options.application, options.workspace).run(transport="stdio")

