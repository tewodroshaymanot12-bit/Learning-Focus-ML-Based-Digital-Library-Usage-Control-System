using System.IO;
using System.Net;
using System.Net.Http;
using System.Text;
using System.Text.Json;
using LearningFocus.App.Models;

namespace LearningFocus.App.Services;

public sealed class DashboardApiClient : IDisposable
{
    private static readonly Uri BaseUri = new("http://127.0.0.1:8765/");
    private readonly HttpClient _httpClient = new(new HttpClientHandler { UseProxy = false })
    {
        BaseAddress = BaseUri,
        Timeout = TimeSpan.FromSeconds(5)
    };
    private readonly string _tokenPath;

    public DashboardApiClient(string tokenPath)
    {
        _tokenPath = tokenPath;
    }

    public async Task<bool> IsBridgeAvailableAsync(CancellationToken cancellationToken = default)
    {
        try
        {
            using var response = await _httpClient.GetAsync("v1/health", cancellationToken);
            return response.IsSuccessStatusCode;
        }
        catch (HttpRequestException)
        {
            return false;
        }
        catch (TaskCanceledException) when (!cancellationToken.IsCancellationRequested)
        {
            return false;
        }
    }

    public async Task<DashboardSummary> GetSummaryAsync(CancellationToken cancellationToken = default)
    {
        using var request = new HttpRequestMessage(HttpMethod.Get, "v1/dashboard/summary");
        request.Headers.TryAddWithoutValidation(
            "X-Learning-Focus-Token",
            await ReadBridgeTokenAsync(cancellationToken)
        );
        using var response = await _httpClient.SendAsync(request, cancellationToken);
        await EnsureSuccessAsync(response, cancellationToken);
        var summary = await JsonSerializer.DeserializeAsync<DashboardSummary>(
            await response.Content.ReadAsStreamAsync(cancellationToken),
            cancellationToken: cancellationToken
        );
        return summary ?? throw new JsonException("The bridge returned an empty dashboard summary.");
    }

    public async Task<StudySessionSummary?> TransitionStudySessionAsync(
        string action,
        int studyMinutes,
        int breakMinutes,
        CancellationToken cancellationToken = default
    )
    {
        var result = await PostJsonAsync<SessionResponse>(
            "v1/dashboard/session",
            new { action, study_minutes = studyMinutes, break_minutes = breakMinutes },
            cancellationToken
        );
        return result.CurrentStudySession;
    }

    public async Task<List<string>> SetBlockedApplicationsAsync(
        IReadOnlyCollection<string> applications,
        CancellationToken cancellationToken = default
    )
    {
        var result = await PostJsonAsync<ApplicationRulesResponse>(
            "v1/dashboard/application-rules",
            new { blocked_applications = applications },
            cancellationToken
        );
        return result.BlockedApplications;
    }

    public async Task<bool> SetApplicationMonitoringAsync(
        bool enabled,
        CancellationToken cancellationToken = default
    )
    {
        var result = await PostJsonAsync<ApplicationMonitoringResponse>(
            "v1/dashboard/application-monitoring",
            new { enabled },
            cancellationToken
        );
        return result.Enabled;
    }

    public async Task RecordApplicationActivityAsync(
        string executable,
        int foregroundSeconds,
        bool blockedAttempt,
        CancellationToken cancellationToken = default
    )
    {
        await PostJsonAsync<ActivityResponse>(
            "v1/dashboard/application-activity",
            new
            {
                executable,
                foreground_seconds = foregroundSeconds,
                blocked_attempt = blockedAttempt
            },
            cancellationToken
        );
    }

    private async Task<TResponse> PostJsonAsync<TResponse>(
        string path,
        object payload,
        CancellationToken cancellationToken
    )
    {
        using var request = new HttpRequestMessage(HttpMethod.Post, path);
        request.Headers.TryAddWithoutValidation(
            "X-Learning-Focus-Token",
            await ReadBridgeTokenAsync(cancellationToken)
        );
        request.Content = new StringContent(
            JsonSerializer.Serialize(payload),
            Encoding.UTF8,
            "application/json"
        );
        using var response = await _httpClient.SendAsync(request, cancellationToken);
        await EnsureSuccessAsync(response, cancellationToken);
        var result = await JsonSerializer.DeserializeAsync<TResponse>(
            await response.Content.ReadAsStreamAsync(cancellationToken),
            cancellationToken: cancellationToken
        );
        return result ?? throw new JsonException("The local service returned an empty response.");
    }

    private async Task<string> ReadBridgeTokenAsync(CancellationToken cancellationToken)
    {
        if (!File.Exists(_tokenPath))
        {
            throw new FileNotFoundException("The local bridge token file was not found.", _tokenPath);
        }

        var token = (await File.ReadAllTextAsync(_tokenPath, cancellationToken)).Trim();
        return token.Length >= 40
            ? token
            : throw new InvalidOperationException("The local bridge token is invalid.");
    }

    private static async Task EnsureSuccessAsync(
        HttpResponseMessage response,
        CancellationToken cancellationToken
    )
    {
        if (response.IsSuccessStatusCode)
        {
            return;
        }

        var body = await response.Content.ReadAsStringAsync(cancellationToken);
        if (response.StatusCode == HttpStatusCode.Unauthorized)
        {
            throw new InvalidOperationException(
                "The bridge rejected its local token. Restart the bridge to regenerate it."
            );
        }

        try
        {
            using var document = JsonDocument.Parse(body);
            if (document.RootElement.TryGetProperty("error", out var error)
                && error.ValueKind == JsonValueKind.String)
            {
                throw new InvalidOperationException(error.GetString());
            }
        }
        catch (JsonException)
        {
            throw new HttpRequestException(
                $"The local service returned HTTP {(int)response.StatusCode}."
            );
        }
        throw new HttpRequestException($"The local service returned HTTP {(int)response.StatusCode}.");
    }

    private sealed class SessionResponse
    {
        [System.Text.Json.Serialization.JsonPropertyName("current_study_session")]
        public StudySessionSummary? CurrentStudySession { get; init; }
    }

    private sealed class ApplicationRulesResponse
    {
        [System.Text.Json.Serialization.JsonPropertyName("blocked_applications")]
        public List<string> BlockedApplications { get; init; } = [];
    }

    private sealed class ApplicationMonitoringResponse
    {
        [System.Text.Json.Serialization.JsonPropertyName("application_monitoring_enabled")]
        public bool Enabled { get; init; }
    }

    private sealed class ActivityResponse
    {
        [System.Text.Json.Serialization.JsonPropertyName("recorded")]
        public bool Recorded { get; init; }
    }

    public void Dispose() => _httpClient.Dispose();
}
