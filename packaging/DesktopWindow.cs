using System;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

internal static class DesktopWindow
{
    private static readonly Uri Home = new Uri("http://127.0.0.1:18775/");
    private static readonly string AppFolder = AppDomain.CurrentDomain.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar);
    private static readonly string DataFolder = AppFolder + " Data";
    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int value, int bytes);
    [DllImport("user32.dll")]
    private static extern bool SetForegroundWindow(IntPtr hwnd);

    [STAThread]
    private static void Main()
    {
        bool first;
        using (var instance = new Mutex(true, @"Local\DeTap.Desktop", out first))
        {
            if (!first)
            {
                foreach (var process in Process.GetProcessesByName("DeTap"))
                    using (process)
                        if (process.Id != Process.GetCurrentProcess().Id && process.MainWindowTitle == "DeTap")
                            SetForegroundWindow(process.MainWindowHandle);
                return;
            }
            OpenWindow();
        }
    }

    private static void OpenWindow()
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        using (var window = new Form())
        using (var web = new WebView2())
        using (var loading = new StartupPanel())
        {
            window.Text = "DeTap";
            window.StartPosition = FormStartPosition.CenterScreen;
            window.Size = new Size(1320, 880);
            window.MinimumSize = new Size(680, 480);
            window.AutoScaleMode = AutoScaleMode.Dpi;
            window.BackColor = Color.FromArgb(14, 17, 30);
            window.Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            bool light = false;
            window.HandleCreated += delegate { ApplyTitleBar(window, light); };
            loading.Dock = DockStyle.Fill;
            web.Dock = DockStyle.Fill;
            web.DefaultBackgroundColor = window.BackColor;
            web.Visible = false;
            window.Controls.Add(web);
            window.Controls.Add(loading);
            window.Shown += async delegate
            {
                try
                {
                    await StartEngine();
                    if (window.IsDisposed) return;
                    var profile = Path.Combine(DataFolder, "WebView");
                    var environment = await CoreWebView2Environment.CreateAsync(null, profile);
                    if (window.IsDisposed) return;
                    await web.EnsureCoreWebView2Async(environment);
                    web.CoreWebView2.Settings.AreDevToolsEnabled = false;
                    web.CoreWebView2.Settings.IsStatusBarEnabled = false;
                    web.CoreWebView2.NavigationStarting += delegate(object sender, CoreWebView2NavigationStartingEventArgs e)
                    {
                        Uri candidate;
                        e.Cancel = !Uri.TryCreate(e.Uri, UriKind.Absolute, out candidate) || !Home.IsBaseOf(candidate);
                    };
                    web.CoreWebView2.NewWindowRequested += delegate(object sender, CoreWebView2NewWindowRequestedEventArgs e)
                    {
                        e.Handled = true;
                    };
                    web.CoreWebView2.WebMessageReceived += delegate(object sender, CoreWebView2WebMessageReceivedEventArgs e)
                    {
                        Uri source;
                        if (!Uri.TryCreate(e.Source, UriKind.Absolute, out source) || !Home.IsBaseOf(source)) return;
                        string message = e.TryGetWebMessageAsString();
                        if (message == "theme-light" || message == "theme-dark")
                        {
                            light = message == "theme-light";
                            ApplyTitleBar(window, light);
                        }
                    };
                    web.CoreWebView2.NavigationCompleted += delegate
                    {
                        web.Visible = true;
                        loading.Finish();
                    };
                    web.Source = Home;
                }
                catch (Exception error)
                {
                    if (window.IsDisposed) return;
                    loading.Fail(error.Message);
                }
            };
            Application.Run(window);
        }
    }

    private static void ApplyTitleBar(Form window, bool light)
    {
        int dark = light ? 0 : 1;
        if (DwmSetWindowAttribute(window.Handle, 20, ref dark, sizeof(int)) != 0)
            DwmSetWindowAttribute(window.Handle, 19, ref dark, sizeof(int));
        int caption = ColorTranslator.ToWin32(light ? Color.FromArgb(247, 245, 239) : Color.FromArgb(17, 19, 25));
        int text = ColorTranslator.ToWin32(light ? Color.FromArgb(20, 32, 61) : Color.FromArgb(245, 247, 255));
        DwmSetWindowAttribute(window.Handle, 35, ref caption, sizeof(int));
        DwmSetWindowAttribute(window.Handle, 36, ref text, sizeof(int));
    }

    private sealed class StartupPanel : Control
    {
        private readonly Image mascot;
        private readonly Icon logo;
        private readonly System.Windows.Forms.Timer timer;
        private readonly Stopwatch elapsed = Stopwatch.StartNew();
        private string error;

        public StartupPanel()
        {
            DoubleBuffered = true;
            BackColor = Color.FromArgb(14, 17, 30);
            AccessibleName = "正在启动 DeTap";
            var art = Path.Combine(AppFolder, "app", "static", "brand", "shenzhi-lean.png");
            if (File.Exists(art)) mascot = Image.FromFile(art);
            logo = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            timer = new System.Windows.Forms.Timer { Interval = 40 };
            timer.Tick += delegate { Invalidate(); };
            if (SystemInformation.IsMenuAnimationEnabled) timer.Start();
        }

        public void Finish() { timer.Stop(); Hide(); }
        public void Fail(string message) { timer.Stop(); error = message; Invalidate(); }

        protected override void OnPaint(PaintEventArgs e)
        {
            base.OnPaint(e);
            var g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.InterpolationMode = InterpolationMode.HighQualityBicubic;
            float unit = g.DpiX / 96f;
            int left = Math.Max(24, Width / 2 - (int)(178 * unit));
            int top = Math.Max(22, Height / 2 - (int)(99 * unit));
            if (mascot != null)
            {
                int height = (int)(240 * unit);
                int width = height * mascot.Width / mascot.Height;
                g.DrawImage(mascot, left + (int)(151 * unit), top - (int)(18 * unit), width, height);
            }
            if (logo != null) g.DrawIcon(logo, new Rectangle(left, top, (int)(48 * unit), (int)(48 * unit)));
            using (var title = new Font("Segoe UI", 28, FontStyle.Bold))
            using (var label = new Font("Microsoft YaHei UI", 10))
            using (var text = new SolidBrush(Color.FromArgb(225, 232, 255)))
            {
                g.DrawString("DeTap", title, text, left - 3, top + 56 * unit);
                g.DrawString(error == null ? "正在准备音频工作台…" : "DeTap 启动失败\n" + error,
                    label, text, left, top + 113 * unit);
            }
            if (error != null) return;
            for (int i = 0; i < 10; i++)
            {
                double phase = i * .63 + (timer.Enabled ? elapsed.Elapsed.TotalSeconds * 4 : 0);
                float height = (float)(5 + 16 * Math.Abs(Math.Sin(phase))) * unit;
                using (var brush = new SolidBrush(i % 4 == 0 ? Color.FromArgb(240, 204, 122) : Color.FromArgb(103, 131, 232)))
                    g.FillRectangle(brush, left + i * 10 * unit, top + 163 * unit - height / 2, 3 * unit, height);
            }
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                timer.Dispose();
                if (mascot != null) mascot.Dispose();
                if (logo != null) logo.Dispose();
            }
            base.Dispose(disposing);
        }
    }

    private static async Task StartEngine()
    {
        Directory.CreateDirectory(DataFolder);
        string ownerFile = Path.Combine(DataFolder, "desktop-owner.pid");
        File.WriteAllText(ownerFile, Process.GetCurrentProcess().Id.ToString());
        if (await Task.Run((Func<bool>)EngineResponds)) return;
        string folder = AppDomain.CurrentDomain.BaseDirectory;
        var start = new ProcessStartInfo(Path.Combine(folder, "runtime", "python.exe"))
        {
            Arguments = "-E -s -u \"" + Path.Combine(folder, "app", "desktop.py") + "\"",
            WorkingDirectory = folder,
            UseShellExecute = false,
            CreateNoWindow = true
        };
        foreach (string name in new[] { "PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "__PYVENV_LAUNCHER__" })
            start.EnvironmentVariables.Remove(name);
        start.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
        start.EnvironmentVariables["DETAP_DESKTOP_PORT"] = Home.Port.ToString();
        start.EnvironmentVariables["DETAP_NATIVE_WINDOW"] = "1";
        start.EnvironmentVariables["DETAP_DATA_DIR"] = DataFolder;
        start.EnvironmentVariables["DETAP_OWNER_FILE"] = ownerFile;
        using (Process.Start(start)) { }
        for (int tries = 0; tries < 60; tries++)
        {
            if (await Task.Run((Func<bool>)EngineResponds)) return;
            await Task.Delay(250);
        }
        throw new InvalidOperationException("请查看 " + Path.Combine(DataFolder, "desktop.log") + "。");
    }

    private static bool EngineResponds()
    {
        try
        {
            var request = (HttpWebRequest)WebRequest.Create(new Uri(Home, "api/desktop-ready"));
            request.Proxy = null;
            request.Timeout = 300;
            using (var response = (HttpWebResponse)request.GetResponse())
                return response.StatusCode == HttpStatusCode.OK && response.Headers["X-DeTap-Desktop"] == "1";
        }
        catch (WebException) { return false; }
    }
}
