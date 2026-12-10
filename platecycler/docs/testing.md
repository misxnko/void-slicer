# Chitu review 0.13.1

This package replaces the installed templates with the A1.gcode and A1mini.gcode
files supplied by Chitu through Nikitas on 13 November 2026. Only line endings
are normalized; movement commands and comments are preserved. Template hashes
are recorded in templates/provenance.json. The A1 commands match the previous
sequence. The mini sequence changes movements, speeds, waits and final position.

All 135 Python tests passed. Native A1 and A1 mini slicing each generated a
five-print package containing the supplied sequence and a matching G-code MD5.
No printer was connected or operated. This is software validation; physical
clearance, plate pickup and seating still need Chitu's review and hardware tests.

The native executable is unchanged from version 0.13, which passed 11 targeted
C++ cases, 63 isolated native regressions and visible menu/print-dialog checks.
The earlier A1 workflow was user-tested; mini physical acceptance remains pending.

In the source download, vendor template data is omitted. For local template tests,
copy the evaluation package's Data/orca_plugins/plugin_data/PlateCycler_Orca/
swap-templates.json to source/platecycler/templates/. Public redistribution of
that template pack is pending agreement with Chitu.
