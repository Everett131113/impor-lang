// Impor 编辑器（独立版）启动器 —— 薄壳，不打包 Python，也不需要本机装 Python。
//
// 目录约定（全部相对本 exe 所在目录）：
//   Impor 编辑器.exe
//   runtime\python311\pythonw.exe     私有运行时
//   app\launcher\impor_open.py        桥接入口
//   app\impor\*                        Impor 代码快照
//
// 作用：把拖放/双击带来的文件参数交给 app\launcher\impor_open.py，
// 由私有 pythonw.exe 起真正的界面；PYTHONPATH 指到 app，保证子进程也能找到 impor。
using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

[assembly: System.Reflection.AssemblyTitle("Impor")]
[assembly: System.Reflection.AssemblyDescription("Impor (I++) 独立版编辑器")]
[assembly: System.Reflection.AssemblyCompany("Impor")]
[assembly: System.Reflection.AssemblyProduct("Impor (I++)")]
[assembly: System.Reflection.AssemblyCopyright("Impor (I++)")]
[assembly: System.Reflection.AssemblyVersion("5.9.0.0")]
[assembly: System.Reflection.AssemblyFileVersion("5.9.0.0")]
[assembly: System.Reflection.AssemblyInformationalVersion("5.9.0")]

static class ImporStandalone
{
    [STAThread]
    static int Main(string[] args)
    {
        string baseDir = Path.GetDirectoryName(Application.ExecutablePath);
        string app = Path.Combine(baseDir, "app");
        string py = Path.Combine(baseDir, Path.Combine("runtime", Path.Combine("python311", "pythonw.exe")));
        string bridge = Path.Combine(app, Path.Combine("launcher", "impor_open.py"));

        if (!File.Exists(py))
        {
            Fail("自带运行时缺失：\n" + py + "\n\n安装不完整，请重新解压/重建这个目录。");
            return 2;
        }
        if (!File.Exists(bridge))
        {
            Fail("没找到 app\\launcher\\impor_open.py。\n安装不完整，请重新解压/重建这个目录。");
            return 3;
        }

        ProcessStartInfo psi = new ProcessStartInfo();
        psi.FileName = py;
        psi.WorkingDirectory = app;
        psi.UseShellExecute = false;
        psi.CreateNoWindow = true;
        psi.Arguments = Quote(bridge) + JoinArgs(args);
        // 子进程（kernel3 / impor test / 构建）也按 app 目录找包，不再碰外部 Python
        psi.EnvironmentVariables["PYTHONPATH"] = app;
        psi.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
        psi.EnvironmentVariables["IMPOR_EDITOR_STANDALONE"] = "1";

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
        if (arg == null || arg.Length == 0) return "\"\"";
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
