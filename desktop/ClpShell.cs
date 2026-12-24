using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace Clp.Shell
{
    /// <summary>
    /// 命令行参数。全部由 Python 启动器（app/client/launcher.py）传入：
    ///   --api <url>        本地 REST API 根地址，如 http://127.0.0.1:8000/api/v1
    ///   --ui <dir>         界面资源目录（frontend/），以虚拟主机 clp.localhost 映射
    ///   --profile <dir>    WebView2 用户数据目录（localStorage / 缓存落在这里）
    ///   --icon <file>      窗口图标
    ///   --error-file <f>   启动器写出的启动失败原因（界面启动页据此提示）
    ///   --log <file>       客户端运行日志
    ///   --save-dir <dir>   指定后导出文件不再弹保存对话框，直接写入该目录
    ///   --automation <dir> 自动化驱动目录（含 driver.js）：页面加载后注入该脚本，
    ///                      脚本通过 postMessage 驱动界面、截图、回报结果。仅验收测试用。
    ///   --debug            打开开发者工具（F12）
    /// </summary>
    internal static class Options
    {
        public static string Api = "";
        public static string UiDir = "";
        public static string ProfileDir = "";
        public static string IconPath = "";
        public static string ErrorFile = "";
        public static string LogPath = "";
        public static string SaveDir = "";
        public static string AutomationDir = "";
        public static bool Debug = false;

        public static bool Parse(string[] args)
        {
            for (int i = 0; i < args.Length; i++)
            {
                string key = args[i];
                string val = (i + 1 < args.Length) ? args[i + 1] : "";
                switch (key)
                {
                    case "--api": Api = val; i++; break;
                    case "--ui": UiDir = val; i++; break;
                    case "--profile": ProfileDir = val; i++; break;
                    case "--icon": IconPath = val; i++; break;
                    case "--error-file": ErrorFile = val; i++; break;
                    case "--log": LogPath = val; i++; break;
                    case "--save-dir": SaveDir = val; i++; break;
                    case "--automation": AutomationDir = val; i++; break;
                    case "--debug": Debug = true; break;
                    default: return false;
                }
            }
            return Api.Length > 0 && UiDir.Length > 0 && ProfileDir.Length > 0;
        }

        public static void Log(string message)
        {
            if (LogPath.Length == 0) return;
            try
            {
                string dir = Path.GetDirectoryName(LogPath);
                if (!string.IsNullOrEmpty(dir) && !Directory.Exists(dir)) Directory.CreateDirectory(dir);
                File.AppendAllText(LogPath,
                    DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss.fff", CultureInfo.InvariantCulture)
                    + " [shell] " + message + Environment.NewLine, Encoding.UTF8);
            }
            catch (Exception) { /* 日志失败不影响主流程 */ }
        }
    }

    internal static class Program
    {
        private static Mutex _single;

        [DllImport("user32.dll")]
        private static extern bool SetForegroundWindow(IntPtr hWnd);
        [DllImport("user32.dll")]
        private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
        [DllImport("user32.dll")]
        private static extern bool IsIconic(IntPtr hWnd);

        [STAThread]
        private static void Main(string[] args)
        {
            if (!Options.Parse(args))
            {
                MessageBox.Show(
                    "用法：ClpShell.exe --api <url> --ui <dir> --profile <dir> [--icon <file>]\r\n"
                    + "        [--error-file <file>] [--log <file>] [--save-dir <dir>] [--debug]\r\n\r\n"
                    + "本程序是「刑事法律智能合规平台」桌面客户端外壳，请通过 main.py --app 启动。",
                    "刑事法律智能合规平台", MessageBoxButtons.OK, MessageBoxIcon.Information);
                Environment.ExitCode = 2;
                return;
            }

            // 单实例：同一份本地数据（会话、登录态）只应有一个窗口在用。
            // 再次启动时不新开窗口，而是把已有窗口唤到前台。
            bool createdNew = true;
            try { _single = new Mutex(true, "Local\\ClpShellDesktop", out createdNew); }
            catch (Exception) { createdNew = true; }
            if (!createdNew)
            {
                foreach (Process p in Process.GetProcessesByName("ClpShell"))
                {
                    if (p.Id == Process.GetCurrentProcess().Id) continue;
                    IntPtr h = p.MainWindowHandle;
                    if (h == IntPtr.Zero) continue;
                    if (IsIconic(h)) ShowWindow(h, 9);   // SW_RESTORE
                    SetForegroundWindow(h);
                    break;
                }
                Environment.ExitCode = 4;
                return;
            }

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.SetUnhandledExceptionMode(UnhandledExceptionMode.CatchException);
            Application.ThreadException += delegate(object s, System.Threading.ThreadExceptionEventArgs e)
            {
                Options.Log("unhandled: " + e.Exception);
            };
            Options.Log("start api=" + Options.Api + " ui=" + Options.UiDir);
            MainForm form = new MainForm();
            Application.Run(form);
            Environment.ExitCode = form.ExitCode;
            Options.Log("exit code=" + form.ExitCode);
        }
    }

    internal sealed class MainForm : Form
    {
        private const string Host = "clp.localhost";

        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);

        private readonly WebView2 _web;
        private readonly JavaScriptSerializer _json = new JavaScriptSerializer();
        // 只允许打开"本进程刚刚写出"的文件，避免界面被诱导启动任意程序
        private readonly HashSet<string> _savedPaths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        private string _lastDir = "";

        public MainForm()
        {
            _json.MaxJsonLength = int.MaxValue;
            _json.RecursionLimit = 64;

            Text = "刑事法律智能合规平台";
            BackColor = Color.FromArgb(236, 238, 235);
            KeyPreview = false;

            float scale = DeviceDpi / 96f;
            MinimumSize = new Size((int)(980 * scale), (int)(620 * scale));
            RestoreOrCenter();

            try
            {
                if (Options.IconPath.Length > 0 && File.Exists(Options.IconPath))
                    Icon = new Icon(Options.IconPath);
            }
            catch (Exception ex) { Options.Log("icon: " + ex.Message); }

            _web = new WebView2();
            _web.Dock = DockStyle.Fill;
            _web.DefaultBackgroundColor = BackColor;
            Controls.Add(_web);

            Shown += OnShownAsync;
            FormClosing += OnFormClosing;

            if (Options.AutomationDir.Length > 0)
            {
                // 验收兜底：驱动脚本没跑起来（脚本本身出错）时，窗口也不能一直开着
                System.Windows.Forms.Timer guard = new System.Windows.Forms.Timer { Interval = 20 * 60 * 1000 };
                guard.Tick += delegate
                {
                    Options.Log("automation watchdog: closing");
                    Close();
                };
                guard.Start();
            }
        }

        // 退出码（app/client/launcher.py 据此提示用户）
        public int ExitCode = 0;

        // ------------------------------------------------------------------ 窗口位置记忆
        private string IniPath { get { return Path.Combine(Options.ProfileDir, "window.ini"); } }

        private void RestoreOrCenter()
        {
            Rectangle work = Screen.PrimaryScreen.WorkingArea;
            Size def = new Size((int)(work.Width * 0.9), (int)(work.Height * 0.9));
            Rectangle want = new Rectangle(
                work.Left + (work.Width - def.Width) / 2,
                work.Top + (work.Height - def.Height) / 2, def.Width, def.Height);
            bool maximized = false;
            try
            {
                if (File.Exists(IniPath))
                {
                    Dictionary<string, string> kv = new Dictionary<string, string>();
                    foreach (string line in File.ReadAllLines(IniPath, Encoding.UTF8))
                    {
                        int eq = line.IndexOf('=');
                        if (eq > 0) kv[line.Substring(0, eq).Trim()] = line.Substring(eq + 1).Trim();
                    }
                    int x, y, w, h;
                    if (kv.ContainsKey("x") && kv.ContainsKey("y") && kv.ContainsKey("w") && kv.ContainsKey("h")
                        && int.TryParse(kv["x"], out x) && int.TryParse(kv["y"], out y)
                        && int.TryParse(kv["w"], out w) && int.TryParse(kv["h"], out h)
                        && w >= MinimumSize.Width && h >= MinimumSize.Height)
                    {
                        Rectangle r = new Rectangle(x, y, w, h);
                        // 只有落在某块屏幕内才采用，避免显示器拔掉后窗口"消失"
                        foreach (Screen s in Screen.AllScreens)
                        {
                            if (s.WorkingArea.IntersectsWith(r)) { want = r; break; }
                        }
                    }
                    maximized = kv.ContainsKey("max") && kv["max"] == "1";
                }
            }
            catch (Exception ex) { Options.Log("restore: " + ex.Message); }

            StartPosition = FormStartPosition.Manual;
            Bounds = want;
            if (maximized) WindowState = FormWindowState.Maximized;
        }

        private void OnFormClosing(object sender, FormClosingEventArgs e)
        {
            try
            {
                Rectangle r = (WindowState == FormWindowState.Maximized) ? RestoreBounds : Bounds;
                string[] lines = new string[] {
                    "x=" + r.X, "y=" + r.Y, "w=" + r.Width, "h=" + r.Height,
                    "max=" + (WindowState == FormWindowState.Maximized ? "1" : "0"),
                };
                Directory.CreateDirectory(Options.ProfileDir);
                File.WriteAllLines(IniPath, lines, Encoding.UTF8);
            }
            catch (Exception ex) { Options.Log("save-bounds: " + ex.Message); }
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            // 深色标题栏，与左侧藏青导航栏连成一体（Win10 2004+ / Win11）
            try
            {
                int on = 1;
                if (DwmSetWindowAttribute(Handle, 20, ref on, sizeof(int)) != 0)
                    DwmSetWindowAttribute(Handle, 19, ref on, sizeof(int));
            }
            catch (Exception) { /* 旧系统忽略 */ }
        }

        // ------------------------------------------------------------------ 启动
        private async void OnShownAsync(object sender, EventArgs e)
        {
            try
            {
                string runtime = CoreWebView2Environment.GetAvailableBrowserVersionString();
                Options.Log("webview2 runtime=" + runtime);

                CoreWebView2EnvironmentOptions opts = new CoreWebView2EnvironmentOptions();
                opts.Language = "zh-CN";
                Directory.CreateDirectory(Options.ProfileDir);
                CoreWebView2Environment env = await CoreWebView2Environment.CreateAsync(
                    null, Options.ProfileDir, opts);
                await _web.EnsureCoreWebView2Async(env);

                CoreWebView2 core = _web.CoreWebView2;
                Configure(core);

                // 界面资源以虚拟主机 clp.localhost 提供：外壳把 frontend/ 映射成这个主机名，
                // 页面同源加载本地文件，同时能用 http:// 向本机 API 发请求（不带 file:// 的限制）。
                string entry = Path.Combine(Options.UiDir, "index.html");
                if (!File.Exists(entry))
                    throw new InvalidOperationException("界面资源缺失：" + entry);
                core.SetVirtualHostNameToFolderMapping(
                    Host, Options.UiDir, CoreWebView2HostResourceAccessKind.Allow);

                string boot = "window.__CLP__={shell:true,api:\"" + JsString(Options.Api)
                    + "\",runtime:\"" + JsString(runtime) + "\",saveDir:"
                    + (Options.SaveDir.Length > 0 ? "true" : "false")
                    + ",automation:" + (Options.AutomationDir.Length > 0 ? "true" : "false") + "};";
                await core.AddScriptToExecuteOnDocumentCreatedAsync(boot);
                if (Options.AutomationDir.Length > 0)
                {
                    string driver = Path.Combine(Options.AutomationDir, "driver.js");
                    if (File.Exists(driver))
                        await core.AddScriptToExecuteOnDocumentCreatedAsync(
                            File.ReadAllText(driver, Encoding.UTF8));
                    else
                        Options.Log("automation: driver.js not found in " + Options.AutomationDir);
                }
                _web.Source = new Uri("http://" + Host + "/index.html");
            }
            catch (Exception ex)
            {
                Options.Log("fatal: " + ex);
                ExitCode = 3;
                MessageBox.Show(this,
                    "客户端界面初始化失败。\r\n\r\n" + ex.Message
                    + "\r\n\r\n本客户端依赖 Microsoft Edge WebView2 运行时"
                    + "（Windows 11 与新版 Edge 已预装；缺失时请安装 Evergreen Runtime）。",
                    "无法启动客户端", MessageBoxButtons.OK, MessageBoxIcon.Error);
                Close();
            }
        }

        private void Configure(CoreWebView2 core)
        {
            CoreWebView2Settings s = core.Settings;
            s.IsWebMessageEnabled = true;
            s.AreHostObjectsAllowed = false;
            s.AreDefaultContextMenusEnabled = true;      // 右键菜单在 ContextMenuRequested 里裁剪
            s.AreDefaultScriptDialogsEnabled = false;     // 界面自带确认框，不用浏览器式弹窗
            s.AreBrowserAcceleratorKeysEnabled = false;   // F5 / Ctrl+R / Ctrl+P 等浏览器快捷键一律不响应
            s.AreDevToolsEnabled = Options.Debug;
            s.IsStatusBarEnabled = false;
            s.IsPinchZoomEnabled = false;
            s.IsPasswordAutosaveEnabled = false;
            s.IsGeneralAutofillEnabled = false;
            s.IsBuiltInErrorPageEnabled = false;

            // 客户端是封闭窗口：任何离开 clp.localhost 的导航 / 新窗口一律拦掉，
            // 绝不会把用户弹回浏览器。
            core.NavigationStarting += delegate(object sender, CoreWebView2NavigationStartingEventArgs e)
            {
                Options.Log("nav " + e.Uri + " user=" + e.IsUserInitiated + " redirect=" + e.IsRedirected);
                Uri u;
                if (!Uri.TryCreate(e.Uri, UriKind.Absolute, out u)
                    || !string.Equals(u.Host, Host, StringComparison.OrdinalIgnoreCase))
                {
                    e.Cancel = true;
                    Options.Log("blocked navigation " + e.Uri);
                }
            };
            core.NewWindowRequested += delegate(object sender, CoreWebView2NewWindowRequestedEventArgs e)
            {
                e.Handled = true;
                Options.Log("blocked new window " + e.Uri);
            };
            core.DownloadStarting += delegate(object sender, CoreWebView2DownloadStartingEventArgs e)
            {
                // 导出统一走宿主保存对话框（save_file），这里不出现浏览器下载条
                e.Cancel = true;
            };
            core.ProcessFailed += delegate(object sender, CoreWebView2ProcessFailedEventArgs e)
            {
                Options.Log("process failed kind=" + e.ProcessFailedKind + " reason=" + e.Reason
                            + " exit=" + e.ExitCode);
                if (e.ProcessFailedKind == CoreWebView2ProcessFailedKind.BrowserProcessExited)
                {
                    BeginInvoke((MethodInvoker)delegate
                    {
                        MessageBox.Show(this, "界面进程异常退出，客户端将关闭。",
                            "客户端异常", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                        Close();
                    });
                }
            };
            core.ContextMenuRequested += OnContextMenuRequested;
            core.WebMessageReceived += OnWebMessageReceived;
            core.DocumentTitleChanged += delegate(object sender, object e)
            {
                string title = core.DocumentTitle;
                if (!string.IsNullOrEmpty(title)) Text = title;
            };

            // 界面内建错误页已关闭（不留浏览器痕迹），所以首页加载失败时必须自己把原因说出来，
            // 否则用户看到的是一个没有任何提示的空白窗口。
            core.NavigationCompleted += delegate(object sender, CoreWebView2NavigationCompletedEventArgs e)
            {
                if (e.IsSuccess)
                {
                    Options.Log("loaded title=" + core.DocumentTitle);
                    return;
                }
                Options.Log("navigation failed status=" + e.HttpStatusCode + " err=" + e.WebErrorStatus);
                BeginInvoke((MethodInvoker)delegate
                {
                    if (ExitCode == 3) return;      // 已经在走初始化失败的退出流程
                    ExitCode = 3;
                    MessageBox.Show(this,
                        "界面资源没有加载成功（" + e.WebErrorStatus + "）。\r\n\r\n界面目录："
                        + Options.UiDir + "\r\n运行日志：" + Options.LogPath,
                        "无法启动客户端", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    Close();
                });
            };
        }

        // ------------------------------------------------------------------ 右键菜单
        // 只保留编辑类命令（剪切/复制/粘贴/删除/全选/撤销/重做），
        // 去掉"检查""重新加载""返回""打印""另存为"等浏览器痕迹。
        private static readonly string[] EditCommands = new string[] {
            "剪切", "复制", "粘贴", "粘贴为纯文本", "删除", "全选", "撤销", "重做",
            "Cut", "Copy", "Paste", "Paste as plain text", "Delete", "Select all", "Undo", "Redo",
        };

        private void OnContextMenuRequested(object sender, CoreWebView2ContextMenuRequestedEventArgs e)
        {
            IList<CoreWebView2ContextMenuItem> items = e.MenuItems;
            if (Options.Debug)
            {
                foreach (CoreWebView2ContextMenuItem it in items)
                    Options.Log("menu kind=" + it.Kind + " label=" + it.Label);
            }
            for (int i = items.Count - 1; i >= 0; i--)
            {
                CoreWebView2ContextMenuItem it = items[i];
                bool keep = it.Kind == CoreWebView2ContextMenuItemKind.Command
                            && Array.IndexOf(EditCommands, it.Label) >= 0;
                if (!keep) items.RemoveAt(i);
            }
            if (items.Count == 0) e.Handled = true;
        }

        // ------------------------------------------------------------------ 宿主桥
        private void OnWebMessageReceived(object sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            Dictionary<string, object> msg = ReadMessage(e);
            if (msg == null) return;
            string cmd = Str(msg, "cmd");
            try
            {
                switch (cmd)
                {
                    case "save_file": SaveFile(msg); break;
                    case "open_path": OpenPath(msg); break;
                    case "clipboard": SetClipboard(msg); break;
                    case "startup": PostStartup(msg); break;
                    case "close": Close(); break;
                    case "auto": Automation(msg); break;
                    case "log":
                        Options.Log("[page] " + Str(msg, "level") + " " + Str(msg, "message"));
                        break;
                    default:
                        Options.Log("unknown cmd " + cmd);
                        break;
                }
            }
            catch (Exception ex)
            {
                Options.Log("cmd " + cmd + " failed: " + ex);
                Post(new Dictionary<string, object> {
                    { "type", cmd }, { "id", Str(msg, "id") }, { "ok", false }, { "error", ex.Message },
                });
            }
        }

        private Dictionary<string, object> ReadMessage(CoreWebView2WebMessageReceivedEventArgs e)
        {
            string raw = null;
            try { raw = e.TryGetWebMessageAsString(); }
            catch (Exception) { raw = null; }
            if (raw == null) raw = e.WebMessageAsJson;
            try
            {
                return _json.Deserialize<Dictionary<string, object>>(raw);
            }
            catch (Exception ex)
            {
                Options.Log("bad message: " + ex.Message);
                return null;
            }
        }

        private void Post(Dictionary<string, object> payload)
        {
            _web.CoreWebView2.PostWebMessageAsString(_json.Serialize(payload));
        }

        private void PostStartup(Dictionary<string, object> msg)
        {
            string error = "";
            try
            {
                if (Options.ErrorFile.Length > 0 && File.Exists(Options.ErrorFile))
                    error = File.ReadAllText(Options.ErrorFile, Encoding.UTF8);
            }
            catch (Exception) { error = ""; }
            Post(new Dictionary<string, object> {
                { "type", "startup" }, { "id", Str(msg, "id") }, { "error", error },
                { "log", Options.LogPath },
            });
        }

        private void SaveFile(Dictionary<string, object> msg)
        {
            string id = Str(msg, "id");
            string name = SanitizeFileName(Str(msg, "filename"));
            string path = null;
            string error = null;
            try
            {
                byte[] bytes = Convert.FromBase64String(Str(msg, "data"));
                if (Options.SaveDir.Length > 0)
                {
                    Directory.CreateDirectory(Options.SaveDir);
                    path = UniquePath(Path.Combine(Options.SaveDir, name));
                }
                else
                {
                    using (SaveFileDialog dlg = new SaveFileDialog())
                    {
                        dlg.FileName = name;
                        dlg.Filter = FilterFor(name);
                        dlg.DefaultExt = Path.GetExtension(name).TrimStart('.');
                        dlg.AddExtension = true;
                        dlg.OverwritePrompt = true;
                        if (_lastDir.Length > 0 && Directory.Exists(_lastDir)) dlg.InitialDirectory = _lastDir;
                        if (dlg.ShowDialog(this) == DialogResult.OK) path = dlg.FileName;
                    }
                }
                if (path != null)
                {
                    File.WriteAllBytes(path, bytes);
                    _savedPaths.Add(path);
                    _lastDir = Path.GetDirectoryName(path) ?? "";
                    Options.Log("saved " + path + " (" + bytes.Length + " bytes)");
                }
            }
            catch (Exception ex)
            {
                error = ex.Message;
                Options.Log("save failed: " + ex);
            }
            Post(new Dictionary<string, object> {
                { "type", "save_file" }, { "id", id }, { "ok", path != null },
                { "cancelled", path == null && error == null }, { "path", path ?? "" },
                { "error", error ?? "" },
            });
        }

        private void OpenPath(Dictionary<string, object> msg)
        {
            string path = Str(msg, "path");
            bool ok = false;
            string error = null;
            try
            {
                if (_savedPaths.Contains(path) && File.Exists(path))
                {
                    ProcessStartInfo psi = new ProcessStartInfo(path);
                    psi.UseShellExecute = true;
                    Process.Start(psi);
                    ok = true;
                }
                else
                {
                    error = "只能打开本次会话中导出的文件";
                }
            }
            catch (Exception ex) { error = ex.Message; }
            Post(new Dictionary<string, object> {
                { "type", "open_path" }, { "id", Str(msg, "id") }, { "ok", ok },
                { "error", error ?? "" },
            });
        }

        // 复制全文：外壳在界面线程上写系统剪贴板。
        // 不走页面的 navigator.clipboard —— 它在窗口没有前台焦点时会一直挂起，既不成功也不报错。
        private void SetClipboard(Dictionary<string, object> msg)
        {
            string id = Str(msg, "id");
            string text = Str(msg, "text");
            bool ok = false;
            string error = null;
            try
            {
                if (text.Length == 0) throw new Exception("没有可复制的内容");
                // 别的程序正占用剪贴板时 SetDataObject 会抛 ExternalException，稍等再试几次
                for (int i = 0; i < 6 && !ok; i++)
                {
                    try { Clipboard.SetDataObject(text, true); ok = true; }
                    catch (ExternalException) { if (i == 5) throw; Thread.Sleep(40); }
                }
                Options.Log("clipboard set (" + text.Length + " chars)");
            }
            catch (Exception ex)
            {
                error = ex.Message;
                Options.Log("clipboard failed: " + ex);
            }
            Post(new Dictionary<string, object> {
                { "type", "clipboard" }, { "id", id }, { "ok", ok }, { "error", error ?? "" },
            });
        }

        // ------------------------------------------------------------------ 自动化驱动（仅验收测试）
        private async void Automation(Dictionary<string, object> msg)
        {
            string ev = Str(msg, "event");
            string dir = Options.AutomationDir;
            try
            {
                if (ev == "log")
                {
                    Directory.CreateDirectory(dir);
                    File.AppendAllText(Path.Combine(dir, "auto.log"),
                        DateTime.Now.ToString("HH:mm:ss.fff", CultureInfo.InvariantCulture) + " "
                        + Str(msg, "message") + Environment.NewLine, Encoding.UTF8);
                }
                else if (ev == "clip")
                {
                    // 验收时回读系统剪贴板，确认「复制全文」真的把正文写进去了
                    string text = "";
                    bool ok = true;
                    try { if (Clipboard.ContainsText()) text = Clipboard.GetText(); }
                    catch (Exception) { ok = false; }
                    Post(new Dictionary<string, object> {
                        { "type", "auto" }, { "event", "clip" }, { "ok", ok }, { "text", text },
                    });
                }
                else if (ev == "shot")
                {
                    string name = SanitizeFileName(Str(msg, "name"));
                    if (name.EndsWith(".png", StringComparison.OrdinalIgnoreCase))
                        name = name.Substring(0, name.Length - 4);
                    Directory.CreateDirectory(dir);
                    using (FileStream fs = new FileStream(Path.Combine(dir, name + ".png"),
                                                         FileMode.Create, FileAccess.Write))
                    {
                        await _web.CoreWebView2.CapturePreviewAsync(
                            CoreWebView2CapturePreviewImageFormat.Png, fs);
                    }
                    Post(new Dictionary<string, object> {
                        { "type", "auto" }, { "event", "shot" }, { "name", Str(msg, "name") },
                        { "ok", true },
                    });
                }
                else if (ev == "size")
                {
                    // 验收时切换窗口大小，检查窄窗口下的适配（单位：CSS 像素）
                    int w, h;
                    if (!int.TryParse(Str(msg, "w"), out w) || !int.TryParse(Str(msg, "h"), out h)
                        || w < 640 || h < 480)
                        throw new Exception("bad size");
                    BeginInvoke((MethodInvoker)delegate
                    {
                        float sc = DeviceDpi / 96f;
                        WindowState = FormWindowState.Normal;
                        Size = new Size((int)(w * sc), (int)(h * sc));
                        CenterToScreen();
                        Post(new Dictionary<string, object> {
                            { "type", "auto" }, { "event", "size" }, { "ok", true },
                        });
                    });
                }
                else if (ev == "done")
                {
                    Directory.CreateDirectory(dir);
                    File.WriteAllText(Path.Combine(dir, "result.json"), Str(msg, "result"),
                                      new UTF8Encoding(false));
                    Options.Log("automation done");
                    BeginInvoke((MethodInvoker)delegate { Close(); });
                }
            }
            catch (Exception ex)
            {
                Options.Log("automation " + ev + " failed: " + ex);
                Post(new Dictionary<string, object> {
                    { "type", "auto" }, { "event", ev }, { "name", Str(msg, "name") },
                    { "ok", false }, { "error", ex.Message },
                });
            }
        }

        // ------------------------------------------------------------------ 小工具
        private static string Str(Dictionary<string, object> d, string key)
        {
            object v;
            if (d == null || !d.TryGetValue(key, out v) || v == null) return "";
            return Convert.ToString(v, CultureInfo.InvariantCulture);
        }

        private static string JsString(string s)
        {
            return (s ?? "").Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\r", "").Replace("\n", "");
        }

        private static string SanitizeFileName(string name)
        {
            if (string.IsNullOrEmpty(name)) name = "report.docx";
            foreach (char c in Path.GetInvalidFileNameChars()) name = name.Replace(c, '_');
            name = name.Trim().Trim('.');
            return name.Length == 0 ? "report.docx" : name;
        }

        private static string UniquePath(string path)
        {
            if (!File.Exists(path)) return path;
            string dir = Path.GetDirectoryName(path) ?? "";
            string stem = Path.GetFileNameWithoutExtension(path);
            string ext = Path.GetExtension(path);
            for (int i = 1; i < 1000; i++)
            {
                string next = Path.Combine(dir, stem + " (" + i + ")" + ext);
                if (!File.Exists(next)) return next;
            }
            return Path.Combine(dir, stem + "." + DateTime.Now.Ticks + ext);
        }

        private static string FilterFor(string name)
        {
            string ext = Path.GetExtension(name).ToLowerInvariant();
            switch (ext)
            {
                case ".docx":
                    return "Word 文档 (*.docx)|*.docx|所有文件 (*.*)|*.*";
                case ".pdf":
                    return "PDF 文档 (*.pdf)|*.pdf|所有文件 (*.*)|*.*";
                case ".txt":
                    return "文本文件 (*.txt)|*.txt|所有文件 (*.*)|*.*";
                case ".md":
                    return "Markdown (*.md)|*.md|所有文件 (*.*)|*.*";
                default:
                    return "所有文件 (*.*)|*.*";
            }
        }
    }
}
