# Void Slicer build

One command builds Release and stages a runnable folder. PowerShell 5.1 is enough.

    powershell -NoProfile -ExecutionPolicy Bypass -File tools\void-build\build.ps1

Options: `-Clean` (wipe the build folder first), `-SkipTests`, `-Jobs N`
(default min(CPUs, 16)), `-Force` (replace an existing staged version),
`-NoStage` (build only), `-BuildDeps` / `-DepsOnly` (see below).

## Layout

The script finds everything from its own location. `Dev` is the parent of the
repository checkout (the worktree sits directly inside it).

| What | Where |
| --- | --- |
| Version (single source) | `platecycler\VERSION`, one line, e.g. `0.18.0-dev.1` |
| Dependencies | `Dev\deps-remaster` (built automatically if missing, about an hour) |
| Build tree | `Dev\build-remaster` |
| Application folder | `Dev\out\Application-<version>\` |
| Launcher (run in place) | `Dev\out\Void Slicer <version>.exe` |
| Profile seed for the launcher | `Dev\out\Data\orca_plugins\...` (plugin and swap templates) |
| PDBs | `Dev\out\symbols\<version>\` (not inside the application folder) |
| Receipt with SHA256 | `Dev\out\build-<version>.json` |
| Native tests | `Dev\build-remaster\tests\slic3rutils\Release\slic3rutils_tests.exe` |

Toolchain paths (Visual Studio Build Tools, CMake, Perl) are the variables at
the top of `build.ps1`. The script sets up the environment in its own process
and clears `GIT_CONFIG_*` first.

## Inputs that are not built here

- `deps\DL_CACHE` (git-ignored, pinned dependency downloads). Copy it from the
  original checkout (`source\deps\DL_CACHE`) into the worktree once.
- `VoidSplitter\` and `VoidCare\` are copied from the installed
  `Documents\PlateCycler\Application-0.18.0` (read only, never written).
- The PlateCycler plugin and `swap-templates.json` come from this repository.

## Behaviour to know

- If `out\Application-<version>` or the launcher exists the script refuses
  before building, unless `-Force`. The new folder is assembled as
  `Application-<version>.partial` and swapped in when complete.
- Changing `platecycler\VERSION` gives a new output folder name and a launcher
  with that assembly version and target folder.
- Re-running with no source change does not recompile; it only restages.
- `-Clean` does not touch `deps-remaster`; delete it by hand to rebuild the
  dependencies.
- It never writes to `Documents\PlateCycler`.

## Running the staged app

Always pass a throwaway profile when testing:

    out\Application-<version>\orca-slicer.exe --datadir <empty folder>
