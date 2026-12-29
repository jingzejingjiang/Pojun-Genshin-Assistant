using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: AssemblyVersion("0.6.0.0")]
[assembly: AssemblyFileVersion("0.6.0.0")]

namespace PojunLauncher
{
    internal sealed class FluentHubForm : Form
    {
        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
        private static extern IntPtr CreateJobObject(IntPtr lpJobAttributes, string lpName);

        [DllImport("kernel32.dll")]
        private static extern bool SetInformationJobObject(IntPtr hJob, int infoType, IntPtr lpJobObjectInfo, uint cbJobObjectInfoLength);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool AssignProcessToJobObject(IntPtr hJob, IntPtr hProcess);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool CloseHandle(IntPtr hObject);

        private const int JobObjectExtendedLimitInformation = 9;
        private const uint JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000;
        private const long MaxBootLogBytes = 1024 * 1024; // 1 MB

        [StructLayout(LayoutKind.Sequential)]
        private struct JOBOBJECT_BASIC_LIMIT_INFORMATION
        {
            public long PerProcessUserTimeLimit;
            public long PerJobUserTimeLimit;
            public uint LimitFlags;
            public UIntPtr MinimumWorkingSetSize;
            public UIntPtr MaximumWorkingSetSize;
            public uint ActiveProcessLimit;
            public UIntPtr Affinity;
            public uint PriorityClass;
            public uint SchedulingClass;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct IO_COUNTERS
        {
            public ulong ReadOperationCount;
            public ulong WriteOperationCount;
            public ulong OtherOperationCount;
            public ulong ReadTransferCount;
            public ulong WriteTransferCount;
            public ulong OtherTransferCount;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        {
            public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
            public IO_COUNTERS IoInfo;
            public UIntPtr ProcessMemoryLimit;
            public UIntPtr JobMemoryLimit;
            public UIntPtr PeakProcessMemoryUsed;
            public UIntPtr PeakJobMemoryUsed;
        }

        private readonly WebView2 _webView;
        private readonly object _logLock = new object();
        private Process _backendProc;
        private IntPtr _jobHandle = IntPtr.Zero;
        private string _portFile;
        private string _bootLogPath;
        private int? _lastBackendExitCode;
        private string _backendUrl;

        public FluentHubForm(string baseDir)
        {
            Text = "破军 · 原神配队与自动战斗助手 v0.6.0";
            Width = 1080;
            Height = 700;
            MinimumSize = new Size(880, 560);
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = Color.FromArgb(32, 32, 32);
            AutoScaleMode = AutoScaleMode.Dpi;
            try
            {
                string icoPath = Path.Combine(baseDir, "assets", "app.ico");
                if (File.Exists(icoPath))
                {
                    Icon = new Icon(icoPath);
                }
                else
                {
                    Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
                }
            }
            catch { }

            _webView = new WebView2
            {
                Dock = DockStyle.Fill,
                DefaultBackgroundColor = Color.FromArgb(32, 32, 32),
            };
            Controls.Add(_webView);

            Load += async (s, e) =>
            {
                ApplyWindows11DarkChrome();
                string url = await Task.Run(() => StartPythonBackend(baseDir));
                if (IsDisposed || Disposing) return;
                if (string.IsNullOrEmpty(url))
                {
                    string exitCodeText = _lastBackendExitCode.HasValue
                        ? _lastBackendExitCode.Value.ToString()
                        : "未退出/超时";
                    string logPathText = !string.IsNullOrEmpty(_bootLogPath)
                        ? _bootLogPath
                        : Path.Combine(baseDir, "data", "launcher_boot.log");
                    MessageBox.Show(
                        "启动 Pojun 后端服务失败，请确认 python-embed 与 scripts\\run_launcher.py 完整。\n\n"
                        + "退出码：" + exitCodeText + "\n"
                        + "错误日志：" + logPathText,
                        "破军 · 启动失败",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error
                    );
                    Close();
                    return;
                }

                try
                {
                    string userData = Path.Combine(
                        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                        "GenshinPojun",
                        "WebView2"
                    );
                    Directory.CreateDirectory(userData);
                    var env = await CoreWebView2Environment.CreateAsync(null, userData);
                    await _webView.EnsureCoreWebView2Async(env);
                    _webView.CoreWebView2.Settings.AreDefaultContextMenusEnabled = false;
                    _webView.CoreWebView2.Settings.IsStatusBarEnabled = false;
                    _webView.CoreWebView2.Settings.AreDevToolsEnabled = true;
                    _webView.Source = new Uri(url);
                }
                catch (Exception ex)
                {
                    MessageBox.Show(
                        "WebView2 初始化失败：" + ex.Message,
                        "破军 · 启动失败",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error
                    );
                    Close();
                }
            };

            FormClosing += (s, e) => StopBackend();
        }

        private void ApplyWindows11DarkChrome()
        {
            try
            {
                int dark = 1;
                DwmSetWindowAttribute(Handle, 20, ref dark, sizeof(int)); // DWMWA_USE_IMMUTABLE_DARK_MODE
                int corner = 2;
                DwmSetWindowAttribute(Handle, 33, ref corner, sizeof(int)); // DWMWA_WINDOW_CORNER_PREFERENCE = Round
                int mica = 2;
                DwmSetWindowAttribute(Handle, 38, ref mica, sizeof(int)); // DWMWA_SYSTEMBACKDROP_TYPE = MainWindow/Mica
            }
            catch { }
        }

        private bool EnsureJobObject()
        {
            if (_jobHandle != IntPtr.Zero) return true;
            IntPtr hJob = CreateJobObject(IntPtr.Zero, null);
            if (hJob == IntPtr.Zero) return false;

            var info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;

            int length = Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION));
            IntPtr infoPtr = Marshal.AllocHGlobal(length);
            try
            {
                Marshal.StructureToPtr(info, infoPtr, false);
                if (!SetInformationJobObject(hJob, JobObjectExtendedLimitInformation, infoPtr, (uint)length))
                {
                    CloseHandle(hJob);
                    return false;
                }
            }
            finally
            {
                Marshal.FreeHGlobal(infoPtr);
            }

            _jobHandle = hJob;
            return true;
        }

        private void AttachProcessToJob(Process proc)
        {
            if (proc == null) return;
            try
            {
                if (EnsureJobObject())
                {
                    if (!AssignProcessToJobObject(_jobHandle, proc.Handle))
                    {
                        int err = Marshal.GetLastWin32Error();
                        AppendBootLog("AssignProcessToJobObject failed, Win32Error=" + err);
                    }
                }
                else
                {
                    AppendBootLog("CreateJobObject/SetInformationJobObject failed.");
                }
            }
            catch (Exception ex)
            {
                AppendBootLog("AttachProcessToJob exception: " + ex.Message);
            }
        }

        private static void WriteBootLogLine(string logPath, string line)
        {
            string dir = Path.GetDirectoryName(logPath);
            if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
            if (File.Exists(logPath))
            {
                try
                {
                    var fi = new FileInfo(logPath);
                    if (fi.Length > MaxBootLogBytes)
                    {
                        string backupPath = logPath + ".1";
                        if (File.Exists(backupPath)) File.Delete(backupPath);
                        File.Move(logPath, backupPath);
                    }
                }
                catch { }
            }
            string ts = DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss.fff");
            File.AppendAllText(
                logPath,
                "[" + ts + "] " + line + Environment.NewLine,
                new UTF8Encoding(false)
            );
        }

        private void AppendBootLog(string line)
        {
            if (string.IsNullOrEmpty(_bootLogPath)) return;
            lock (_logLock)
            {
                try
                {
                    WriteBootLogLine(_bootLogPath, line);
                    return;
                }
                catch { }

                try
                {
                    string fallbackPath = Path.Combine(
                        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                        "GenshinPojun",
                        "launcher_boot.log"
                    );
                    WriteBootLogLine(fallbackPath, line);
                    _bootLogPath = fallbackPath;
                }
                catch { }
            }
        }

        private void CleanupFailedBackendProc()
        {
            try
            {
                if (_backendProc != null)
                {
                    try
                    {
                        if (!_backendProc.HasExited)
                        {
                            _backendProc.Kill();
                        }
                    }
                    catch { }
                    try { _backendProc.Dispose(); } catch { }
                    _backendProc = null;
                }
            }
            catch { }
            try
            {
                if (_jobHandle != IntPtr.Zero)
                {
                    CloseHandle(_jobHandle);
                    _jobHandle = IntPtr.Zero;
                }
            }
            catch { }
            try
            {
                if (!string.IsNullOrEmpty(_portFile) && File.Exists(_portFile))
                    File.Delete(_portFile);
            }
            catch { }
        }

        private string StartPythonBackend(string baseDir)
        {
            _lastBackendExitCode = null;
            _bootLogPath = Path.Combine(baseDir, "data", "launcher_boot.log");
            try
            {
                string dataDir = Path.GetDirectoryName(_bootLogPath);
                if (!string.IsNullOrEmpty(dataDir)) Directory.CreateDirectory(dataDir);
            }
            catch
            {
                _bootLogPath = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "GenshinPojun",
                    "launcher_boot.log"
                );
            }

            string scriptPath = Path.Combine(baseDir, "scripts", "run_launcher.py");
            if (!File.Exists(scriptPath))
            {
                AppendBootLog("Missing backend script: " + scriptPath);
                return null;
            }

            string embedDir = Path.Combine(baseDir, "python-embed");
            string embedPyW = Path.Combine(embedDir, "pythonw.exe");
            string embedPy = Path.Combine(embedDir, "python.exe");
            string pythonExe = File.Exists(embedPyW)
                ? embedPyW
                : (File.Exists(embedPy) ? embedPy : "python.exe");

            _portFile = Path.Combine(Path.GetTempPath(), "pojun_port_" + Guid.NewGuid().ToString("N") + ".txt");

            var psi = new ProcessStartInfo
            {
                FileName = pythonExe,
                Arguments = "\"" + scriptPath + "\" --server-only --port-file \"" + _portFile + "\"",
                WorkingDirectory = baseDir,
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardError = true,
                StandardErrorEncoding = Encoding.UTF8,
            };
            psi.EnvironmentVariables["PYTHONUTF8"] = "1";
            psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            psi.EnvironmentVariables["OPENBLAS_NUM_THREADS"] = "1";
            psi.EnvironmentVariables["OMP_NUM_THREADS"] = "1";
            psi.EnvironmentVariables["MKL_NUM_THREADS"] = "1";

            string tclDir = Path.Combine(embedDir, "tcl", "tcl8.6");
            string tkDir = Path.Combine(embedDir, "tcl", "tk8.6");
            if (Directory.Exists(tclDir)) psi.EnvironmentVariables["TCL_LIBRARY"] = tclDir;
            if (Directory.Exists(tkDir)) psi.EnvironmentVariables["TK_LIBRARY"] = tkDir;

            AppendBootLog("Starting backend: " + pythonExe + " " + psi.Arguments);

            try
            {
                _backendProc = new Process { StartInfo = psi };
                _backendProc.ErrorDataReceived += (sender, args) =>
                {
                    if (!string.IsNullOrEmpty(args.Data))
                        AppendBootLog("[stderr] " + args.Data);
                };
                if (!_backendProc.Start())
                {
                    AppendBootLog("Process.Start returned false.");
                    CleanupFailedBackendProc();
                    return null;
                }
                _backendProc.BeginErrorReadLine();
                AttachProcessToJob(_backendProc);
            }
            catch (Exception ex)
            {
                AppendBootLog("Backend start exception: " + ex.Message);
                CleanupFailedBackendProc();
                return null;
            }

            // Wait up to 8 seconds for backend port file
            for (int i = 0; i < 80; i++)
            {
                if (File.Exists(_portFile))
                {
                    string raw = File.ReadAllText(_portFile).Trim();
                    int port;
                    if (int.TryParse(raw, out port) && port > 0)
                    {
                        try { File.Delete(_portFile); } catch { }
                        _backendUrl = "http://127.0.0.1:" + port + "/";
                        return _backendUrl;
                    }
                }
                if (_backendProc != null && _backendProc.HasExited)
                {
                    try { _lastBackendExitCode = _backendProc.ExitCode; } catch { }
                    AppendBootLog("Backend exited early with code=" + (_lastBackendExitCode.HasValue ? _lastBackendExitCode.Value.ToString() : "unknown"));
                    CleanupFailedBackendProc();
                    return null;
                }
                Thread.Sleep(100);
            }
            AppendBootLog("Timed out waiting for backend port file after 8s.");
            CleanupFailedBackendProc();
            return null;
        }

        private void StopBackend()
        {
            // Ask backend to gracefully stop the overlay subprocess before terminating backend.
            if (!string.IsNullOrEmpty(_backendUrl))
            {
                try
                {
                    var req = (System.Net.HttpWebRequest)System.Net.WebRequest.Create(_backendUrl.TrimEnd('/') + "/api/overlay/stop");
                    req.Method = "POST";
                    req.ContentType = "application/json";
                    req.Timeout = 4500;
                    req.ReadWriteTimeout = 4000;
                    byte[] body = Encoding.UTF8.GetBytes("{}");
                    req.ContentLength = body.Length;
                    using (var st = req.GetRequestStream())
                    {
                        st.Write(body, 0, body.Length);
                    }
                    using (req.GetResponse()) { }
                }
                catch { }
            }
            CleanupFailedBackendProc();
        }
    }

    internal static class Program
    {
        [DllImport("user32.dll")]
        private static extern bool SetProcessDpiAwarenessContext(IntPtr value);

        [STAThread]
        private static int Main(string[] args)
        {
            bool createdNew = false;
            using (var singleInstanceMutex = new Mutex(true, @"Local\Pojun_Launcher_SingleInstance", out createdNew))
            {
                if (!createdNew)
                {
                    MessageBox.Show(
                        "Pojun 已在运行中，请勿重复启动。",
                        "破军 · 提示",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Information
                    );
                    return 0;
                }

                try
                {
                    try
                    {
                        // DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
                        SetProcessDpiAwarenessContext(new IntPtr(-4));
                    }
                    catch { }

                    Application.EnableVisualStyles();
                    Application.SetCompatibleTextRenderingDefault(false);
                    string baseDir = AppDomain.CurrentDomain.BaseDirectory;
                    Application.Run(new FluentHubForm(baseDir));
                    return 0;
                }
                finally
                {
                    try { singleInstanceMutex.ReleaseMutex(); } catch { }
                }
            }
        }
    }
}
