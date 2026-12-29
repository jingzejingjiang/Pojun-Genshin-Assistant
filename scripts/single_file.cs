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
            string root = AppDomain.CurrentDomain.BaseDirectory;
            string dest = Path.Combine(root, "Pojun-" + BuildInfo.Id);
            if (!Directory.Exists(dest)) {
                temp = dest + "." + Guid.NewGuid().ToString("N");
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
            if (!check) MessageBox.Show("请将程序放在可写的本地目录后重试。\n" + e.Message, "破军 · Pojun");
            return 1;
        }
    }
}
