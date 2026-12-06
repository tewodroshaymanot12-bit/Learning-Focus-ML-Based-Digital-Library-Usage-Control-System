using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Windows;
using System.Windows.Threading;
using LearningFocus.App.Models;
using LearningFocus.App.Services;

namespace LearningFocus.App;

public partial class MainWindow : Window
{
    private static readonly TimeSpan SamplingInterval = TimeSpan.FromSeconds(5);
    private readonly DashboardApiClient _dashboardApi;
    private readonly DispatcherTimer _applicationMonitorTimer = new()
    {
        Interval = SamplingInterval
    };
    private bool _isRefreshing;
    private bool _isMonitoring;
    private bool _isUpdatingDashboard;
    private DashboardSummary? _currentSummary;
    private string? _lastForegroundExecutable;
    private DateTimeOffset _lastForegroundSample;
    private bool _lastSampleWasBlocked;
    private int _lastCloseRequestProcessId;

    [DllImport("user32.dll")]
    private static extern nint GetForegroundWindow();

    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(nint window, out uint processId);

    public MainWindow()
    {
        InitializeComponent();
        _dashboardApi = new DashboardApiClient(FindBridgeTokenPath());
        Loaded += async (_, _) => await RefreshDashboardAsync();
        _applicationMonitorTimer.Tick += ApplicationMonitorTimer_Tick;
        Closed += (_, _) =>
        {
            _applicationMonitorTimer.Stop();
            _dashboardApi.Dispose();
        };
    }

    private async void RefreshButton_Click(object sender, RoutedEventArgs e)
    {
        await RefreshDashboardAsync();
    }

    private async Task RefreshDashboardAsync()
    {
        if (_isRefreshing)
        {
            return;
        }

        _isRefreshing = true;
        RefreshButton.IsEnabled = false;
        StatusText.Text = "";
        try
        {
            var available = await _dashboardApi.IsBridgeAvailableAsync();
            BridgeStatusText.Text = available ? "Local service online" : "Local service offline";
            if (!available)
            {
                StatusText.Text = "Start the Python bridge from the project root, then refresh.";
                ShowUnavailableRules("Dashboard data is unavailable while the local service is offline.");
                return;
            }

            var summary = await _dashboardApi.GetSummaryAsync();
            _currentSummary = summary;
            WebsiteRuleCountText.Text = summary.WebsiteRulesStatus == "synced"
                ? summary.ActiveWebsiteRuleCount.ToString()
                : "—";
            WebsiteRulesStatusText.Text = summary.WebsiteRulesStatus == "synced"
                ? $"{summary.ActiveWebsiteRuleCount} configured domain rule(s)"
                : "Waiting for the browser extension to sync rules";
            WebsiteRulesList.ItemsSource = summary.ActiveWebsiteRules;
            WebsiteRulesList.Visibility = summary.ActiveWebsiteRules.Count > 0
                ? Visibility.Visible
                : Visibility.Collapsed;
            EmptyRulesText.Visibility = summary.ActiveWebsiteRules.Count > 0
                ? Visibility.Collapsed
                : Visibility.Visible;
            EmptyRulesText.Text = summary.WebsiteRulesStatus == "synced"
                ? "No website block rules are configured."
                : "Open the Learning Focus extension to sync your configured website rules.";
            RuleChangesList.ItemsSource = summary.WebsiteRuleChangesByDay;
            CurrentStudySessionChanged(summary.CurrentStudySession);
            ApplicationRulesList.ItemsSource = summary.BlockedApplications;
            ApplicationActivityList.ItemsSource = summary.ApplicationActivity;
            BlockedAttemptsText.Text = summary.ApplicationActivity.Sum(activity => activity.BlockedAttempts).ToString();
            ApplicationActivityText.Text = summary.ApplicationMonitoringEnabled
                ? $"{summary.ApplicationActivity.Count} app(s) tracked"
                : "Monitoring off";
            _isUpdatingDashboard = true;
            ApplicationMonitoringCheckBox.IsChecked = summary.ApplicationMonitoringEnabled;
            _isUpdatingDashboard = false;
            StatusText.Text = "Activity stores foreground executable names only; page titles, descriptions, URL paths, and keystrokes are not collected.";
            if (summary.CurrentStudySession is { Status: "active" })
            {
                _applicationMonitorTimer.Start();
            }
            else
            {
                _applicationMonitorTimer.Stop();
                _lastForegroundExecutable = null;
                _lastForegroundSample = default;
            }
        }
        catch (FileNotFoundException)
        {
            BridgeStatusText.Text = "Local service online";
            ShowUnavailableRules("Bridge token file is missing. Start the bridge from the project root.");
        }
        catch (InvalidOperationException error)
        {
            ShowUnavailableRules(error.Message);
        }
        catch (HttpRequestException)
        {
            BridgeStatusText.Text = "Local service unavailable";
            ShowUnavailableRules("Could not retrieve dashboard data from the local service.");
        }
        catch (TaskCanceledException)
        {
            BridgeStatusText.Text = "Local service timed out";
            ShowUnavailableRules("The local service did not respond in time. Try again.");
        }
        catch (JsonException)
        {
            ShowUnavailableRules("The local service returned invalid dashboard data.");
        }
        finally
        {
            RefreshButton.IsEnabled = true;
            _isRefreshing = false;
        }
    }

    private void CurrentStudySessionChanged(StudySessionSummary? session)
    {
        if (session is null)
        {
            StudyTimeText.Text = "No active session";
            StudyPhaseText.Text = "Start a session to track study time";
            PauseSessionButton.IsEnabled = false;
            ResumeSessionButton.IsEnabled = false;
            StopSessionButton.IsEnabled = false;
            StartSessionButton.IsEnabled = true;
            return;
        }

        var studyTime = TimeSpan.FromSeconds(session.TotalStudySeconds);
        StudyTimeText.Text = $"{studyTime:hh\\:mm\\:ss}";
        StudyPhaseText.Text = $"{session.Phase} phase · {session.Status}";
        var isActive = session.Status == "active";
        PauseSessionButton.IsEnabled = isActive;
        ResumeSessionButton.IsEnabled = session.Status == "paused";
        StopSessionButton.IsEnabled = isActive || session.Status == "paused";
        StartSessionButton.IsEnabled = session.Status is "completed" or "stopped";
    }

    private async void StartSessionButton_Click(object sender, RoutedEventArgs e)
    {
        if (!int.TryParse(StudyMinutesInput.Text, out var studyMinutes)
            || !int.TryParse(BreakMinutesInput.Text, out var breakMinutes)
            || studyMinutes is < 1 or > 240
            || breakMinutes is < 0 or > 60)
        {
            StatusText.Text = "Study duration must be 1–240 minutes and break duration 0–60 minutes.";
            return;
        }

        await ChangeSessionAsync("start", studyMinutes, breakMinutes);
    }

    private async void PauseSessionButton_Click(object sender, RoutedEventArgs e)
    {
        await ChangeSessionAsync("pause");
    }

    private async void ResumeSessionButton_Click(object sender, RoutedEventArgs e)
    {
        await ChangeSessionAsync("resume");
    }

    private async void StopSessionButton_Click(object sender, RoutedEventArgs e)
    {
        await ChangeSessionAsync("stop");
    }

    private async Task ChangeSessionAsync(string action, int studyMinutes = 25, int breakMinutes = 5)
    {
        try
        {
            await _dashboardApi.TransitionStudySessionAsync(action, studyMinutes, breakMinutes);
            await RefreshDashboardAsync();
        }
        catch (Exception error) when (error is FileNotFoundException
            or HttpRequestException
            or InvalidOperationException
            or JsonException
            or TaskCanceledException)
        {
            StatusText.Text = error.Message;
        }
    }

    private async void ApplicationMonitoringCheckBox_Changed(object sender, RoutedEventArgs e)
    {
        if (_isUpdatingDashboard)
        {
            return;
        }

        try
        {
            var enabled = ApplicationMonitoringCheckBox.IsChecked == true;
            await _dashboardApi.SetApplicationMonitoringAsync(enabled);
            await RefreshDashboardAsync();
        }
        catch (Exception error) when (error is FileNotFoundException
            or HttpRequestException
            or InvalidOperationException
            or JsonException
            or TaskCanceledException)
        {
            StatusText.Text = error.Message;
            _isUpdatingDashboard = true;
            ApplicationMonitoringCheckBox.IsChecked = _currentSummary?.ApplicationMonitoringEnabled == true;
            _isUpdatingDashboard = false;
        }
    }

    private async void AddApplicationRuleButton_Click(object sender, RoutedEventArgs e)
    {
        var executable = ApplicationNameInput.Text.Trim();
        if (string.IsNullOrWhiteSpace(executable) || _currentSummary is null)
        {
            StatusText.Text = "Enter an executable name and make sure the dashboard is connected.";
            return;
        }

        var confirmation = MessageBox.Show(
            this,
            "During an active study phase, Learning Focus will request a graceful close when this app is in the foreground. The app may prompt you to save work; it will never be force-terminated. Add this rule?",
            "Confirm application block rule",
            MessageBoxButton.OKCancel,
            MessageBoxImage.Warning
        );
        if (confirmation != MessageBoxResult.OK)
        {
            return;
        }

        try
        {
            var rules = _currentSummary.BlockedApplications.Append(executable).ToArray();
            await _dashboardApi.SetBlockedApplicationsAsync(rules);
            ApplicationNameInput.Clear();
            await RefreshDashboardAsync();
        }
        catch (Exception error) when (error is FileNotFoundException
            or HttpRequestException
            or InvalidOperationException
            or JsonException
            or TaskCanceledException)
        {
            StatusText.Text = error.Message;
        }
    }

    private async void RemoveApplicationRuleButton_Click(object sender, RoutedEventArgs e)
    {
        if (_currentSummary is null || ApplicationRulesList.SelectedItem is not string selected)
        {
            StatusText.Text = "Select an application rule to remove.";
            return;
        }

        try
        {
            var rules = _currentSummary.BlockedApplications
                .Where(application => application != selected)
                .ToArray();
            await _dashboardApi.SetBlockedApplicationsAsync(rules);
            await RefreshDashboardAsync();
        }
        catch (Exception error) when (error is FileNotFoundException
            or HttpRequestException
            or InvalidOperationException
            or JsonException
            or TaskCanceledException)
        {
            StatusText.Text = error.Message;
        }
    }

    private async void ApplicationMonitorTimer_Tick(object? sender, EventArgs e)
    {
        if (_isMonitoring || _currentSummary is null)
        {
            return;
        }

        var session = _currentSummary.CurrentStudySession;
        if (session is not { Status: "active" })
        {
            return;
        }

        if (!_currentSummary.ApplicationMonitoringEnabled || session.Phase != "study")
        {
            await RefreshDashboardAsync();
            return;
        }

        _isMonitoring = true;
        try
        {
            var now = DateTimeOffset.UtcNow;
            var foreground = GetForegroundApplication();
            if (_lastForegroundExecutable is not null)
            {
                var elapsed = (int)Math.Clamp(
                    (now - _lastForegroundSample).TotalSeconds,
                    1,
                    SamplingInterval.TotalSeconds * 2
                );
                await _dashboardApi.RecordApplicationActivityAsync(
                    _lastForegroundExecutable,
                    elapsed,
                    _lastSampleWasBlocked
                );
            }

            if (foreground is not null)
            {
                var blocked = _currentSummary.BlockedApplications.Contains(
                    foreground.Value.Executable,
                    StringComparer.OrdinalIgnoreCase
                );
                var newBlockedAttempt = blocked
                    && foreground.Value.ProcessId != _lastCloseRequestProcessId;
                if (newBlockedAttempt)
                {
                    _lastCloseRequestProcessId = foreground.Value.ProcessId;
                    var closeAccepted = RequestGracefulClose(foreground.Value.ProcessId, out var error);
                    StatusText.Text = closeAccepted
                        ? $"Close requested for blocked app {foreground.Value.Executable}; save or cancel in that app if prompted."
                        : $"Could not request the blocked app to close: {error}";
                }
                else if (!blocked)
                {
                    _lastCloseRequestProcessId = 0;
                }

                _lastForegroundExecutable = foreground.Value.Executable;
                _lastForegroundSample = now;
                _lastSampleWasBlocked = newBlockedAttempt;
            }
            else
            {
                _lastForegroundExecutable = null;
                _lastForegroundSample = default;
                _lastSampleWasBlocked = false;
                _lastCloseRequestProcessId = 0;
            }

            await RefreshDashboardAsync();
        }
        catch (Exception error) when (error is FileNotFoundException
            or HttpRequestException
            or InvalidOperationException
            or JsonException
            or TaskCanceledException)
        {
            StatusText.Text = $"Application monitoring stopped for this sample: {error.Message}";
        }
        finally
        {
            _isMonitoring = false;
        }
    }

    private static (int ProcessId, string Executable)? GetForegroundApplication()
    {
        var window = GetForegroundWindow();
        if (window == 0 || GetWindowThreadProcessId(window, out var processId) == 0 || processId == 0)
        {
            return null;
        }

        try
        {
            using var process = Process.GetProcessById((int)processId);
            return (process.Id, process.ProcessName.ToLowerInvariant());
        }
        catch (Exception error) when (error is ArgumentException or InvalidOperationException or Win32Exception)
        {
            return null;
        }
    }

    private static bool RequestGracefulClose(int processId, out string? error)
    {
        try
        {
            using var process = Process.GetProcessById(processId);
            if (!process.CloseMainWindow())
            {
                error = "Windows did not accept the graceful close request.";
                return false;
            }

            error = null;
            return true;
        }
        catch (Exception exception) when (exception is ArgumentException or InvalidOperationException or Win32Exception)
        {
            error = exception.Message;
            return false;
        }
    }

    private void ShowUnavailableRules(string message)
    {
        WebsiteRuleCountText.Text = "—";
        WebsiteRulesStatusText.Text = "Data unavailable";
        WebsiteRulesList.ItemsSource = null;
        WebsiteRulesList.Visibility = Visibility.Collapsed;
        EmptyRulesText.Visibility = Visibility.Visible;
        EmptyRulesText.Text = message;
        RuleChangesList.ItemsSource = null;
        StatusText.Text = message;
    }

    private static string FindBridgeTokenPath()
    {
        for (var directory = new DirectoryInfo(AppContext.BaseDirectory);
             directory is not null;
             directory = directory.Parent)
        {
            var bridgeScript = Path.Combine(directory.FullName, "scripts", "local_bridge.py");
            if (File.Exists(bridgeScript))
            {
                return Path.Combine(directory.FullName, "data", "local", "bridge_token.txt");
            }
        }

        return Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "LearningFocus",
            "bridge_token.txt");
    }
}
