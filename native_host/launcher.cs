using System;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Text;
using System.Threading;

internal static class BiliNativeLauncher
{
    private const string HealthUrl = "http://127.0.0.1:8765/api/health";

    private static bool IsHealthy()
    {
        try
        {
            var request = (HttpWebRequest)WebRequest.Create(HealthUrl);
            request.Timeout = 800;
            request.ReadWriteTimeout = 800;
            using (var response = (HttpWebResponse)request.GetResponse())
            using (var reader = new StreamReader(response.GetResponseStream()))
            {
                return response.StatusCode == HttpStatusCode.OK &&
                    reader.ReadToEnd().Contains("bili-local-summary");
            }
        }
        catch
        {
            return false;
        }
    }

    private static string StartService()
    {
        if (IsHealthy())
            return "{\"ok\":true,\"started\":false}";

        try
        {
            var hostDirectory = AppDomain.CurrentDomain.BaseDirectory.TrimEnd(
                Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            var projectRootFile = Path.Combine(hostDirectory, "project_root.txt");
            if (!File.Exists(projectRootFile))
                return Error("找不到项目路径配置：" + projectRootFile);
            var projectRoot = File.ReadAllText(projectRootFile, Encoding.UTF8).Trim();
            var serverPath = Path.Combine(projectRoot, "app", "server.py");
            if (!File.Exists(serverPath))
                return Error("找不到本地服务：" + serverPath);

            var pythonwFile = Path.Combine(hostDirectory, "pythonw_path.txt");
            if (!File.Exists(pythonwFile))
                return Error("找不到 Python 路径配置：" + pythonwFile);
            var pythonw = File.ReadAllText(pythonwFile, Encoding.UTF8).Trim();
            if (!File.Exists(pythonw))
                return Error("找不到 Python：" + pythonw);
            var workspaceFile = Path.Combine(hostDirectory, "workspace_root.txt");
            if (!File.Exists(workspaceFile))
                return Error("找不到工作目录配置：" + workspaceFile);
            var workspaceRoot = File.ReadAllText(workspaceFile, Encoding.UTF8).Trim();

            var startInfo = new ProcessStartInfo
            {
                FileName = pythonw,
                Arguments = "\"" + serverPath + "\"",
                WorkingDirectory = projectRoot,
                UseShellExecute = false,
                CreateNoWindow = true,
                WindowStyle = ProcessWindowStyle.Hidden
            };
            startInfo.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";
            startInfo.EnvironmentVariables["HF_HOME"] = Path.Combine(workspaceRoot, "cache", "huggingface");
            startInfo.EnvironmentVariables["TORCH_HOME"] = Path.Combine(workspaceRoot, "cache", "torch");
            Process.Start(startInfo);

            for (var attempt = 0; attempt < 40; attempt++)
            {
                Thread.Sleep(250);
                if (IsHealthy())
                    return "{\"ok\":true,\"started\":true}";
            }
            return Error("本地服务启动超时");
        }
        catch (Exception exception)
        {
            return Error(exception.GetType().Name + ": " + exception.Message);
        }
    }

    private static string Error(string message)
    {
        return "{\"ok\":false,\"error\":\"" + EscapeJson(message) + "\"}";
    }

    private static string EscapeJson(string value)
    {
        return value.Replace("\\", "\\\\").Replace("\"", "\\\"")
            .Replace("\r", "\\r").Replace("\n", "\\n");
    }

    private static void WriteNativeMessage(string json)
    {
        var payload = Encoding.UTF8.GetBytes(json);
        var stdout = Console.OpenStandardOutput();
        var length = BitConverter.GetBytes(payload.Length);
        stdout.Write(length, 0, length.Length);
        stdout.Write(payload, 0, payload.Length);
        stdout.Flush();
    }

    private static bool ReadNativeMessage()
    {
        var stdin = Console.OpenStandardInput();
        var length = new byte[4];
        if (stdin.Read(length, 0, 4) != 4)
            return false;
        var payloadLength = BitConverter.ToInt32(length, 0);
        if (payloadLength <= 0 || payloadLength > 1024 * 1024)
            return false;
        var payload = new byte[payloadLength];
        var offset = 0;
        while (offset < payloadLength)
        {
            var read = stdin.Read(payload, offset, payloadLength - offset);
            if (read <= 0) return false;
            offset += read;
        }
        return true;
    }

    public static int Main(string[] args)
    {
        if (args.Length == 1 && args[0] == "--test")
        {
            Console.WriteLine(StartService());
            return 0;
        }
        if (!ReadNativeMessage())
            return 1;
        WriteNativeMessage(StartService());
        return 0;
    }
}
