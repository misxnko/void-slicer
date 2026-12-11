# Void Remote

Slice with Void Slicer on your PC from your phone. The PC does the slicing with the real
engine (`orca-slicer.exe`); the phone gets a touch web page served by a small local server.
Python standard library only. Nothing here talks to a printer.

## Run

Use the Python bundled with Void Slicer:

    python\python.exe tools\void-remote\server.py ^
      --application "<Void Slicer folder>" ^
      --profile "<Void Slicer UserData folder>" ^
      --workspace "<a folder for jobs, inbox and pairing>" ^
      [--browse <folder>]... [--host 0.0.0.0] [--port 8765]

The console prints a 6-digit pairing code and the address to open on the phone (same Wi-Fi).
Enter the code once; the phone stays paired (hashed tokens in `<workspace>\paired.json`).
On iPhone, use Share > Add to Home Screen for an app-style icon.

- `--profile` is only read. Printers, quality and filament presets come from the system presets
  of the models enabled in `OrcaSlicer.conf` plus your own user presets, flattened here because
  the slicer CLI is given self-contained files.
- Every job runs `orca-slicer.exe` with `--datadir` inside its own job folder, so nothing is written
  to your Void Slicer profile.
- `--browse` (repeatable) picks the PC folders the "PC files" tab shows. Default: Desktop,
  Documents, Downloads, plus `<workspace>\inbox`. Browsing is read-only and limited to those folders.
- "Just send to PC" saves phone files into `<workspace>\inbox` without slicing. Only inbox files can be deleted.

## Safety

Pairing code with lockout (5 wrong tries per 5 minutes per address), HttpOnly SameSite=Strict cookie,
`X-Void-Remote` header on every state-changing request, Host header must be an IP or localhost.
There is no HTTPS: use it on a network you trust. Windows Firewall must allow the port on private networks
(this tool does not change firewall rules).

## Tests

    cd tools\void-remote
    python -B -m unittest discover -s tests
