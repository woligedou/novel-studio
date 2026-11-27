using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;
using System.Windows.Forms;

[assembly: AssemblyTitle("小说工作台启动器")]
[assembly: AssemblyDescription("本机自用启动器，复用现有 Python 后台管理逻辑")]
[assembly: AssemblyCompany("小说工作台（本机自用）")]
[assembly: AssemblyProduct("小说工作台")]
[assembly: AssemblyVersion("0.3.0.0")]
[assembly: AssemblyFileVersion("0.3.0.0")]

internal static class StudioLauncher
{
    [STAThread]
    private static int Main(string[] args)
    {
        bool quiet = Array.IndexOf(args, "--no-browser") >= 0 || Array.IndexOf(args, "--check-launcher") >= 0;
        try
        {
            string root = AppDomain.CurrentDomain.BaseDirectory;
            string script = Path.Combine(root, "launch_studio.py");
            if (!File.Exists(script)) throw new Exception("找不到 launch_studio.py，请将启动器放回小说工作台目录。");
            string profile = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
            string configured = Environment.GetEnvironmentVariable("NOVEL_STUDIO_PYTHON");
            string python = null;
            foreach (string candidate in new string[] { configured, Path.Combine(profile, "py312", "python.exe"),
                Path.Combine(profile, ".cache", "codex-runtimes", "codex-primary-runtime", "dependencies", "python", "python.exe") })
            {
                if (!String.IsNullOrWhiteSpace(candidate) && File.Exists(candidate)) { python = candidate; break; }
            }
            if (python == null) throw new Exception("找不到 Python，请用 NOVEL_STUDIO_PYTHON 指定 Python 3.11+ 的完整路径。");
            string arguments = "-X utf8 \"" + script + "\"";
            bool checkOnly = false;
            foreach (string arg in args)
            {
                if (arg == "--check-launcher") { checkOnly = true; continue; }
                if (arg != "--no-browser" && arg != "--restart") throw new Exception("不支持的启动参数。");
                arguments += " " + arg;
            }
            // 诊断只核对路径，不启动后台、不打开浏览器，也不读作品或密钥。
            if (checkOnly) return 0;
            var info = new ProcessStartInfo(python, arguments);
            info.WorkingDirectory = root;
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.RedirectStandardError = true;
            info.RedirectStandardOutput = true;
            info.StandardErrorEncoding = Encoding.UTF8;
            info.StandardOutputEncoding = Encoding.UTF8;
            using (var process = new Process())
            {
                var errors = new StringBuilder();
                process.StartInfo = info;
                process.OutputDataReceived += delegate { };
                process.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e) { if (e.Data != null) errors.AppendLine(e.Data); };
                process.Start();
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                process.WaitForExit();
                if (process.ExitCode != 0 && !quiet) MessageBox.Show(errors.Length > 0 ? errors.ToString() : "启动失败，请检查后台日志。", "小说工作台", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return process.ExitCode;
            }
        }
        catch (Exception error)
        {
            if (!quiet) MessageBox.Show(error.Message, "小说工作台", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
