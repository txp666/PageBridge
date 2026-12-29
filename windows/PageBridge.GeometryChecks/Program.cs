using System.Text.Json.Nodes;
using PageBridge.Windows;

// Regression: in a 150-page document, page 113 fell back to page 112 after a
// detail flyout closed, because fractional page heights accumulated layout
// rounding. Paper heights are quantized to device pixels before both WinUI
// layout and anchor sums, and page tops tolerate one device pixel.
static void Equal(double actual, double expected, string detail)
{
    if (Math.Abs(actual - expected) > 1e-9) throw new Exception($"{detail}: expected {expected}, got {actual}");
}

int checks = 0;
foreach (double scale in new[] { 1d, 1.25, 1.5, 2 })
{
    var requested = Enumerable.Repeat(569d * 792 / 612, 150).ToArray();
    var arranged = requested.Select(height => PageScrollGeometry.PixelAlignedHeight(height, scale)).ToArray();
    foreach (double height in arranged)
        Equal(height * scale, Math.Round(height * scale), "paper height is an exact device-pixel count");
    var measured = PageScrollGeometry.Offsets(arranged, 16, 16);
    var theoretical = PageScrollGeometry.Offsets(requested, 16, 16);
    if (Math.Abs(theoretical[112] - measured[112]) < 1)
        throw new Exception("Fixture must exercise accumulated layout rounding at page 113.");
    double pixel = 1 / scale;
    foreach (int page in new[] { 1, 112, 149 })
    foreach (double rounding in new[] { -1d, -.5, 0, .5 })
    {
        double actual = measured[page] + rounding * pixel;
        var anchor = PageScrollGeometry.Locate(actual, measured, arranged, pixel);
        Equal(anchor.Page, page, "pixel-rounded page top retains requested page");
        Equal(anchor.Fraction, Math.Max(0, rounding * pixel) / arranged[page], "page-top fraction clamps rounding before paper");
        double restored = PageScrollGeometry.Offset(anchor.Page, anchor.Fraction, measured, arranged);
        var returned = PageScrollGeometry.Locate(restored, measured, arranged, pixel);
        Equal(returned.Page, page, "page-top sync does not fall back through preceding gap");
        Equal(returned.Fraction, anchor.Fraction, "reverse page-top sync anchor is stable");
        checks++;
    }
    var otherHeights = Enumerable.Repeat(PageScrollGeometry.PixelAlignedHeight(650d * 792 / 612, scale), 150).ToArray();
    var otherOffsets = PageScrollGeometry.Offsets(otherHeights, 16, 16);
    foreach (int page in new[] { 1, 112, 149 })
    {
        double synced = measured[page] - pixel;
        for (int repeat = 0; repeat < 20; repeat++)
        {
            var left = PageScrollGeometry.Locate(synced, measured, arranged, pixel);
            double rightOffset = PageScrollGeometry.Offset(left.Page, left.Fraction, otherOffsets, otherHeights);
            var right = PageScrollGeometry.Locate(Math.Round(rightOffset * scale) / scale, otherOffsets, otherHeights, pixel);
            synced = PageScrollGeometry.Offset(right.Page, right.Fraction, measured, arranged);
            Equal(right.Page, page, "unequal-width repeated sync retains page after pixel rounding");
            Equal(synced, measured[page], "repeated sync does not accumulate page-gap drift");
            checks++;
        }
        Equal(PageScrollGeometry.Locate(measured[page] - 2 * pixel, measured, arranged, pixel).Page, page - 1,
            "gap outside one device pixel stays with preceding page");
        var end = PageScrollGeometry.Locate(measured[page - 1] + arranged[page - 1], measured, arranged, pixel);
        Equal(end.Page, page - 1, "previous page bottom is not promoted across gap");
        Equal(end.Fraction, 1, "previous page bottom retains end anchor");
        checks++;
    }
}
Console.WriteLine($"PASS: {checks} pixel-rounded page-anchor cases.");

// Issue #41 regression: stateless credential reuse must keep saved API keys when renaming
// or editing non-destination fields, even if WinUI delivers delayed TextChanged events.
static void AssertTrue(bool condition, string detail)
{
    if (!condition) throw new Exception($"FAIL: {detail}");
}
static void AssertThrows(Action action, string detail)
{
    try { action(); } catch (InvalidOperationException) { return; }
    throw new Exception($"FAIL: expected InvalidOperationException ({detail})");
}

var baselineProfile = new JsonObject
{
    ["id"] = "11111111-1111-1111-1111-111111111111",
    ["name"] = "Hy-MT3-Pro",
    ["provider"] = "custom",
    ["kind"] = "openai",
    ["baseURL"] = "https://tokenhub.tencentmaas.com/v1",
    ["model"] = "hy-mt2-pro"
};
var renamedProfile = baselineProfile.DeepClone().AsObject();
renamedProfile["name"] = "Hy-MT3-Pro-Renamed";
renamedProfile["model"] = "hy-mt3-pro";
renamedProfile["baseURL"] = " https://tokenhub.tencentmaas.com/v1/ ";

AssertTrue(ServiceCredentialPolicy.CanReuseSavedKey(renamedProfile, baselineProfile, isNew: false, baselineHasSavedKey: true),
    "renaming/model edit with equivalent baseURL must reuse saved key");
var renameReq = ServiceCredentialPolicy.BuildRequest(renamedProfile, baselineProfile, isNew: false, baselineHasSavedKey: true, rawPassword: "");
AssertTrue(!renameReq.ContainsKey("apiKey"), "reusing saved key must omit apiKey so backend preserves vault secret");

var replacedKeyReq = ServiceCredentialPolicy.BuildRequest(renamedProfile, baselineProfile, isNew: false, baselineHasSavedKey: true, rawPassword: "  sk-new-key  ");
AssertTrue(replacedKeyReq["apiKey"]?.GetValue<string>() == "sk-new-key", "entering new key must send trimmed replacement apiKey");

var changedUrlProfile = baselineProfile.DeepClone().AsObject();
changedUrlProfile["baseURL"] = "https://other.example.com/v1";
AssertTrue(!ServiceCredentialPolicy.CanReuseSavedKey(changedUrlProfile, baselineProfile, isNew: false, baselineHasSavedKey: true),
    "changing baseURL must require a fresh API key");
AssertThrows(() => ServiceCredentialPolicy.BuildRequest(changedUrlProfile, baselineProfile, isNew: false, baselineHasSavedKey: true, rawPassword: ""),
    "changing baseURL with blank password must fail");

var changedProviderProfile = baselineProfile.DeepClone().AsObject();
changedProviderProfile["provider"] = "openAI";
AssertThrows(() => ServiceCredentialPolicy.BuildRequest(changedProviderProfile, baselineProfile, isNew: false, baselineHasSavedKey: true, rawPassword: ""),
    "changing provider with blank password must fail");

AssertThrows(() => ServiceCredentialPolicy.BuildRequest(baselineProfile, baselineProfile, isNew: true, baselineHasSavedKey: true, rawPassword: ""),
    "new profile with blank password must fail");
AssertThrows(() => ServiceCredentialPolicy.BuildRequest(baselineProfile, baselineProfile, isNew: false, baselineHasSavedKey: false, rawPassword: ""),
    "saved profile missing stored vault key must require API key");

var ollamaProfile = new JsonObject
{
    ["id"] = "22222222-2222-2222-2222-222222222222",
    ["name"] = "Ollama",
    ["provider"] = "ollama",
    ["kind"] = "ollama",
    ["baseURL"] = "http://127.0.0.1:11434",
    ["model"] = "qwen3.5"
};
var ollamaReq = ServiceCredentialPolicy.BuildRequest(ollamaProfile, ollamaProfile, isNew: true, baselineHasSavedKey: false, rawPassword: "");
AssertTrue(ollamaReq["apiKey"]?.GetValue<string>() == "", "local Ollama profile sends empty apiKey without failing");

Console.WriteLine("PASS: ServiceCredentialPolicy checks.");
