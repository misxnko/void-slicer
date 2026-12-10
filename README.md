# PlateCycler for OrcaSlicer

Print PlateCycler batches from OrcaSlicer, using the normal printer connection,
AMS mapping and print settings. Built by **3DPRINTICA**.

## Using the app

Download the Windows build from the [private review release](https://github.com/misxnko/platecycler-orcaslicer/releases).
Extract it and run **Start PlateCycler.exe**.

1. Open your project and select the correct printer profile.
2. Choose **Slice for PlateCycler** from the Slice dropdown.
   To repeat just one bed, choose **Slice current plate for PlateCycler**.
3. Click **Print with PlateCycler**.
4. Choose your printer, AMS slots, cooldown and batch settings, then print.

The plugin and templates are included. On my PC, the **PlateCycler Orca.exe**
Desktop launcher opens the working copy with my saved printer connection.

[Installation](platecycler/docs/installation.md) · [Print settings](platecycler/docs/printing.md) · [Testing](platecycler/docs/testing.md)

## Source

This is a modified **OrcaSlicer 2.5.0-beta** build, based on upstream commit
`345efec64c7b95a05ce5cf96df0dde66a158835c`. The native changes are already applied.
Use `build_win.bat` to build the dependencies and slicer in Release mode. The
source download includes the dependency inputs used for the review build.

The [platecycler](platecycler/) folder contains the plugin, tests, documentation,
model templates and demo project. The rest is the modified OrcaSlicer source.
See [OrcaSlicer’s original README](README.upstream.md) for its build
and project documentation.

## Current status

The A1 workflow has been tested on my setup. A1 mini conversion has passed
software checks; testing on an actual mini is still needed. This repository
and its review downloads remain private while template distribution is
discussed with Chitu.

OrcaSlicer and the native changes use the included AGPL-3.0 license. The Python
plugin carries its MIT license. Chitu templates have separate terms.

Nikitas Misenko · 3DPRINTICA · Patras, Greece
