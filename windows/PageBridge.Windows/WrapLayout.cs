namespace PageBridge.Windows;

internal enum WrapRowAlignment
{
    Left,
    Center,
    Right
}

internal readonly record struct WrapItemRect(double X, double Y, double Width, double Height);

internal readonly record struct WrapMeasureResult(double Width, double Height, IReadOnlyList<WrapItemRect> Rects);

/// <summary>Pure row-packing geometry shared between WinUI WrapPanel and GeometryChecks.</summary>
internal static class WrapLayout
{
    public static WrapMeasureResult Compute(
        IReadOnlyList<(double Width, double Height)> items,
        double maxWidth,
        double horizontalSpacing,
        double verticalSpacing,
        WrapRowAlignment alignment = WrapRowAlignment.Left)
    {
        if (items.Count == 0)
            return new WrapMeasureResult(0, 0, Array.Empty<WrapItemRect>());

        double hGap = Math.Max(0, horizontalSpacing);
        double vGap = Math.Max(0, verticalSpacing);
        bool unbounded = double.IsPositiveInfinity(maxWidth) || double.IsNaN(maxWidth);
        double limit = unbounded ? double.PositiveInfinity : Math.Max(0, maxWidth);

        var rects = new WrapItemRect[items.Count];
        var rowIndices = new List<int>(items.Count);
        double rowWidth = 0, rowHeight = 0, maxRowWidth = 0, y = 0;
        bool hasCompletedRow = false;

        void FlushRow()
        {
            if (rowIndices.Count == 0) return;
            if (hasCompletedRow) y += vGap;
            double rowStart = unbounded ? 0 : alignment switch
            {
                WrapRowAlignment.Right => Math.Max(0, limit - rowWidth),
                WrapRowAlignment.Center => Math.Max(0, (limit - rowWidth) / 2),
                _ => 0
            };
            double x = rowStart;
            for (int i = 0; i < rowIndices.Count; i++)
            {
                int idx = rowIndices[i];
                double rawW = Math.Max(0, items[idx].Width);
                double rawH = Math.Max(0, items[idx].Height);
                double w = unbounded ? rawW : Math.Min(rawW, limit);
                double offsetY = Math.Max(0, (rowHeight - rawH) / 2);
                rects[idx] = new WrapItemRect(x, y + offsetY, w, rawH);
                x += w + hGap;
            }
            maxRowWidth = Math.Max(maxRowWidth, rowWidth);
            y += rowHeight;
            hasCompletedRow = true;
            rowIndices.Clear();
            rowWidth = 0;
            rowHeight = 0;
        }

        for (int i = 0; i < items.Count; i++)
        {
            double rawW = Math.Max(0, items[i].Width);
            double rawH = Math.Max(0, items[i].Height);
            double w = unbounded ? rawW : Math.Min(rawW, limit);
            double gap = rowIndices.Count > 0 ? hGap : 0;
            if (rowIndices.Count > 0 && !unbounded && rowWidth + gap + w > limit + 0.01)
                FlushRow();
            rowWidth += (rowIndices.Count > 0 ? hGap : 0) + w;
            rowHeight = Math.Max(rowHeight, rawH);
            rowIndices.Add(i);
        }
        FlushRow();

        double measuredWidth = unbounded ? maxRowWidth : Math.Min(maxRowWidth, limit);
        return new WrapMeasureResult(measuredWidth, y, rects);
    }
}
