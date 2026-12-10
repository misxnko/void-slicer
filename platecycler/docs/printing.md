# Print settings

## Repeat one plate

Select the bed you want to print, then choose **Slice current plate for
PlateCycler** from the top-right Slice dropdown. Orca slices only that bed.
Click **Print with PlateCycler** and set **Repeat plate** to the total number
of prints you want. A value of 5 makes five prints, including the first.
You do not need to duplicate the bed or slice the other project plates.

Cooling, ejecting the last plate, AMS mapping and the normal printer options
stay in the same dialog. The selected bed is fixed for this job; choose the
Slice action again to use a different bed.

## Print several plates

**Cooling minutes** sets the timed wait between prints before the plate change.
Zero skips that wait. Choose a value that suits your material and build plate.

**Print plates** chooses a range in project order. For an eight-plate project,
choose 1 to 4 to print only the first four plates. The AMS dialog shows only the
colors used by those plates; each batch can use up to four different filaments.

**Finish this batch** ends the job after the selected range.

**Pause between batches** also ends the current job, then remembers the next
group in Orca. For example, after sending 1 to 4, the next dialog starts at 5 to 8.
Wait for the printer to finish, replace the filaments, and click **Print with
PlateCycler** again. Review the new AMS mapping before printing. Orca never sends
the next group automatically. The remembered position lasts for this slicing
session; slicing for PlateCycler again starts a new queue. If you edit or replace
the project between batches, slice again and choose the range you want.

**Queue loops** repeats the selected range. A two-plate range with two loops
makes four prints. Load enough physical plates for the batch.
If you select only one plate in this range, Queue loops also repeats just
that plate. **Repeat plate** is the clearer name used by the current-plate path.

**Eject last plate** also ejects the final plate when the queue finishes.

AMS colors, bed leveling, flow calibration and the other supported printer
options work through Orca’s normal print dialog.

Start with a small two-plate job when testing a new printer or kit. Check the
feeder and bed, and watch the first plate change.

## Duplicate a prepared plate

Click the copy icon beside **Add plate** in the Prepare toolbar. Its tooltip is
**Duplicate plate for PlateCycler**. The same command, with an icon and text,
is available when you right-click a plate, and in the Edit menu.

Each click adds one new plate and selects it. Click again for a third plate,
and so on, up to Orca's 36-plate limit. The command preserves the layout, object
and volume settings, painted colors, plate overrides and wipe-tower position.
It copies only instances on the chosen plate. The new plate is editable and must
be sliced; it does not reuse stale G-code. Use Undo to remove an accidental copy.

## Troubleshooting

**The PlateCycler buttons are missing:** open the included app with
`Start PlateCycler.exe`. Your ordinary Orca shortcut opens another build.

**No printer is listed:** connect it in Orca’s Device page. The review package
starts with a fresh profile and has no saved account or LAN access code.

**The printer is busy or its status is out of date:** wait for a current ready
status, then refresh. The integration does not automatically resend a print-start
command after an uncertain response.

**The kit or template does not match:** stop and check the selected printer.
The A1 and A1 mini use different swap templates.

When reporting a problem, include the app version, printer model, firmware,
kit version and exact error. A screenshot helps. Keep access codes and account
tokens out of the report.
