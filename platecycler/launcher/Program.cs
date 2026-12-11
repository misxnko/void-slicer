// Copyright (c) 2026 Nikitas Misenko / 3DPRINTICA
// SPDX-License-Identifier: MIT
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Windows.Forms;
// BuildInfo (Version) and the assembly version come from platecycler/VERSION via tools/void-build/build.ps1.
[assembly: AssemblyTitle("Void Slicer")]
[assembly: AssemblyProduct("Void Slicer")]
[assembly: AssemblyCompany("3DPRINTICA")]

/// <summary>A parsed "major.minor.patch[-pre.N]" version.</summary>
internal sealed class AppVersion {
    public int Major, Minor, Patch;
    public string Pre; // null for a release

    private static readonly Regex Pattern = new Regex(
        @"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z]+(?:\.[0-9]+)?))?$", RegexOptions.CultureInvariant);

    public static AppVersion Parse(string text) {
        if (text == null) return null;
        Match m = Pattern.Match(text);
        if (!m.Success) return null;
        AppVersion v = new AppVersion();
        if (!int.TryParse(m.Groups[1].Value, out v.Major)) return null;
        if (!int.TryParse(m.Groups[2].Value, out v.Minor)) return null;
        if (!int.TryParse(m.Groups[3].Value, out v.Patch)) return null;
        v.Pre = m.Groups[4].Success ? m.Groups[4].Value : null;
        return v;
    }

    /// <summary>Negative when a ranks below b. A release ranks above its own pre-releases.</summary>
    public static int Compare(AppVersion a, AppVersion b) {
        int c = a.Major.CompareTo(b.Major);
        if (c != 0) return c;
        c = a.Minor.CompareTo(b.Minor);
        if (c != 0) return c;
        c = a.Patch.CompareTo(b.Patch);
        if (c != 0) return c;
        if (a.Pre == null && b.Pre == null) return 0;
        if (a.Pre == null) return 1;
        if (b.Pre == null) return -1;
        string[] pa = a.Pre.Split('.');
        string[] pb = b.Pre.Split('.');
        for (int i = 0; i < Math.Min(pa.Length, pb.Length); i++) {
            int na, nb;
            bool aNum = int.TryParse(pa[i], out na), bNum = int.TryParse(pb[i], out nb);
            if (aNum && bNum) c = na.CompareTo(nb);
            else if (aNum) c = -1;              // numeric identifiers rank below text ones
            else if (bNum) c = 1;
            else c = string.CompareOrdinal(pa[i], pb[i]);
            if (c != 0) return c;
        }
        return pa.Length.CompareTo(pb.Length);
    }
}

internal sealed class SkippedFolder {
    public string Name;
    public List<string> Missing;
}

internal sealed class Selection {
    public string Chosen;                                         // folder name, null when nothing can run
    public List<SkippedFolder> Skipped = new List<SkippedFolder>(); // higher versions that were incomplete
    public List<SkippedFolder> AllIncomplete = new List<SkippedFolder>(); // every incomplete folder seen
    public List<string> Ignored = new List<string>();             // names that are not "Application-<version>"
}

/// <summary>Pure logic: no file system, no UI. Unit-tested by --self-test.</summary>
internal static class LauncherLogic {
    public const string Prefix = "Application-";

    public static AppVersion VersionOf(string folderName) {
        if (folderName == null || !folderName.StartsWith(Prefix, StringComparison.OrdinalIgnoreCase)) return null;
        return AppVersion.Parse(folderName.Substring(Prefix.Length));
    }

    /// <param name="names">Folder names (not paths).</param>
    /// <param name="missingFor">Returns the missing items of a folder; an empty list means complete.</param>
    public static Selection Select(IEnumerable<string> names, Func<string, List<string>> missingFor) {
        Selection result = new Selection();
        List<KeyValuePair<string, AppVersion>> found = new List<KeyValuePair<string, AppVersion>>();
        foreach (string name in names) {
            AppVersion v = VersionOf(name);
            if (v == null) result.Ignored.Add(name);
            else found.Add(new KeyValuePair<string, AppVersion>(name, v));
        }
        found.Sort(delegate(KeyValuePair<string, AppVersion> a, KeyValuePair<string, AppVersion> b) {
            int c = AppVersion.Compare(b.Value, a.Value); // highest first
            return c != 0 ? c : string.CompareOrdinal(a.Key, b.Key);
        });
        foreach (KeyValuePair<string, AppVersion> item in found) {
            List<string> missing = missingFor(item.Key);
            if (missing == null || missing.Count == 0) {
                if (result.Chosen == null) result.Chosen = item.Key;
                continue;
            }
            SkippedFolder s = new SkippedFolder { Name = item.Key, Missing = missing };
            result.AllIncomplete.Add(s);
            if (result.Chosen == null) result.Skipped.Add(s);
        }
        return result;
    }

    /// <summary>Quotes one argument so CommandLineToArgvW / the C runtime read it back unchanged.</summary>
    public static string QuoteArgument(string arg) {
        if (arg == null) arg = "";
        if (arg.Length > 0 && arg.IndexOfAny(new char[] { ' ', '\t', '\n', '\v', '"' }) < 0) return arg;
        StringBuilder sb = new StringBuilder();
        sb.Append('"');
        int backslashes = 0;
        foreach (char ch in arg) {
            if (ch == '\\') {
                backslashes++;
            } else if (ch == '"') {
                sb.Append('\\', backslashes * 2 + 1); // backslashes before a quote are doubled, plus the escape
                sb.Append('"');
                backslashes = 0;
            } else {
                sb.Append('\\', backslashes);
                sb.Append(ch);
                backslashes = 0;
            }
        }
        sb.Append('\\', backslashes * 2); // trailing backslashes precede the closing quote
        sb.Append('"');
        return sb.ToString();
    }

    public static string JoinArguments(IEnumerable<string> args) {
        StringBuilder sb = new StringBuilder();
        foreach (string a in args) {
            if (sb.Length > 0) sb.Append(' ');
            sb.Append(QuoteArgument(a));
        }
        return sb.ToString();
    }

    /// <summary>"Application-X is missing a, b, c and 2 more.": at most three items are named.</summary>
    public static string DescribeMissing(SkippedFolder folder) {
        int shown = Math.Min(3, folder.Missing.Count);
        string text = folder.Name + " is missing " + string.Join(", ", folder.Missing.GetRange(0, shown).ToArray());
        if (folder.Missing.Count > shown) text += " and " + (folder.Missing.Count - shown) + " more";
        return text + ".";
    }
}

internal static class NativeMethods {
    public delegate bool EnumWindowsProc(IntPtr hwnd, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc proc, IntPtr lParam);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint pid);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr hwnd, uint cmd);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hwnd, int cmd);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hwnd);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern IntPtr CreateFile(string name, uint access, uint share, IntPtr security, uint disposition, uint flags, IntPtr template);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool DeviceIoControl(IntPtr handle, uint code, IntPtr inBuffer, uint inSize, byte[] outBuffer, uint outSize, out uint returned, IntPtr overlapped);
    [DllImport("kernel32.dll")] public static extern bool CloseHandle(IntPtr handle);
}

internal static class Program {
    private const string PluginFile = @"orca_plugins\PlateCycler_Orca\PlateCycler_Orca.py";
    private const string TemplatesFile = @"orca_plugins\plugin_data\PlateCycler_Orca\swap-templates.json";

    /// <summary>Items of an application folder that must exist for it to run. VoidCare is not required:
    /// older versions do not ship it and the slicer reports a missing Void Care itself.</summary>
    private static List<string> MissingInApplicationFolder(string appFolder) {
        List<string> missing = new List<string>();
        if (!File.Exists(Path.Combine(appFolder, "orca-slicer.exe"))) missing.Add("orca-slicer.exe");
        if (!File.Exists(Path.Combine(appFolder, "OrcaSlicer.dll"))) missing.Add("OrcaSlicer.dll");
        if (!Directory.Exists(Path.Combine(appFolder, "resources"))) missing.Add("the resources folder");
        if (!File.Exists(Path.Combine(appFolder, @"VoidSplitter\Void Splitter.exe"))) missing.Add(@"VoidSplitter\Void Splitter.exe");
        return missing;
    }

    /// <summary>The target of a junction or symbolic link, or null.</summary>
    private static string ReparseTarget(string path) {
        // GENERIC_READ 0x80000000, share all (7), OPEN_EXISTING (3), BACKUP_SEMANTICS | OPEN_REPARSE_POINT
        IntPtr h = NativeMethods.CreateFile(path, 0x80000000, 7, IntPtr.Zero, 3, 0x02000000 | 0x00200000, IntPtr.Zero);
        if (h == new IntPtr(-1)) return null;
        try {
            byte[] buffer = new byte[16 * 1024];
            uint returned;
            if (!NativeMethods.DeviceIoControl(h, 0x000900A8, IntPtr.Zero, 0, buffer, (uint)buffer.Length, out returned, IntPtr.Zero))
                return null;
            uint tag = BitConverter.ToUInt32(buffer, 0);
            int pathStart;
            if (tag == 0xA0000003) pathStart = 16;       // mount point (junction)
            else if (tag == 0xA000000C) pathStart = 20;  // symbolic link (has a flags field)
            else return null;
            int subOffset = BitConverter.ToUInt16(buffer, 8), subLength = BitConverter.ToUInt16(buffer, 10);
            int prnOffset = BitConverter.ToUInt16(buffer, 12), prnLength = BitConverter.ToUInt16(buffer, 14);
            string target = prnLength > 0
                ? Encoding.Unicode.GetString(buffer, pathStart + prnOffset, prnLength)
                : Encoding.Unicode.GetString(buffer, pathStart + subOffset, subLength);
            if (target.StartsWith(@"\??\")) target = target.Substring(4);
            return target;
        } finally {
            NativeMethods.CloseHandle(h);
        }
    }

    /// <summary>Null when the profile is usable, otherwise a plain-words description of the first failed check.</summary>
    private static string CheckProfile(string profile) {
        bool link = false;
        try { link = (File.GetAttributes(profile) & FileAttributes.ReparsePoint) != 0; } catch (Exception) { }
        if (link) {
            // A junction or link whose target is gone (the profile lives on a drive that is not connected).
            string target = ReparseTarget(profile);
            if (!Directory.Exists(profile) || (target != null && Path.IsPathRooted(target) && !Directory.Exists(target)))
                return "The profile folder " + profile + " is a link to " + (target ?? "another location")
                    + ", but that location is not available. The drive that holds the profile is not connected.";
        }
        if (!Directory.Exists(profile)) return "The profile folder " + profile + " is missing.";
        List<string> missing = new List<string>();
        if (!File.Exists(Path.Combine(profile, PluginFile))) missing.Add(PluginFile);
        if (!File.Exists(Path.Combine(profile, TemplatesFile))) missing.Add(TemplatesFile);
        if (missing.Count > 0)
            return "The profile folder " + profile + " is missing " + string.Join(", ", missing.ToArray()) + ".";
        return null;
    }

    private static string DescribeNothingRunnable(string folder, Selection selection) {
        if (selection.AllIncomplete.Count == 0) {
            string text = "Void Slicer found no application folders (Application-<version>) in " + folder + ".";
            if (selection.Ignored.Count > 0)
                text += " Ignored: " + string.Join(", ", selection.Ignored.ToArray()) + ".";
            return text;
        }
        List<string> lines = new List<string>();
        foreach (SkippedFolder s in selection.AllIncomplete) lines.Add(LauncherLogic.DescribeMissing(s));
        return "Void Slicer cannot start because no application folder in " + folder + " is complete. "
            + string.Join(" ", lines.ToArray());
    }

    private static bool BringRunningInstanceToFront(string exePath) {
        string wanted;
        try { wanted = Path.GetFullPath(exePath); } catch (Exception) { return false; }
        foreach (Process p in Process.GetProcessesByName("orca-slicer")) {
            try {
                string running = p.MainModule.FileName;
                if (!string.Equals(Path.GetFullPath(running), wanted, StringComparison.OrdinalIgnoreCase)) continue;
                IntPtr found = IntPtr.Zero;
                uint pid = (uint)p.Id;
                NativeMethods.EnumWindows(delegate(IntPtr hwnd, IntPtr l) {
                    uint owner;
                    NativeMethods.GetWindowThreadProcessId(hwnd, out owner);
                    // top-level, visible, not owned by another window (dialogs are owned)
                    if (owner == pid && NativeMethods.IsWindowVisible(hwnd) && NativeMethods.GetWindow(hwnd, 4) == IntPtr.Zero) {
                        found = hwnd;
                        return false;
                    }
                    return true;
                }, IntPtr.Zero);
                if (found == IntPtr.Zero) continue;
                if (NativeMethods.IsIconic(found)) NativeMethods.ShowWindow(found, 9); // SW_RESTORE
                NativeMethods.SetForegroundWindow(found);
                return true;
            } catch (Exception) {
                // another user's process or one that just exited: not ours to touch
            } finally {
                p.Dispose();
            }
        }
        return false;
    }

    [STAThread]
    private static int Main(string[] args) {
        // Control arguments come first and are never forwarded: --verify, --which <file>, --self-test <file>.
        if (args.Length >= 2 && args[0] == "--self-test") return SelfTest.Run(args[1]);
        bool verify = false;
        string whichFile = null;
        int first = 0;
        while (first < args.Length) {
            if (args[first] == "--verify") { verify = true; first++; }
            else if (args[first] == "--which" && first + 1 < args.Length) { whichFile = args[first + 1]; first += 2; }
            else break;
        }
        List<string> forwarded = new List<string>();
        for (int i = first; i < args.Length; i++) forwarded.Add(args[i]);
        bool quiet = verify || whichFile != null; // diagnostics never show a dialog or start anything

#if DESKTOP_INSTALL
        string folder = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "PlateCycler");
        string profile = Path.Combine(folder, "UserData");
#else
        string folder = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\', '/');
        string profile = Path.Combine(folder, "Data");
#endif
        List<string> names = new List<string>();
        try {
            if (Directory.Exists(folder))
                foreach (string dir in Directory.GetDirectories(folder, LauncherLogic.Prefix + "*"))
                    names.Add(Path.GetFileName(dir));
        } catch (Exception) { }
        Selection selection = LauncherLogic.Select(names, delegate(string name) {
            return MissingInApplicationFolder(Path.Combine(folder, name));
        });

        string problem = null;
        if (selection.Chosen == null) problem = DescribeNothingRunnable(folder, selection);
        else problem = CheckProfile(profile);

        if (whichFile != null) WriteWhich(whichFile, folder, profile, selection, problem);
        if (quiet) return problem == null ? 0 : 2;
        if (problem != null) {
            MessageBox.Show(problem, "Void Slicer", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return 2;
        }

        string appFolder = Path.Combine(folder, selection.Chosen);
        string app = Path.Combine(appFolder, "orca-slicer.exe");
        // A second launch without arguments raises the window that is already open (the slicer has no
        // command-line switch to hand work to a running instance), instead of opening another one.
        if (forwarded.Count == 0 && BringRunningInstanceToFront(app)) return 0;
        try {
            List<string> final = new List<string>();
            bool userDatadir = false;
            foreach (string a in forwarded)
                if (a == "--datadir" || a.StartsWith("--datadir=", StringComparison.Ordinal)) userDatadir = true;
            if (!userDatadir) { final.Add("--datadir"); final.Add(profile); }
            foreach (string a in forwarded) {
                bool isFile = false;
                try { isFile = a.Length > 0 && File.Exists(a); } catch (Exception) { }
                final.Add(isFile ? Path.GetFullPath(a) : a);
            }
            ProcessStartInfo start = new ProcessStartInfo {
                FileName = app, Arguments = LauncherLogic.JoinArguments(final),
                WorkingDirectory = Path.GetDirectoryName(app),
                UseShellExecute = false, CreateNoWindow = true
            };
            // The slicer registers file types to this launcher, not to its own executable.
            start.EnvironmentVariables["VOID_SLICER_LAUNCHER"] = System.Reflection.Assembly.GetExecutingAssembly().Location;
            Process.Start(start);
            return 0;
        } catch (Exception error) {
            MessageBox.Show("Void Slicer could not open: " + error.Message,
                "Void Slicer", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }

    private static void WriteWhich(string file, string folder, string profile, Selection selection, string problem) {
        StringBuilder sb = new StringBuilder();
        sb.AppendLine("base: " + folder);
        sb.AppendLine("profile: " + profile);
        sb.AppendLine("selected: " + (selection.Chosen ?? "(none)"));
        foreach (SkippedFolder s in selection.Skipped)
            sb.AppendLine("skipped (incomplete): " + LauncherLogic.DescribeMissing(s));
        foreach (string name in selection.Ignored) sb.AppendLine("ignored: " + name);
        sb.AppendLine("result: " + (problem == null ? "ready" : "not ready"));
        if (problem != null) sb.AppendLine("message: " + problem);
        File.WriteAllText(file, sb.ToString(), new UTF8Encoding(false));
    }
}

/// <summary>Self-test reachable as "Void Slicer.exe --self-test results.txt"; exit 0 = all passed.</summary>
internal static class SelfTest {
    private static int failures;
    private static StringBuilder log = new StringBuilder();

    private static void Check(bool condition, string what) {
        log.AppendLine((condition ? "PASS " : "FAIL ") + what);
        if (!condition) failures++;
    }

    private static int Cmp(string a, string b) {
        return AppVersion.Compare(AppVersion.Parse(a), AppVersion.Parse(b));
    }

    private static List<string> Names(params string[] n) { return new List<string>(n); }

    private static Func<string, List<string>> Complete(params string[] incomplete) {
        List<string> bad = new List<string>(incomplete);
        return delegate(string name) {
            List<string> missing = new List<string>();
            if (bad.Contains(name)) missing.Add("orca-slicer.exe");
            return missing;
        };
    }

    public static int Run(string resultFile) {
        failures = 0;
        log = new StringBuilder();
        try {
            Check(Cmp("0.16.10", "0.16.9") > 0, "0.16.10 > 0.16.9 (numeric, not text)");
            Check(Cmp("0.18.0", "0.18.0-dev.3") > 0, "0.18.0 > 0.18.0-dev.3 (release above its pre-release)");
            Check(Cmp("0.18.0-dev.3", "0.18.0-dev.2") > 0, "0.18.0-dev.3 > 0.18.0-dev.2");
            Check(Cmp("0.18.0-dev.10", "0.18.0-dev.9") > 0, "0.18.0-dev.10 > 0.18.0-dev.9");
            Check(Cmp("0.18.0-dev.2", "0.17.0") > 0, "0.18.0-dev.2 > 0.17.0");
            Check(Cmp("1.0.0", "0.99.99") > 0, "1.0.0 > 0.99.99");
            Check(Cmp("0.17.0", "0.17.0") == 0, "0.17.0 == 0.17.0");
            Check(LauncherLogic.VersionOf("Application-0.17") == null, "Application-0.17 is ignored");
            Check(LauncherLogic.VersionOf("Application-") == null, "Application- is ignored");
            Check(LauncherLogic.VersionOf("Application-old") == null, "Application-old is ignored");
            Check(LauncherLogic.VersionOf("Application-0.17.0.partial") == null, "Application-0.17.0.partial is ignored");
            Check(LauncherLogic.VersionOf("Application-0.18.0-dev.3.partial") == null, "Application-0.18.0-dev.3.partial (staging folder) is ignored");
            Check(LauncherLogic.VersionOf("Backup-0.17.0") == null, "Backup-0.17.0 is ignored");
            Check(LauncherLogic.VersionOf("Application-99999999999.0.0") == null, "overflowing number is ignored");

            Selection s = LauncherLogic.Select(
                Names("Application-0.16.9", "Application-0.16.10", "Application-junk", "Application-0.18.0-dev.2", "Application-0.18.0-dev.3", "Application-0.17.0", "Readme"),
                Complete());
            Check(s.Chosen == "Application-0.18.0-dev.3", "highest complete is chosen (got " + s.Chosen + ")");
            Check(s.Ignored.Count == 2, "junk names ignored (" + s.Ignored.Count + ")");
            Check(s.Skipped.Count == 0, "nothing skipped when the highest is complete");

            s = LauncherLogic.Select(Names("Application-0.19.0", "Application-0.18.0-dev.3", "Application-0.17.0"), Complete("Application-0.19.0"));
            Check(s.Chosen == "Application-0.18.0-dev.3", "falls back past an incomplete highest (got " + s.Chosen + ")");
            Check(s.Skipped.Count == 1 && s.Skipped[0].Name == "Application-0.19.0", "skipped folder is remembered");

            s = LauncherLogic.Select(Names("Application-0.19.0", "Application-0.18.0-dev.3", "Application-0.17.0"),
                Complete("Application-0.19.0", "Application-0.18.0-dev.3"));
            Check(s.Chosen == "Application-0.17.0" && s.Skipped.Count == 2, "falls back two levels");

            s = LauncherLogic.Select(Names("Application-0.19.0", "Application-0.17.0"), Complete("Application-0.19.0", "Application-0.17.0"));
            Check(s.Chosen == null && s.AllIncomplete.Count == 2, "nothing runnable when all are incomplete");

            s = LauncherLogic.Select(Names("Application-0.18.0-dev.3", "Application-0.18.0"), Complete());
            Check(s.Chosen == "Application-0.18.0", "release beats its pre-release in selection");

            s = LauncherLogic.Select(Names(), Complete());
            Check(s.Chosen == null && s.AllIncomplete.Count == 0, "empty list selects nothing");

            SkippedFolder many = new SkippedFolder { Name = "Application-1.0.0", Missing = Names("a", "b", "c", "d", "e") };
            Check(LauncherLogic.DescribeMissing(many) == "Application-1.0.0 is missing a, b, c and 2 more.",
                "at most 3 missing items named (" + LauncherLogic.DescribeMissing(many) + ")");

            string bs = "\\";
            Check(LauncherLogic.QuoteArgument("plain") == "plain", "quote: plain stays bare");
            Check(LauncherLogic.QuoteArgument("") == "\"\"", "quote: empty becomes two quotes");
            Check(LauncherLogic.QuoteArgument("C:" + bs + "My Files" + bs + "a b.3mf") == "\"C:" + bs + "My Files" + bs + "a b.3mf\"", "quote: spaces");
            Check(LauncherLogic.QuoteArgument("say \"hi\"") == "\"say " + bs + "\"hi" + bs + "\"\"", "quote: embedded quotes");
            Check(LauncherLogic.QuoteArgument("C:" + bs + "dir with space" + bs) == "\"C:" + bs + "dir with space" + bs + bs + "\"", "quote: trailing backslash doubled");
            // a, two backslashes, a quote, b, space, c  ->  five backslashes (2*2+1) before the quote
            Check(LauncherLogic.QuoteArgument("a" + bs + bs + "\"b c") == "\"a" + new string('\\', 5) + "\"b c\"", "quote: backslashes before a quote doubled plus escape");
            Check(LauncherLogic.QuoteArgument("C:" + bs + "nospace" + bs) == "C:" + bs + "nospace" + bs, "quote: no whitespace, no quoting needed");
            string unicode = "C:" + bs + "Modelle" + bs + "München 模型.3mf";
            Check(LauncherLogic.QuoteArgument(unicode) == "\"" + unicode + "\"", "quote: non-ASCII kept");

            // Round trip through the real Windows parser.
            string[] samples = new string[] { "plain", "", "C:" + bs + "My Files" + bs + "a b.3mf", "say \"hi\"", "C:" + bs + "dir with space" + bs,
                "a" + bs + bs + "\"b c", unicode, "--datadir", "x=\"y z\"", "tab\there", bs + bs + "server" + bs + "share" + bs + "dir with space" + bs };
            string line = "prog.exe " + LauncherLogic.JoinArguments(samples);
            string[] parsed = CommandLineToArgv(line);
            bool same = parsed != null && parsed.Length == samples.Length + 1;
            for (int i = 0; same && i < samples.Length; i++) same = parsed[i + 1] == samples[i];
            Check(same, "quote: CommandLineToArgvW round trip of all samples");
        } catch (Exception e) {
            Check(false, "unexpected exception: " + e);
        }
        log.AppendLine(failures == 0 ? "ALL PASSED" : failures + " FAILED");
        File.WriteAllText(resultFile, log.ToString(), new UTF8Encoding(false));
        return failures == 0 ? 0 : 1;
    }

    [DllImport("shell32.dll", SetLastError = true)]
    private static extern IntPtr CommandLineToArgvW([MarshalAs(UnmanagedType.LPWStr)] string commandLine, out int count);
    [DllImport("kernel32.dll")] private static extern IntPtr LocalFree(IntPtr mem);

    private static string[] CommandLineToArgv(string commandLine) {
        int count;
        IntPtr argv = CommandLineToArgvW(commandLine, out count);
        if (argv == IntPtr.Zero) return null;
        try {
            string[] result = new string[count];
            for (int i = 0; i < count; i++)
                result[i] = Marshal.PtrToStringUni(Marshal.ReadIntPtr(argv, i * IntPtr.Size));
            return result;
        } finally {
            LocalFree(argv);
        }
    }
}
