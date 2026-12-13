using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

namespace SpotiTaggerLauncher
{
    internal static class Program
    {
        [STAThread]
        private static void Main(string[] args)
        {
            try
            {
                string baseDir = AppDomain.CurrentDomain.BaseDirectory;
                string pythonw = Path.Combine(baseDir, ".venv", "Scripts", "pythonw.exe");
                string appPy = Path.Combine(baseDir, "app.py");

                if (!File.Exists(pythonw) || !File.Exists(appPy))
                {
                    MessageBox.Show(
                        "No se encontró el entorno de SpotiTagger en:\n" + baseDir,
                        "SpotiTagger",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error
                    );
                    return;
                }

                string extraArgs = args.Length > 0 ? " " + string.Join(" ", args) : "";
                var psi = new ProcessStartInfo
                {
                    FileName = pythonw,
                    Arguments = "\"" + appPy + "\"" + extraArgs,
                    WorkingDirectory = baseDir,
                    UseShellExecute = false,
                    CreateNoWindow = true
                };

                Process.Start(psi);
            }
            catch (Exception ex)
            {
                MessageBox.Show(
                    "Error al abrir SpotiTagger:\n" + ex.Message,
                    "SpotiTagger",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
            }
        }
    }
}
