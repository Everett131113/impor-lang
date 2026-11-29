// Impor 编辑器启动器（薄壳）
// 作用：让「拖到快捷方式上 / 双击 .impor」显示为「用Impor打开」，
// 并把拖进来的文件路径交给真正的 Impor 编辑器打开。
// 真正的 GUI 由本机 pythonw.exe 运行同目录 launcher\impor_open.py 完成，
// 因此本 exe 只负责转交参数，不打包 Python。
using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

[assembly: System.Reflection.AssemblyTitle("Impor")]
[assembly: System.Reflection.AssemblyDescription("Impor (I++) 编辑器启动器")]
[assembly: System.Reflection.AssemblyCompany("Impor")]
[assembly: System.Reflection.AssemblyProduct("Impor (I++)")]
[assembly: System.Reflection.AssemblyCopyright("Impor (I++)")]
[assembly: System.Reflection.AssemblyVersion("5.8.0.0")]
[assembly: System.Reflection.AssemblyFileVersion("5.8.0.0")]
[assembly: System.Reflection.AssemblyInformationalVersion("5.8.0")]

static class ImporLauncher
{
    [STAThread]
    static int Main(string[] args)
    {
        string root = FindRoot();
        string bridge = Path.Combine(Path.Combine(root, "launcher"), "impor_open.py");
        if (!File.Exists(bridge))
        {
            Fail("没找到 launcher\\impor_open.py。\n请确认 Impor 目录是完整的 5.8.0 版本。");
            return 2;
        }

        string py = FindPythonw(root);
        if (py == null)
        {
            Fail("没找到 pythonw.exe。\n请在 launcher\\impor_python.txt 里写入它的完整路径，例如：\nD:\\编程软件\\python3.11\\pythonw.exe");
            return 3;
        }

        ProcessStartInfo psi = new ProcessStartInfo();
        psi.FileName = py;
        psi.WorkingDirectory = root;
        psi.UseShellExecute = false;
        psi.CreateNoWindow = true;
        psi.Arguments = Quote(bridge) + JoinArgs(args);

        try
        {
            Process.Start(psi);
        }
        catch (Exception ex)
        {
            Fail("启动 Impor 失败：" + ex.Message);
            return 4;
        }
        return 0;
    }

    // 从 exe 所在目录向上最多三层寻找 Impor.py，避免 exe 被放在子目录时失联
    static string FindRoot()
    {
        string dir = Path.GetDirectoryName(Application.ExecutablePath);
        for (int i = 0; i < 4 && !string.IsNullOrEmpty(dir); i++)
        {
            if (File.Exists(Path.Combine(dir, "Impor.py") )) return dir;
            dir = Path.GetDirectoryName(dir);
        }
        return Path.GetDirectoryName(Application.ExecutablePath);
    }

    static string FindPythonw(string root)
    {
        // 1) 同目录显式配置（优先级最高，换 Python 时改这一个文件即可）
        string cfg = Path.Combine(Path.Combine(root, "launcher"), "impor_python.txt");
        if (File.Exists(cfg))
        {
            try
            {
                foreach (string line in File.ReadAllLines(cfg))
                {
                    string v = line.Trim();
                    if (v.Length == 0 || v.StartsWith("#")) continue;
                    if (File.Exists(v)) return v;
                }
            }
            catch (IOException) { }
        }

        // 2) 环境变量
        string env = Environment.GetEnvironmentVariable("IMPOR_PYTHONW");
        if (!string.IsNullOrEmpty(env) && File.Exists(env)) return env;

        // 3) 常见安装位置
        foreach (string c in Candidates(root))
        {
            if (File.Exists(c)) return c;
        }

        // 4) PATH
        string path = Environment.GetEnvironmentVariable("PATH");
        if (!string.IsNullOrEmpty(path))
        {
            string[] dirs = path.Split(Path.PathSeparator);
            foreach (string d in dirs)
            {
                if (d.Length == 0) continue;
                string c = Path.Combine(d.Trim(), "pythonw.exe");
                if (File.Exists(c)) return c;
            }
        }
        return null;
    }

    static string[] Candidates(string root)
    {
        string[] fixedList = new string[]
        {
            @"D:\编程软件\python3.11\pythonw.exe",
            @"D:\编程软件\python3.10\pythonw.exe",
            @"C:\Python311\pythonw.exe",
            @"C:\Python310\pythonw.exe",
        };
        string[] roots = new string[]
        {
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),
        };
        int[] versions = new int[] { 313, 312, 311, 310, 39 };
        string[] result = new string[fixedList.Length + roots.Length * versions.Length];
        int n = 0;
        foreach (string f in fixedList) result[n++] = f;
        foreach (string r in roots)
        {
            if (string.IsNullOrEmpty(r)) continue;
            foreach (int v in versions)
            {
                string d = Path.Combine(r, "Python" + v.ToString());
                result[n++] = Path.Combine(d, "pythonw.exe");
            }
        }
        Array.Resize(ref result, n);
        return result;
    }

    static void Fail(string message)
    {
        MessageBox.Show(message, "Impor", MessageBoxButtons.OK, MessageBoxIcon.Error);
    }

    static string JoinArgs(string[] args)
    {
        if (args == null || args.Length == 0) return "";
        StringBuilder sb = new StringBuilder();
        foreach (string a in args)
        {
            sb.Append(' ');
            sb.Append(Quote(a));
        }
        return sb.ToString();
    }

    // 按 Windows 命令行规则给参数加引号
    static string Quote(string arg)
    {
        if (arg == null) return "\"\"";
        if (arg.Length == 0) return "\"\"";
        bool needQuote = false;
        foreach (char c in arg)
        {
            if (c == ' ' || c == '\t' || c == '"') { needQuote = true; break; }
        }
        if (!needQuote) return arg;

        StringBuilder sb = new StringBuilder();
        sb.Append('"');
        int backslashes = 0;
        foreach (char c in arg)
        {
            if (c == '\\')
            {
                sb.Append('\\');
                backslashes++;
            }
            else if (c == '"')
            {
                sb.Append('\\', backslashes + 1);
                sb.Append('"');
                backslashes = 0;
            }
            else
            {
                sb.Append(c);
                backslashes = 0;
            }
        }
        sb.Append('\\', backslashes);
        sb.Append('"');
        return sb.ToString();
    }
}
