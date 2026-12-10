# PlateCycler integration

I use this to queue prints on my A1 without exporting files or opening a
separate converter. Slice the project, set the cooldown and batch options,
then print through Orca’s usual printer dialog.

- [Installation](docs/installation.md)
- [Print settings](docs/printing.md)
- [Testing and remaining work](docs/testing.md)

## Files

- `plugin/` — Python plugin. Keep its filename when installing it.
- `launcher/` — source for the portable Windows launcher.
- `tests/` — plugin tests and test fixtures.
- `docs/` — guides, build details and test results.
- `templates/` — model-specific Chitu swap data.
- `demo/` — editable video project and footage.
- `patches/` — native integration patch for the original upstream version.

Use the included Orca build for the complete Slice/Print workflow. Installing
the Python file into stock OrcaSlicer does not add the native buttons.

Built by Nikitas Misenko / 3DPRINTICA.
