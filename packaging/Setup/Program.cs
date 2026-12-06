using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using Microsoft.Win32;

const string UninstallRegistryKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\LearningFocus";

try
{
    var testInstall = args.Length == 2 && args[0] == "--install-dir";
    if (args.Length != 0 && !testInstall)
    {
        throw new ArgumentException("Usage: LearningFocus-Setup.exe [--install-dir TEST_DIRECTORY]");
    }

    var installDirectory = Path.GetFullPath(
        testInstall
            ? args[1]
            : Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "Programs",
                "LearningFocus"
            )
    );
    InstallPayload(installDirectory);
    if (!testInstall)
    {
        RegisterInstallation(installDirectory);
    }

    Console.WriteLine($"Learning Focus installed to: {installDirectory}");
    Console.WriteLine("Your local rules and activity data are kept separately in LocalAppData.");
    if (!testInstall)
    {
        Console.WriteLine("Load the extension from the installed extension folder, then start the bridge shortcut.");
        if (!Console.IsInputRedirected)
        {
            Console.WriteLine("Press Enter to close.");
            Console.ReadLine();
        }
    }
    return 0;
}
catch (Exception error)
{
    Console.Error.WriteLine($"Installation failed: {error.Message}");
    if (!(args.Length == 2 && args[0] == "--install-dir") && !Console.IsInputRedirected)
    {
        Console.Error.WriteLine("Press Enter to close.");
        Console.ReadLine();
    }
    return 1;
}

static void InstallPayload(string installDirectory)
{
    var assembly = Assembly.GetExecutingAssembly();
    using var payload = assembly.GetManifestResourceStream("LearningFocus.Setup.payload.zip")
        ?? throw new InvalidOperationException("The offline installation payload is missing.");
    using var archive = new ZipArchive(payload, ZipArchiveMode.Read);
    Directory.CreateDirectory(installDirectory);
    var root = Path.GetFullPath(installDirectory)
        .TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar)
        + Path.DirectorySeparatorChar;

    foreach (var entry in archive.Entries)
    {
        var relativePath = entry.FullName.Replace('\\', '/');
        if (Path.IsPathRooted(relativePath)
            || relativePath.Split('/').Any(part => part is "." or ".."))
        {
            throw new InvalidDataException("The installation payload contains an unsafe path.");
        }

        var destination = Path.GetFullPath(
            Path.Combine(installDirectory, relativePath.Replace('/', Path.DirectorySeparatorChar))
        );
        if (!destination.StartsWith(root, StringComparison.OrdinalIgnoreCase))
        {
            throw new InvalidDataException("The installation payload escapes its destination.");
        }

        if (entry.FullName.EndsWith('/') || entry.FullName.EndsWith('\\'))
        {
            Directory.CreateDirectory(destination);
            continue;
        }

        Directory.CreateDirectory(Path.GetDirectoryName(destination)!);
        using var source = entry.Open();
        using var target = new FileStream(destination, FileMode.Create, FileAccess.Write, FileShare.None);
        source.CopyTo(target);
    }
}

static void RegisterInstallation(string installDirectory)
{
    var startMenuDirectory = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.StartMenu),
        "Programs",
        "Learning Focus"
    );
    Directory.CreateDirectory(startMenuDirectory);

    var dashboardPath = Path.Combine(installDirectory, "LearningFocus.App.exe");
    CreateShortcut(
        Path.Combine(startMenuDirectory, "Learning Focus Dashboard.lnk"),
        dashboardPath,
        "",
        installDirectory,
        dashboardPath
    );

    var bridgeScript = Path.Combine(installDirectory, "StartLearningFocusBridge.ps1");
    var powershell = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.System),
        "WindowsPowerShell",
        "v1.0",
        "powershell.exe"
    );
    CreateShortcut(
        Path.Combine(startMenuDirectory, "Start Learning Focus Bridge.lnk"),
        powershell,
        $"-NoExit -NoProfile -ExecutionPolicy Bypass -File \"{bridgeScript}\"",
        installDirectory,
        powershell
    );

    using var uninstallKey = Registry.CurrentUser.CreateSubKey(UninstallRegistryKey)
        ?? throw new InvalidOperationException("Could not register the per-user uninstaller.");
    var uninstallScript = Path.Combine(installDirectory, "UninstallLearningFocus.ps1");
    uninstallKey.SetValue("DisplayName", "Learning Focus");
    uninstallKey.SetValue("DisplayVersion", "0.1.0");
    uninstallKey.SetValue(
        "UninstallString",
        $"\"{powershell}\" -NoProfile -ExecutionPolicy Bypass -File \"{uninstallScript}\""
    );
    uninstallKey.SetValue("InstallLocation", installDirectory);
    uninstallKey.SetValue("NoModify", 1, RegistryValueKind.DWord);
    uninstallKey.SetValue("NoRepair", 1, RegistryValueKind.DWord);
}

static void CreateShortcut(
    string shortcutPath,
    string targetPath,
    string arguments,
    string workingDirectory,
    string iconPath
)
{
    var shellType = Type.GetTypeFromProgID("WScript.Shell")
        ?? throw new InvalidOperationException("Windows Script Host is unavailable.");
    dynamic shell = Activator.CreateInstance(shellType)
        ?? throw new InvalidOperationException("Could not create a Start Menu shortcut.");
    dynamic shortcut = shell.CreateShortcut(shortcutPath);
    shortcut.TargetPath = targetPath;
    shortcut.Arguments = arguments;
    shortcut.WorkingDirectory = workingDirectory;
    shortcut.IconLocation = iconPath;
    shortcut.Save();
    if (Marshal.IsComObject(shortcut))
    {
        Marshal.FinalReleaseComObject(shortcut);
    }
    if (Marshal.IsComObject(shell))
    {
        Marshal.FinalReleaseComObject(shell);
    }
}
