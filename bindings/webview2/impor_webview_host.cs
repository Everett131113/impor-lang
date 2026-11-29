// impor_webview_host.cs —— Impor 的 A 档二：原生窗口 + WebView2 的 HTML 外壳（v5.10.0）
//
// 设计理由：WebView2 是 COM 组件，而 Impor 的 FFI 只有"调用/返回"，没有回调，
// 在纯 C + tcc 里手搓 COM vtable 既不稳定也没必要。这里用 .NET Framework 自带的
// csc.exe 编一个独立宿主 exe（只依赖 WebView2 的官方托管库 + WebView2Loader.dll），
// Impor 侧用一次 ShellExecuteW 启动它即可。
//
// v5.10.0 的两个变化：
//   1. 双向通信默认走**命名管道**（--pipe 名字），不再靠 200ms 文件轮询：
//      Impor -> 页面：往管道写一行 JS，宿主立即 ExecuteScriptAsync；
//      页面 -> Impor：chrome.webview.postMessage(obj)，宿主立刻把 JSON 写回管道。
//      文件总线（--bus-in / --bus-out）保留，作为低版本兼容和不支持管道时的退路。
//   2. 管道用后台线程做阻塞读（PipeOptions.Asynchronous + 独立线程），
//      UI 线程只做 ExecuteScriptAsync，跨线程靠一个 30ms 的取件定时器，不直接碰控件。
//
// 用法：
//   impor_webview_host.exe --html page.html --title "标题" --w 1024 --h 700
//                          [--pipe impor_webview_bus]
//                          [--bus-in in.txt] [--bus-out out.txt]
//                          [--shot out.png --shot-delay 2000] [--devtools]
//
// 管道行协议（一行一条，\n 结尾，UTF-8）：
//   宿主 -> Impor：页面消息是 JSON；宿主自身日志以 "#log " 开头
//   Impor -> 宿主：一行一段 JS；"#log xxx" 只记日志不执行

using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.IO.Pipes;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;
using WinTimer = System.Windows.Forms.Timer;

public class WebHost : Form
{
    private WebView2 web;
    private string html;
    private string busIn;
    private string busOut;
    private long busPos;
    private WinTimer pollTimer;
    private WinTimer busTimer;
    private WinTimer shotTimer;
    private string shotPath;
    private int shotDelay = 2000;
    private bool _devtools;

    // 管道
    private string pipeName;
    private NamedPipeServerStream pipe;
    private StreamWriter pipeWriter;
    private readonly object pipeLock = new object();
    private readonly Queue<string> pipeOutbox = new Queue<string>();
    private readonly Queue<string> jsInbox = new Queue<string>();
    private readonly object jsLock = new object();
    private bool webReady = false;
    private volatile bool stopping = false;

    public WebHost(string[] argv)
    {
        string title = "Impor 应用";
        int w = 1024, h = 700;
        for (int i = 0; i < argv.Length; i++)
        {
            string a = argv[i];
            if (a == "--html" && i + 1 < argv.Length) html = argv[++i];
            else if (a == "--title" && i + 1 < argv.Length) title = argv[++i];
            else if (a == "--w" && i + 1 < argv.Length) w = int.Parse(argv[++i]);
            else if (a == "--h" && i + 1 < argv.Length) h = int.Parse(argv[++i]);
            else if (a == "--pipe" && i + 1 < argv.Length) pipeName = argv[++i];
            else if (a == "--bus-in" && i + 1 < argv.Length) busIn = argv[++i];
            else if (a == "--bus-out" && i + 1 < argv.Length) busOut = argv[++i];
            else if (a == "--shot" && i + 1 < argv.Length) shotPath = argv[++i];
            else if (a == "--shot-delay" && i + 1 < argv.Length) shotDelay = int.Parse(argv[++i]);
            else if (a == "--devtools") _devtools = true;
        }
        if (html == null)
        {
            MessageBox.Show("缺少 --html 参数", "Impor", MessageBoxButtons.OK, MessageBoxIcon.Error);
            Environment.Exit(2);
        }

        Text = title;
        Width = w;
        Height = h;
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = Color.White;

        web = new WebView2();
        web.Dock = DockStyle.Fill;
        Controls.Add(web);
        Load += OnLoadForm;
        FormClosed += delegate { stopping = true; ClosePipe(); Application.Exit(); };
        AppDomain.CurrentDomain.UnhandledException += delegate(object s, UnhandledExceptionEventArgs e)
        {
            Log("unhandled: " + e.ExceptionObject);
        };
        // 每次启动清空输出总线，避免把上一次会话的消息读进来
        if (busOut != null) { try { File.WriteAllBytes(busOut, new byte[0]); } catch { } }

        // 取件定时器：把管道收到的 JS 交回 UI 线程执行
        busTimer = new WinTimer();
        busTimer.Interval = 30;
        busTimer.Tick += OnBusTick;
        busTimer.Start();

        if (pipeName != null) StartPipeServer();
    }

    // ---------------- 管道 ----------------

    private void StartPipeServer()
    {
        var t = new Thread(PipeLoop);
        t.IsBackground = true;
        t.Name = "impor-pipe";
        t.Start();
    }

    private void PipeLoop()
    {
        while (!stopping)
        {
            try
            {
                var s = new NamedPipeServerStream(pipeName, PipeDirection.InOut, 1,
                        PipeTransmissionMode.Byte, PipeOptions.Asynchronous);
                s.WaitForConnection();
                lock (pipeLock)
                {
                    pipe = s;
                    pipeWriter = new StreamWriter(s, new UTF8Encoding(false));
                    pipeWriter.AutoFlush = true;
                    while (pipeOutbox.Count > 0)
                    {
                        try { pipeWriter.WriteLine(pipeOutbox.Dequeue()); } catch { break; }
                    }
                }
                Log("pipe connected");
                var reader = new StreamReader(s, new UTF8Encoding(false));
                string line;
                while ((line = reader.ReadLine()) != null)
                {
                    line = line.TrimEnd('\r');
                    if (line.Length == 0) continue;
                    if (line.StartsWith("#log"))
                    {
                        Log("impor: " + line.Substring(4).Trim());
                        continue;
                    }
                    lock (jsLock) { jsInbox.Enqueue(line); }
                }
                Log("pipe disconnected");
            }
            catch (Exception ex)
            {
                Log("pipe error: " + ex.Message);
            }
            finally
            {
                ClosePipe();
            }
            Thread.Sleep(150);
        }
    }

    private void ClosePipe()
    {
        lock (pipeLock)
        {
            try { if (pipeWriter != null) pipeWriter.Dispose(); } catch { }
            try { if (pipe != null) pipe.Dispose(); } catch { }
            pipeWriter = null;
            pipe = null;
        }
    }

    // 宿主 -> Impor：一行一条
    private void Send(string line)
    {
        lock (pipeLock)
        {
            if (pipeWriter == null)
            {
                if (pipeOutbox.Count < 256) pipeOutbox.Enqueue(line);
                return;
            }
            try { pipeWriter.WriteLine(line); }
            catch { try { pipeWriter = null; } catch { } }
        }
    }

    private void OnBusTick(object sender, EventArgs e)
    {
        if (!webReady || web.CoreWebView2 == null) return;
        List<string> batch = null;
        lock (jsLock)
        {
            if (jsInbox.Count > 0)
            {
                batch = new List<string>(jsInbox);
                jsInbox.Clear();
            }
        }
        if (batch == null) return;
        foreach (string js in batch)
        {
            try { web.CoreWebView2.ExecuteScriptAsync(js); }
            catch (Exception ex) { Log("exec error: " + ex.Message); }
        }
    }

    // ---------------- 文件总线（兼容保留） ----------------

    private void Log(string msg)
    {
        Send("#log " + msg.Replace("\r", " ").Replace("\n", " "));
        if (busOut != null)
        {
            try
            {
                using (var fs = new FileStream(busOut, FileMode.Append, FileAccess.Write, FileShare.ReadWrite))
                {
                    var bytes = Encoding.UTF8.GetBytes("#log " + msg + "\r\n");
                    fs.Write(bytes, 0, bytes.Length);
                }
            }
            catch { }
        }
    }

    private void AppendLine(string path, string text)
    {
        if (path == null) return;
        try
        {
            using (var fs = new FileStream(path, FileMode.Append, FileAccess.Write, FileShare.ReadWrite))
            {
                var bytes = Encoding.UTF8.GetBytes(text.Replace("\r", " ").Replace("\n", " ") + "\r\n");
                fs.Write(bytes, 0, bytes.Length);
            }
        }
        catch { }
    }

    private void OnPollTick(object sender, EventArgs e)
    {
        if (web.CoreWebView2 == null) return;
        try
        {
            if (!File.Exists(busIn)) return;
            byte[] all = File.ReadAllBytes(busIn);
            int start = (int)busPos;
            if (all.Length <= start) return;
            int lastNl = -1;
            for (int i = all.Length - 1; i >= start; i--)
            {
                if (all[i] == (byte)'\n') { lastNl = i; break; }
            }
            if (lastNl < start) return;
            string chunk = Encoding.UTF8.GetString(all, start, lastNl - start + 1);
            busPos = lastNl + 1;
            foreach (string raw in chunk.Split('\n'))
            {
                string line = raw.TrimEnd('\r');
                if (line.Length == 0) continue;
                if (line.StartsWith("#")) continue;
                web.CoreWebView2.ExecuteScriptAsync(line);
            }
        }
        catch (Exception ex)
        {
            Log("poll error: " + ex.Message);
        }
    }

    // ---------------- WebView2 ----------------

    private async void OnLoadForm(object sender, EventArgs e)
    {
        try
        {
            var env = await CoreWebView2Environment.CreateAsync(null, null, null);
            await web.EnsureCoreWebView2Async(env);

            if (_devtools) web.CoreWebView2.Settings.AreDevToolsEnabled = true;
            web.CoreWebView2.Settings.AreDefaultContextMenusEnabled = true;
            web.CoreWebView2.Settings.IsStatusBarEnabled = false;

            web.CoreWebView2.WebMessageReceived += delegate(object s, CoreWebView2WebMessageReceivedEventArgs ev)
            {
                Send(ev.WebMessageAsJson);
                AppendLine(busOut, ev.WebMessageAsJson);
            };
            web.CoreWebView2.ProcessFailed += delegate(object s, CoreWebView2ProcessFailedEventArgs ev)
            {
                Log("process failed: " + ev.ProcessFailedKind);
            };
            web.CoreWebView2.NavigationCompleted += delegate(object s, CoreWebView2NavigationCompletedEventArgs ev)
            {
                if (!ev.IsSuccess) Log("navigation failed: " + ev.WebErrorStatus);
                if (shotPath != null)
                {
                    shotTimer = new WinTimer();
                    shotTimer.Interval = shotDelay;
                    shotTimer.Tick += OnShotTick;
                    shotTimer.Start();
                }
            };

            string navUrl;
            if (html.StartsWith("http://") || html.StartsWith("https://") || html.StartsWith("file:"))
                navUrl = html;
            else
            {
                string full = Path.GetFullPath(html);
                Log("html exists: " + File.Exists(full) + " -> " + full);
                navUrl = new Uri(full).AbsoluteUri;
            }
            Log("navigate: " + navUrl);
            webReady = true;
            web.CoreWebView2.Navigate(navUrl);

            if (busIn != null)
            {
                pollTimer = new WinTimer();
                pollTimer.Interval = 200;
                pollTimer.Tick += OnPollTick;
                pollTimer.Start();
            }
        }
        catch (Exception ex)
        {
            Log("init failed: " + ex.Message);
            MessageBox.Show("WebView2 初始化失败：\r\n" + ex.Message +
                            "\r\n请确认已安装 Microsoft Edge WebView2 Runtime。",
                            "Impor", MessageBoxButtons.OK, MessageBoxIcon.Error);
            Environment.Exit(3);
        }
    }

    private async void OnShotTick(object sender, EventArgs e)
    {
        shotTimer.Stop();
        try
        {
            using (var fs = new FileStream(shotPath, FileMode.Create, FileAccess.Write))
            {
                await web.CoreWebView2.CapturePreviewAsync(
                    CoreWebView2CapturePreviewImageFormat.Png, fs);
            }
            Log("shot saved: " + shotPath);
        }
        catch (Exception ex)
        {
            Log("shot failed: " + ex.Message);
        }
        Close();
    }

    [STAThread]
    public static void Main(string[] argv)
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new WebHost(argv));
    }
}
