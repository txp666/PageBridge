using System.Text.Json.Nodes;
using Microsoft.UI.Xaml.Media;

namespace PageBridge.Windows;

internal sealed partial class ContinuousPdfPane
{
    private readonly Dictionary<int, List<PdfRect>> searchRectsByPage = [];
    private readonly HashSet<int> renderedSearchPages = [];
    private static readonly SolidColorBrush SearchHighlightBrush = new(global::Windows.UI.Color.FromArgb(105, 255, 194, 0));

    internal void ClearSearchHits()
    {
        searchRectsByPage.Clear();
        foreach (int index in renderedSearchPages)
            if (index >= 0 && index < views.Count) views[index].SearchLayer.Children.Clear();
        renderedSearchPages.Clear();
    }

    internal void SetSearchHits(JsonArray hits)
    {
        ClearSearchHits();
        AppendSearchHits(hits);
    }

    internal void AppendSearchHits(JsonArray hits)
    {
        if (hits.Count == 0) return;
        var touched = new HashSet<int>();
        foreach (var hit in hits)
        {
            if (hit?["page"] is not JsonValue pageVal || !pageVal.TryGetValue<int>(out int pageIndex)) continue;
            if (!searchRectsByPage.TryGetValue(pageIndex, out var list))
            {
                list = [];
                searchRectsByPage[pageIndex] = list;
            }
            foreach (var rect in hit?["rects"]?.AsArray() ?? [])
                list.Add(PdfRect.Read(rect));
            touched.Add(pageIndex);
        }
        var range = VisibleRange();
        foreach (int index in touched)
            if (index >= range.First && index <= range.Last && index < views.Count) DrawSearch(index);
    }

    private void DrawSearch(int index)
    {
        if (index < 0 || index >= views.Count) return;
        var layer = views[index].SearchLayer;
        layer.Children.Clear();
        if (!searchRectsByPage.TryGetValue(index, out var rects) || rects.Count == 0)
        {
            renderedSearchPages.Remove(index);
            return;
        }
        foreach (var rect in rects)
            AddRect(layer, rect, index, SearchHighlightBrush, false);
        renderedSearchPages.Add(index);
    }

    internal void RevealSearchHit(JsonNode hit)
    {
        int page = hit["page"]?.GetValue<int>() ?? 0;
        if (page < 0 || page >= sizes.Count) return;
        var rect = PdfRect.Read(hit["rects"]?.AsArray().FirstOrDefault());
        MoveTo(new Anchor(page, Math.Max(0, rect.Y / sizes[page].Height - .12)));
    }
}
