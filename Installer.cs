using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Windows.Forms;

[assembly: AssemblyTitle("EZ Capture Translator Setup")]
[assembly: AssemblyVersion(Payload.Version)]

static class Installer
{
    const string Name = "EZ Capture Translator";
    const string Launcher = Name + ".exe";
    const string Marker = ".ez-installed";
    static readonly string[] Required = { Launcher, "app.pyw", @"python\pythonw.exe" };

    static void Extract(string stage, Action<int> progress)
    {
        string prefix = stage + Path.DirectorySeparatorChar;
        using (var zip = new FileStream(stage + ".zip", FileMode.CreateNew, FileAccess.ReadWrite,
                                        FileShare.None, 65536, FileOptions.DeleteOnClose))
        {
            using (var source = File.OpenRead(Assembly.GetExecutingAssembly().Location))
            using (var hash = SHA256.Create())
            {
                source.Seek(-Payload.Size, SeekOrigin.End);
                byte[] buffer = new byte[1024 * 1024];
                int count;
                while ((count = source.Read(buffer, 0, buffer.Length)) > 0)
                {
                    hash.TransformBlock(buffer, 0, count, buffer, 0);
                    zip.Write(buffer, 0, count);
                    progress((int)(zip.Position * 30 / Payload.Size));
                }
                hash.TransformFinalBlock(buffer, 0, 0);
                if (!Payload.Hash.Equals(BitConverter.ToString(hash.Hash).Replace("-", ""),
                                         StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("Установщик повреждён. Скачай его заново.");
            }
            zip.Position = 0;
            using (var package = new ZipArchive(zip, ZipArchiveMode.Read))
            {
                long total = 0, done = 0;
                foreach (var entry in package.Entries) total = checked(total + entry.Length);
                foreach (var entry in package.Entries)
                {
                    string path = Path.GetFullPath(Path.Combine(stage, entry.FullName));
                    if (!path.StartsWith(prefix, StringComparison.OrdinalIgnoreCase) ||
                        entry.FullName.Contains(":") || Path.IsPathRooted(entry.FullName))
                        throw new InvalidDataException("Недопустимый путь в архиве.");
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    using (var input = entry.Open())
                    using (var output = new FileStream(path, FileMode.CreateNew, FileAccess.Write))
                    {
                        input.CopyTo(output);
                        if (output.Length != entry.Length) throw new InvalidDataException(entry.FullName);
                    }
                    done += entry.Length;
                    progress(30 + (int)(done * 69 / total));
                }
            }
        }
        foreach (string file in Required)
            if (!File.Exists(Path.Combine(stage, file))) throw new FileNotFoundException(file);
        File.WriteAllText(Path.Combine(stage, Marker), Payload.Hash);
    }

    static void Install(string folder, Action<int> progress)
    {
        if (Directory.Exists(folder))
        {
            string marker = Path.Combine(folder, Marker);
            if ((File.GetAttributes(folder) & FileAttributes.ReparsePoint) != 0 ||
                !File.Exists(marker) || File.ReadAllText(marker) != Payload.Hash)
                throw new IOException("Папка уже занята. Файлы сохранены. Для другой версии используй переносимый ZIP.\n" + folder);
            foreach (string file in Required)
                if (!File.Exists(Path.Combine(folder, file)))
                    throw new IOException("В папке установки отсутствует " + file + ".\n" + folder);
            string appLock = Path.Combine(folder, ".ez-app.lock");
            if (File.Exists(appLock))
            {
                try { using (File.Open(appLock, FileMode.Open, FileAccess.ReadWrite, FileShare.None)) { } }
                catch (IOException) { throw new IOException("Переводчик уже запущен. Открой его из трея."); }
            }
            progress(100);
            return;
        }
        string parent = Path.GetDirectoryName(folder);
        string stage = Path.Combine(parent, Path.GetRandomFileName());
        if (Directory.Exists(stage)) throw new IOException(stage);
        Directory.CreateDirectory(stage);
        try
        {
            Extract(stage, progress);
            Directory.Move(stage, folder);
            progress(100);
        }
        finally
        {
            if (Directory.Exists(stage)) Directory.Delete(stage, true);
        }
    }

#if TEST
    static int Main(string[] args)
    {
        try { Install(args[0], delegate(int value) { }); return 0; }
        catch (Exception error) { Console.Error.WriteLine(error); return 1; }
    }
#else
    static void Shortcut(Environment.SpecialFolder location, string folder)
    {
        string root = Environment.GetFolderPath(location, Environment.SpecialFolderOption.Create);
        if (String.IsNullOrEmpty(root)) throw new IOException(location.ToString());
        string path = Path.Combine(root, Name + ".lnk");
        if (File.Exists(path)) return;
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
        dynamic link = shell.CreateShortcut(path);
        link.TargetPath = Path.Combine(folder, Launcher);
        link.WorkingDirectory = folder;
        link.Save();
    }

    [STAThread]
    static void Main()
    {
        Application.EnableVisualStyles();
        string folder = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                     "Programs", Name);
        using (var form = new Form { Text = Name + " " + Payload.Version, ClientSize = new Size(420, 105),
            FormBorderStyle = FormBorderStyle.FixedDialog, StartPosition = FormStartPosition.CenterScreen,
            ControlBox = false, Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath) })
        using (var worker = new BackgroundWorker { WorkerReportsProgress = true })
        {
            var status = new Label { Left = 20, Top = 20, Width = 380, Text = "Проверяем установщик…" };
            var bar = new ProgressBar { Left = 20, Top = 52, Width = 380, Height = 18 };
            form.Controls.AddRange(new Control[] { status, bar });
            worker.DoWork += delegate {
                int previous = -1;
                Install(folder, delegate(int value) {
                    if (value != previous) worker.ReportProgress(previous = value);
                });
            };
            worker.ProgressChanged += delegate(object sender, ProgressChangedEventArgs e) {
                bar.Value = e.ProgressPercentage;
                if (bar.Value >= 30) status.Text = "Устанавливаем переводчик… " + bar.Value + "%";
            };
            worker.RunWorkerCompleted += delegate(object sender, RunWorkerCompletedEventArgs e) {
                try
                {
                    if (e.Error != null) throw e.Error;
                    foreach (var location in new[] { Environment.SpecialFolder.DesktopDirectory,
                                                     Environment.SpecialFolder.Programs })
                    {
                        try { Shortcut(location, folder); }
                        catch (Exception ex) { MessageBox.Show("Не удалось создать ярлык.\n" + folder + "\n" + ex.Message, Name); }
                    }
                    using (Process.Start(new ProcessStartInfo(Path.Combine(folder, Launcher))
                        { WorkingDirectory = folder, UseShellExecute = false })) { }
                }
                catch (Exception ex)
                {
                    Environment.ExitCode = 1;
                    MessageBox.Show(ex.Message, Name, MessageBoxButtons.OK, MessageBoxIcon.Error);
                }
                form.Close();
            };
            form.Shown += delegate { worker.RunWorkerAsync(); };
            Application.Run(form);
        }
    }
#endif
}
