using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

internal static class Launcher
{
    [STAThread]
    private static void Main()
    {
        string folder = AppDomain.CurrentDomain.BaseDirectory;
        var start = new ProcessStartInfo
        {
            FileName = Path.Combine(folder, "runtime", "python.exe"),
            Arguments = "-E -s -u \"" + Path.Combine(folder, "app", "desktop.py") + "\"",
            WorkingDirectory = folder,
            UseShellExecute = false,
            CreateNoWindow = true
        };
        foreach (string name in new[] { "PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "__PYVENV_LAUNCHER__" })
            start.EnvironmentVariables.Remove(name);
        start.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
        try
        {
            using (Process.Start(start)) { }
        }
        catch (Exception error)
        {
            MessageBox.Show("无法启动 DeTap，请确认完整解压了便携文件夹。\n" + error.Message,
                "DeTap", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}
