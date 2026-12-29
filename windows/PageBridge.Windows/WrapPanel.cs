using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using global::Windows.Foundation;

namespace PageBridge.Windows;

/// <summary>Lightweight zero-dependency horizontal flow panel for WinUI 3 action rows.</summary>
internal sealed class WrapPanel : Panel
{
    private double horizontalSpacing = 8;
    private double verticalSpacing = 8;
    private HorizontalAlignment rowAlignment = HorizontalAlignment.Left;

    public double HorizontalSpacing
    {
        get => horizontalSpacing;
        set { if (horizontalSpacing != value) { horizontalSpacing = value; InvalidateMeasure(); } }
    }

    public double VerticalSpacing
    {
        get => verticalSpacing;
        set { if (verticalSpacing != value) { verticalSpacing = value; InvalidateMeasure(); } }
    }

    public HorizontalAlignment RowAlignment
    {
        get => rowAlignment;
        set { if (rowAlignment != value) { rowAlignment = value; InvalidateArrange(); } }
    }

    private WrapRowAlignment MappedAlignment => rowAlignment switch
    {
        HorizontalAlignment.Right => WrapRowAlignment.Right,
        HorizontalAlignment.Center => WrapRowAlignment.Center,
        _ => WrapRowAlignment.Left
    };

    protected override Size MeasureOverride(Size availableSize)
    {
        double maxWidth = double.IsPositiveInfinity(availableSize.Width)
            ? double.PositiveInfinity
            : Math.Max(0, availableSize.Width);
        var childLimit = new Size(maxWidth, double.PositiveInfinity);
        var visibleSizes = new List<(double Width, double Height)>(Children.Count);
        foreach (UIElement child in Children)
        {
            child.Measure(childLimit);
            if (child.Visibility == Visibility.Collapsed) continue;
            visibleSizes.Add((child.DesiredSize.Width, child.DesiredSize.Height));
        }
        var result = WrapLayout.Compute(visibleSizes, maxWidth, horizontalSpacing, verticalSpacing, MappedAlignment);
        return new Size(result.Width, result.Height);
    }

    protected override Size ArrangeOverride(Size finalSize)
    {
        var visibleChildren = new List<UIElement>(Children.Count);
        var visibleSizes = new List<(double Width, double Height)>(Children.Count);
        foreach (UIElement child in Children)
        {
            if (child.Visibility == Visibility.Collapsed) continue;
            visibleChildren.Add(child);
            visibleSizes.Add((child.DesiredSize.Width, child.DesiredSize.Height));
        }
        var result = WrapLayout.Compute(visibleSizes, Math.Max(0, finalSize.Width), horizontalSpacing, verticalSpacing, MappedAlignment);
        for (int i = 0; i < visibleChildren.Count; i++)
        {
            WrapItemRect r = result.Rects[i];
            visibleChildren[i].Arrange(new Rect(r.X, r.Y, r.Width, r.Height));
        }
        return new Size(finalSize.Width, Math.Max(finalSize.Height, result.Height));
    }
}
