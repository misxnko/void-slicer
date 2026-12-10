# Installation

This Windows review build includes the plugin and both model templates.
It runs as a separate copy of OrcaSlicer and stores its settings in `Data`.

1. Extract the whole Windows ZIP to a writable folder, such as Documents.
2. Open **Start PlateCycler.exe**.
3. Select the A1 or A1 mini profile that matches your printer and kit.
4. Connect your printer in Orca’s **Device** page. Install Orca’s usual networking
   component if the app requests it.
5. Open your project and choose **Slice for PlateCycler** from the Slice menu.
   For one bed, choose **Slice current plate for PlateCycler** instead.
6. When slicing finishes, click **Print with PlateCycler**, check your settings
   and send the batch.

To save a batch offline, slice for PlateCycler, then use the arrow next to
**Print with PlateCycler** and choose **Save PlateCycler file?**. Choose the
plate range, queue loops, cooling time and whether to eject the last plate.
Void Slicer saves a `.gcode.3mf` print package without selecting or connecting
to a printer.

The normal A1 options and AMS mapping stay in the print dialog. The final Print
click sends the batch; a successful send closes the dialog and returns to Prepare.

You do not need PlateCycler.exe or a separate connection for the plugin. This
build is based on OrcaSlicer 2.5.0-beta. The native integration is part of the
included app, so copying only the Python file into another Orca version will
not give you the complete workflow.

This is an unsigned review build. Public distribution of the Chitu template
data has not yet been agreed. Keep the supplied licenses and source available
when sharing the software under their terms.
