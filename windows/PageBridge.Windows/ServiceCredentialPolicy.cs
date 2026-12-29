using System.Text.Json.Nodes;

namespace PageBridge.Windows;

/// <summary>Stateless credential-reuse and request rules immune to async XAML TextChanged races.</summary>
internal static class ServiceCredentialPolicy
{
    public static string NormalizeBaseUrl(string? url) =>
        string.IsNullOrWhiteSpace(url) ? "" : url.Trim().TrimEnd('/');

    public static bool HasSameCredentialDestination(JsonObject? current, JsonObject? baseline)
    {
        if (current is null || baseline is null) return false;
        return Text(current, "provider") == Text(baseline, "provider")
            && Text(current, "kind") == Text(baseline, "kind")
            && string.Equals(
                NormalizeBaseUrl(Text(current, "baseURL")),
                NormalizeBaseUrl(Text(baseline, "baseURL")),
                StringComparison.Ordinal);
    }

    public static bool CanReuseSavedKey(JsonObject? current, JsonObject? baseline, bool isNew, bool baselineHasSavedKey)
    {
        if (isNew || !baselineHasSavedKey || current is null || baseline is null) return false;
        if (Text(current, "kind") == "ollama") return false;
        return HasSameCredentialDestination(current, baseline);
    }

    public static JsonObject BuildRequest(JsonObject captured, JsonObject? baseline, bool isNew, bool baselineHasSavedKey, string? rawPassword)
    {
        bool isLocal = Text(captured, "kind") == "ollama";
        string enteredKey = (rawPassword ?? "").Trim();
        bool reuseSaved = CanReuseSavedKey(captured, baseline, isNew, baselineHasSavedKey);
        if (!isLocal && enteredKey.Length == 0 && !reuseSaved)
            throw new InvalidOperationException("请填写对应厂商的 API Key。");

        var request = new JsonObject { ["profile"] = captured.DeepClone() };
        if (isLocal) request["apiKey"] = "";
        else if (enteredKey.Length > 0) request["apiKey"] = enteredKey;
        else if (!reuseSaved) request["apiKey"] = "";
        return request;
    }

    private static string Text(JsonNode? node, string key) => node?[key]?.GetValue<string>() ?? "";
}
