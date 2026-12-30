// Pojun Windows launcher. The bundled runtime is extracted once per payload.
using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Windows.Forms;

internal static class SingleFile {
    [STAThread]
    static int Main(string[] args) {
        bool check = args.Length == 1 && args[0] == "--check";
        string temp = null;
        try {
            // Windows may launch us through an 8.3 alias (e.g. RUNNER~1).
            // Compare the archive paths and extraction root in the same form.
            string root = Path.GetFullPath(AppDomain.CurrentDomain.BaseDirectory);
            string dest = Path.Combine(root, "Pojun-" + BuildInfo.Id);
            if (!Directory.Exists(dest)) {
                // Keep staging no longer than the final installation directory.
                temp = Path.Combine(root, ".pj-" + Guid.NewGuid().ToString("N").Substring(0, 18));
                Directory.CreateDirectory(temp);
                using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload.zip"))
                using (var zip = new ZipArchive(s, ZipArchiveMode.Read)) {
                    foreach (var item in zip.Entries) {
                        string path = Path.GetFullPath(Path.Combine(temp, item.FullName));
                        if (!path.StartsWith(temp + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
                            throw new InvalidDataException("Unexpected bundle path");
                        Directory.CreateDirectory(Path.GetDirectoryName(path));
                        item.ExtractToFile(path);
                    }
                }
                Directory.Move(temp, dest);
            }
            string app = Path.Combine(dest, "Pojun.exe");
            if (!File.Exists(app)) throw new IOException("找不到程序文件，请在新的可写目录重新运行。");
            if (check) return 0;
            Process.Start(new ProcessStartInfo(app) { WorkingDirectory = dest, UseShellExecute = false });
            return 0;
        } catch (Exception e) {
            if (check) Console.Error.WriteLine(e);
            else MessageBox.Show("请将程序放在可写的本地目录后重试。\n" + e.Message, "破军 · Pojun");
            return 1;
        }
    }
}
