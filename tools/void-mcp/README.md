# Void Slicer MCP

Connect an MCP client to Void Slicer over local stdio. The server uses a saved project and a separate slicer profile for each job. Your open project, printer connection, and installed presets are independent of these jobs.

## Windows setup

1. Install Void Slicer with Void Care. The application folder should contain orca-slicer.exe and VoidCare/VoidCare.exe.
2. Create a Python virtual environment with Python 3.11 or later and install requirements.txt into it.
3. Register the Python executable as the MCP command. Pass the absolute path to server.py followed by --application, the application folder, --workspace, and your dedicated Projects folder. Use stdio transport.
4. Save the project from Void Slicer, then place the 3MF directly in Projects. For a cradle, place the source STL directly in Projects. Use a project you trust and review the resulting toolpaths in Void Slicer.

The local installation includes an MCP client settings.json file with the exact command and arguments for this computer. Merge the void-slicer entry into your client's MCP configuration and reconnect. If your client has a server setup screen, copy the command and arguments into its stdio fields.

| Tool | What it does |
| --- | --- |
| inspect_project | Lists the plate numbers and the plates that already contain G-code. |
| slice_project | Slices every plate using the settings embedded in a saved 3MF and returns a sliced 3MF. |
| make_cradle | Takes an STL and optional clearance in millimeters, then returns a cradle STL and the fit-check result. |

New files appear in Projects/Results. Input files are limited to 512 MB. In the Void Slicer interface, right-click a whole model and choose Create Cradle to add a separate PLA cradle plate.
