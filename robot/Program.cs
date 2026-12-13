using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;
using System.Text.Json;
namespace ManagedRobot;
internal static class Program
{
    public static async Task<int> Main(string[] args)
    {
        RobotConfig? config = null;
        try
        {
            string configPath = System.IO.Path.Combine(AppContext.BaseDirectory, "robot.json"); bool once = false, foreground = false;
            for (int i = 0; i < args.Length; i++)
                switch (args[i])
                {
                    case "--config" when i + 1 < args.Length: configPath = System.IO.Path.GetFullPath(args[++i]); break;
                    case "--once": once = true; break;
                    case "--foreground": foreground = true; break;
                    default: throw new PolicyException("Supported arguments: --config <path> --foreground --once");
                }
            config = JsonSerializer.Deserialize<RobotConfig>(await File.ReadAllTextAsync(configPath), new JsonSerializerOptions { UnmappedMemberHandling = System.Text.Json.Serialization.JsonUnmappedMemberHandling.Disallow }) ?? throw new PolicyException("Robot config empty");
            config = config with { SourcePath = configPath }; LocalSecurity.ProtectDirectory(config.StateDirectory);
            var builder = Host.CreateApplicationBuilder();
#if !LINUX_ROBOT
            if (!foreground) builder.Services.AddWindowsService(options => options.ServiceName = config.ServiceName);
#endif
            builder.Logging.ClearProviders(); builder.Logging.AddProvider(new FileLoggerProvider(System.IO.Path.Combine(config.StateDirectory, "robot.log")));
            builder.Services.Configure<HostOptions>(options => options.ShutdownTimeout = TimeSpan.FromSeconds(65));
            builder.Services.AddSingleton(config); builder.Services.AddSingleton(new RunOptions(once));
            builder.Services.AddSingleton(_ => new StateStore(config.StateDirectory, config.MaxCacheBytes));
#if LINUX_ROBOT
            if (!OperatingSystem.IsLinux() || LinuxNative.GetEffectiveUserId() != 0) throw new PolicyException("Linux robot requires root systemd service");
            builder.Services.AddSingleton<IRebootSystem, LinuxRebootSystem>();
            builder.Services.AddSingleton<IAutoLoginSystem, LinuxAutoLoginSystem>();
            builder.Services.AddSingleton<IManagedTools>(services => new LinuxTools(services.GetRequiredService<IRebootSystem>().Boot.BootId));
#else
            builder.Services.AddSingleton<IRebootSystem, WindowsRebootSystem>();
            builder.Services.AddSingleton<IAutoLoginSystem>(_ => new WindowsAutoLoginSystem(config.StateDirectory));
            builder.Services.AddSingleton<IManagedTools>(services => new WindowsTools(services.GetRequiredService<IRebootSystem>().Boot.BootId));
#endif
            builder.Services.AddSingleton(_ => new HttpClient(new HttpClientHandler { AllowAutoRedirect = false, UseProxy = false }));
            builder.Services.AddSingleton<RobotRuntime>(); builder.Services.AddHostedService<RobotWorker>();
            using var host = builder.Build(); await host.RunAsync(); return Environment.ExitCode;
        }
        catch (Exception ex)
        {
            if (config is not null && Directory.Exists(config.StateDirectory))
                try { await File.AppendAllTextAsync(System.IO.Path.Combine(config.StateDirectory, "robot.log"), DateTimeOffset.UtcNow.ToString("O") + " STARTUP_FAILED " + ex.GetType().Name + "\n"); } catch { }
            return 1;
        }
    }
}
public sealed record RunOptions(bool Once);
sealed class RobotWorker(RobotRuntime runtime, RunOptions options, IHostApplicationLifetime application, ILogger<RobotWorker> logger) : BackgroundService
{
    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        logger.LogInformation("Robot background service started");
        try { if (options.Once) { await runtime.Once(stoppingToken); application.StopApplication(); } else await runtime.Run(stoppingToken); }
        catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested) { }
        catch (Exception ex)
        {
            logger.LogError("Robot failed: {ErrorType} at {Location}", ex.GetType().Name, ex.StackTrace); Environment.ExitCode = 1;
            // SCM must observe a failed process, rather than a successful graceful SERVICE_STOPPED.
#if !LINUX_ROBOT
            if (!options.Once && Microsoft.Extensions.Hosting.WindowsServices.WindowsServiceHelpers.IsWindowsService()) Environment.Exit(1);
#endif
            application.StopApplication();
        }
    }
}
sealed class FileLoggerProvider(string path) : ILoggerProvider
{
    readonly string logPath = path;
    readonly object gate = new();
    public ILogger CreateLogger(string categoryName) => new FileLogger(this, categoryName);
    public void Dispose() { }
    sealed class FileLogger(FileLoggerProvider provider, string category) : ILogger
    {
        public IDisposable? BeginScope<TState>(TState state) where TState : notnull => null;
        public bool IsEnabled(LogLevel logLevel) => logLevel >= LogLevel.Information;
        public void Log<TState>(LogLevel level, EventId id, TState state, Exception? exception, Func<TState, Exception?, string> formatter)
        {
            if (!IsEnabled(level)) return;
            lock (provider.gate)
                try
                {
                    if (File.Exists(provider.logPath) && new FileInfo(provider.logPath).Length > 10_000_000) File.Move(provider.logPath, provider.logPath + ".1", true);
                    File.AppendAllText(provider.logPath, DateTimeOffset.UtcNow.ToString("O") + " " + level + " " + category + " " + formatter(state, null) + "\n");
                }
                catch { /* Audit remains in SQLite; log failure must never prompt a local user. */ }
        }
    }
}
