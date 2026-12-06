using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("EZ Capture Translator")]
[assembly: AssemblyDescription("Offline screen translator")]
[assembly: AssemblyProduct("EZ Capture Translator")]

static class Launcher
{
    [STAThread]
    static void Main(string[] args)
    {
        string folder = AppDomain.CurrentDomain.BaseDirectory;
        bool startInTray = Array.IndexOf(args, "--tray") >= 0;
        try
        {
            var start = new ProcessStartInfo
            {
                FileName = Path.Combine(folder, "python", "pythonw.exe"),
                Arguments = "-E -s -B \"" + Path.Combine(folder, "app.pyw") + "\"" + (startInTray ? " --tray" : ""),
                WorkingDirectory = folder,
                UseShellExecute = false,
                CreateNoWindow = true
            };
            using (Process.Start(start)) { }
        }
        catch (Exception error)
        {
            if (!startInTray)
                MessageBox.Show("Не удалось запустить приложение.\n" + error.Message, "EZ Capture Translator",
                                MessageBoxButtons.OK, MessageBoxIcon.Error);
            else
                Environment.ExitCode = 1;
        }
    }
}
