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

// Issue #43 Item 4 regression: WrapLayout must wrap 6 block action buttons into 2 rows
// inside 432 px (default FlyoutPresenter) or 540 px without clipping the rightmost button.
var sixButtons = new (double Width, double Height)[]
{
    (76, 30), (76, 30), (76, 30), (84, 30), (76, 30), (76, 30)
};
var wrapped432 = WrapLayout.Compute(sixButtons, maxWidth: 432, horizontalSpacing: 8, verticalSpacing: 8);
AssertTrue(wrapped432.Rects.Count == 6, "WrapLayout returns one rect per button");
AssertTrue(wrapped432.Width <= 432 + 0.01, "WrapLayout stays within 432 px width");
AssertTrue(wrapped432.Height > 60, "6 buttons totaling 504 px wrap onto 2 rows at 432 px");
foreach (var rect in wrapped432.Rects)
    AssertTrue(rect.X >= 0 && rect.X + rect.Width <= 432 + 0.01, "Every button stays inside 432 px bounds");
AssertTrue(wrapped432.Rects[5].Y > wrapped432.Rects[0].Y, "Rightmost retry button wraps onto second row");

var wrapped540 = WrapLayout.Compute(sixButtons, maxWidth: 540, horizontalSpacing: 8, verticalSpacing: 8);
Equal(wrapped540.Height, 30, "6 buttons fit on a single row when 540 px is available");
AssertTrue(wrapped540.Rects[5].X + wrapped540.Rects[5].Width <= 540 + 0.01, "All 6 buttons stay within 540 px");

var editorButtons = new (double Width, double Height)[] { (60, 30), (118, 30), (84, 30) };
var rightNarrow = WrapLayout.Compute(editorButtons, maxWidth: 220, horizontalSpacing: 8, verticalSpacing: 8, WrapRowAlignment.Right);
AssertTrue(rightNarrow.Height > 60, "Right-aligned editor buttons wrap on narrow width");
Equal(rightNarrow.Rects[1].X + rightNarrow.Rects[1].Width, 220, "First row aligns flush right");
Equal(rightNarrow.Rects[2].X + rightNarrow.Rects[2].Width, 220, "Wrapped second row aligns flush right");

var oversized = WrapLayout.Compute(new (double, double)[] { (300, 30), (80, 30) }, maxWidth: 200, horizontalSpacing: 8, verticalSpacing: 8);
Equal(oversized.Rects[0].Y, 0, "Oversized first item does not emit an empty leading row");
Equal(oversized.Rects[0].Width, 200, "Oversized item clamps arranged width to maxWidth");
AssertTrue(oversized.Rects[1].Y > 0, "Following item wraps below oversized item");

var emptyWrap = WrapLayout.Compute(Array.Empty<(double, double)>(), maxWidth: 540, horizontalSpacing: 8, verticalSpacing: 8);
Equal(emptyWrap.Width, 0, "Empty WrapLayout width is 0");
Equal(emptyWrap.Height, 0, "Empty WrapLayout height is 0");

var unboundedWrap = WrapLayout.Compute(sixButtons, maxWidth: double.PositiveInfinity, horizontalSpacing: 8, verticalSpacing: 8);
Equal(unboundedWrap.Height, 30, "Infinite width places all items on one row");
Equal(unboundedWrap.Width, sixButtons.Sum(b => b.Width) + 5 * 8, "Infinite width reports exact single-row natural width");

Console.WriteLine("PASS: WrapLayout checks.");
