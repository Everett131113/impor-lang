// Impor 下载器（安装引导）
// 双击运行 -> 选择安装目录 -> 从 GitHub Release 下载最新 Impor 完整包 zip
// -> 解压到该目录 -> 探测 pythonw 写入 launcher\impor_python.txt -> 桌面创建快捷方式
// 编译：见同目录 build_downloader.cmd（.NET Framework 4.x，无需本机 Python 即可运行）
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using System.IO.Compression;
using System.Web.Script.Serialization;

namespace ImporInstaller
{
    public static class Program
    {

        [STAThread]
        public static int Main(string[] args)
        {
            try { ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12; } catch { }

            if (Array.IndexOf(args, "--check-release") >= 0)
            {
                var a = InstallerCore.ResolveZipAsset();
                Console.WriteLine("name=" + InstallerCore.GetString(a, "name"));
                Console.WriteLine("url=" + InstallerCore.GetString(a, "browser_download_url"));
                return 0;
            }
            if (Array.IndexOf(args, "--check-env") >= 0)
            {
                Console.WriteLine("pythonw=" + InstallerCore.FindPythonw());
                Console.WriteLine("desktop=" + Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory));
                Console.WriteLine("defaultInstall=" + InstallerCore.DefaultInstallDir());
                return 0;
            }

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new InstallerForm());
            return 0;
        }
    }

    public static class InstallerCore
    {
        private const string Owner = "Everett131113";
        private const string Repo = "impor-lang";
        private const string ShortcutName = "Impor 编辑器.lnk";
        public static string DefaultInstallDir()
        {
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "Impor");
        }

        // ---- GitHub Release 解析 ----
        public static Dictionary<string, object> ResolveZipAsset()
        {
            Dictionary<string, object> asset = TryLatest();
            if (asset != null) return asset;
            asset = TryReleases();
            if (asset != null) return asset;
            throw new Exception("在 GitHub Release 里没找到 Impor 完整包 zip（匿名接口可能有频率限制）。请手动从 Releases 页面下载。");
        }

        private static Dictionary<string, object> TryLatest()
        {
            string url = "https://api.github.com/repos/" + Owner + "/" + Repo + "/releases/latest";
            Dictionary<string, object> rel = GetJson(url);
            return PickZip(rel);
        }

        private static Dictionary<string, object> TryReleases()
        {
            string url = "https://api.github.com/repos/" + Owner + "/" + Repo + "/releases?per_page=10";
            string body = DownloadText(url);
            JavaScriptSerializer js = NewSerializer();
            var arr = js.Deserialize<object[]>(body);
            foreach (object o in arr)
            {
                var rel = o as Dictionary<string, object>;
                if (rel == null) continue;
                var a = PickZip(rel);
                if (a != null) return a;
            }
            return null;
        }

        private static Dictionary<string, object> PickZip(Dictionary<string, object> rel)
        {
            if (rel == null || !rel.ContainsKey("assets")) return null;
            var assets = rel["assets"] as System.Collections.IEnumerable;
            if (assets == null) return null;
            foreach (object o in assets)
            {
                var a = o as Dictionary<string, object>;
                if (a == null) continue;
                string name = GetString(a, "name");
                if (name.EndsWith(".zip", StringComparison.OrdinalIgnoreCase)
                    && !name.EndsWith(".sha256", StringComparison.OrdinalIgnoreCase))
                {
                    return a;
                }
            }
            return null;
        }

        private static Dictionary<string, object> GetJson(string url)
        {
            string body = DownloadText(url);
            JavaScriptSerializer js = NewSerializer();
            return js.Deserialize<Dictionary<string, object>>(body);
        }

        public static string GetString(Dictionary<string, object> dict, string key)
        {
            if (dict == null || !dict.ContainsKey(key) || dict[key] == null) return "";
            return dict[key].ToString();
        }
        private static JavaScriptSerializer NewSerializer()
        {
            var js = new JavaScriptSerializer();
            js.MaxJsonLength = 16 * 1024 * 1024;
            return js;
        }

        public static string DownloadText(string url)
        {
            var req = (HttpWebRequest)WebRequest.Create(url);
            req.UserAgent = "impor-installer";
            req.Accept = "application/vnd.github+json";
            req.Timeout = 30000;
            using (var resp = req.GetResponse())
            using (var rs = resp.GetResponseStream())
            using (var sr = new StreamReader(rs, Encoding.UTF8))
                return sr.ReadToEnd();
        }

        public static void DownloadZip(string url, string dest)
        {
            using (var wc = new WebClient())
            {
                wc.Headers.Add("User-Agent", "impor-installer");
                wc.DownloadFile(url, dest);
            }
        }

        // ---- 解压 ----
        public static void ExtractZip(string zipPath, string installDir)
        {
            Directory.CreateDirectory(installDir);
            using (var archive = ZipFile.OpenRead(zipPath))
            {
                foreach (var entry in archive.Entries)
                {
                    if (string.IsNullOrEmpty(entry.Name)) continue; // 目录条目
                    string target = Path.Combine(installDir, entry.FullName);
                    Directory.CreateDirectory(Path.GetDirectoryName(target));
                    using (var es = entry.Open())
                    using (var fs = File.Create(target))
                        es.CopyTo(fs);
                }
            }
        }

        // ---- pythonw 探测与写入 ----
        public static string FindPythonw()
        {
            string env = Environment.GetEnvironmentVariable("IMPOR_PYTHONW");
            if (!string.IsNullOrEmpty(env) && File.Exists(env)) return env;

            // 固定常见安装目录优先，避免误选中某个打包进来的运行时
            var roots = new[]
            {
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData) + @"\Programs\Python",
                @"C:\Python",
                @"D:\编程软件"
            };
            var names = new[] { "python3.13", "python3.12", "python3.11", "python3.10", "Python313", "Python312", "Python311", "Python310" };
            foreach (var root in roots)
                foreach (var n in names)
                {
                    string c = Path.Combine(root, n, "pythonw.exe");
                    if (File.Exists(c)) return c;
                }

            // PATH 兜底
            var path = Environment.GetEnvironmentVariable("PATH");
            if (!string.IsNullOrEmpty(path))
                foreach (string d in path.Split(Path.PathSeparator))
                {
                    string c = Path.Combine(d.Trim(), "pythonw.exe");
                    if (File.Exists(c)) return c;
                }
            return null;
        }

        public static void PatchPythonConfig(string installDir)
        {
            string py = FindPythonw();
            string cfg = Path.Combine(installDir, "launcher", "impor_python.txt");
            if (py == null)
            {
                // 找不到就保留包内默认配置，启动器会弹窗提示
                return;
            }
            File.WriteAllText(cfg, py + Environment.NewLine, new UTF8Encoding(false));
        }

        // ---- 桌面快捷方式 ----
        public static void CreateShortcut(string installDir)
        {
            string target = Path.Combine(installDir, "Impor编辑器.exe");
            string icon = Path.Combine(installDir, "impor-lang.ico");
            string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            string lnk = Path.Combine(desktop, ShortcutName);

            var shellType = Type.GetTypeFromProgID("WScript.Shell");
            var shell = Activator.CreateInstance(shellType);
            var sc = shellType.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { lnk });
            var scType = sc.GetType();
            scType.InvokeMember("TargetPath", BindingFlags.SetProperty, null, sc, new object[] { target });
            scType.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, sc, new object[] { installDir });
            if (File.Exists(icon))
                scType.InvokeMember("IconLocation", BindingFlags.SetProperty, null, sc, new object[] { icon + ",0" });
            scType.InvokeMember("Description", BindingFlags.SetProperty, null, sc, new object[] { "Impor (I++) 编辑器" });
            scType.InvokeMember("Save", BindingFlags.InvokeMethod, null, sc, null);
        }
    }

    public class InstallerForm : Form
    {
        private TextBox dirBox;
        private Button browseBtn;
        private Button installBtn;
        private Button openBtn;
        private Label status;
        private ProgressBar bar;
        private string installDir;

        public InstallerForm()
        {
            Text = "Impor (I++) 下载器";
            Width = 560; Height = 300;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;

            var title = new Label
            {
                Text = "Impor (I++) 自制编程语言 · 完整包安装",
                Font = new Font(Font.FontFamily, 12F, FontStyle.Bold),
                Left = 16, Top = 14, Width = 520
            };
            dirBox = new TextBox { Left = 16, Top = 52, Width = 380, Text = InstallerCore.DefaultInstallDir() };
            browseBtn = new Button { Text = "浏览…", Left = 406, Top = 50, Width = 100 };
            installBtn = new Button { Text = "下载并安装", Left = 16, Top = 96, Width = 160, Height = 32 };
            openBtn = new Button { Text = "打开安装目录", Left = 190, Top = 96, Width = 140, Height = 32, Enabled = false };
            status = new Label { Left = 16, Top = 146, Width = 520, Height = 40, ForeColor = Color.DimGray };
            bar = new ProgressBar { Left = 16, Top = 190, Width = 520, Height = 18, Style = ProgressBarStyle.Marquee };

            browseBtn.Click += delegate {
                using (var dlg = new FolderBrowserDialog())
                {
                    dlg.Description = "选择 Impor 安装目录（文件将解压到所选目录下的 Impor 文件夹）";
                    if (Directory.Exists(dirBox.Text)) dlg.SelectedPath = dirBox.Text;
                    if (dlg.ShowDialog(this) == DialogResult.OK)
                        dirBox.Text = Path.Combine(dlg.SelectedPath, "Impor");
                }
            };

            installBtn.Click += delegate { StartInstall(); };
            openBtn.Click += delegate { Process.Start(installDir); };

            Controls.Add(title); Controls.Add(dirBox); Controls.Add(browseBtn);
            Controls.Add(installBtn); Controls.Add(openBtn); Controls.Add(status); Controls.Add(bar);
        }

        private void StartInstall()
        {
            installDir = dirBox.Text.Trim();
            if (string.IsNullOrEmpty(installDir))
            {
                MessageBox.Show("请先选择安装目录。", "Impor 下载器");
                return;
            }
            installBtn.Enabled = false;
            openBtn.Enabled = false;
            bar.Visible = true;

            ThreadPool.QueueUserWorkItem(delegate {
                try
                {
                    SetStatus("正在查询 GitHub 最新版本…");
                    var asset = InstallerCore.ResolveZipAsset();
                    string url = InstallerCore.GetString(asset, "browser_download_url");
                    string zipName = InstallerCore.GetString(asset, "name");

                    SetStatus("正在下载 " + zipName + " …");
                    string tmp = Path.Combine(Path.GetTempPath(), zipName);
                    InstallerCore.DownloadZip(url, tmp);

                    SetStatus("正在解压到 " + installDir + " …");
                    InstallerCore.ExtractZip(tmp, installDir);

                    SetStatus("正在写入解释器路径配置…");
                    InstallerCore.PatchPythonConfig(installDir);

                    SetStatus("正在创建桌面快捷方式…");
                    InstallerCore.CreateShortcut(installDir);

                    try { File.Delete(tmp); } catch { }

                    SetStatus("完成！桌面已创建「Impor 编辑器」快捷方式。");
                    Invoke(new MethodInvoker(delegate { openBtn.Enabled = true; bar.Visible = false; }));
                }
                catch (Exception ex)
                {
                    SetStatus("安装失败：" + ex.Message);
                    Invoke(new MethodInvoker(delegate { installBtn.Enabled = true; bar.Visible = false; }));
                    MessageBox.Show(ex.Message, "Impor 下载器", MessageBoxButtons.OK, MessageBoxIcon.Error);
                }
            });
        }

        private void SetStatus(string text)
        {
            if (status.IsDisposed) return;
            status.Invoke(new MethodInvoker(delegate { status.Text = text; }));
        }
    }
}