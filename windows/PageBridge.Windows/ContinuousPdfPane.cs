using System.Text.Json.Nodes;
using Microsoft.UI;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Input;
using Microsoft.UI.Xaml.Media.Imaging;

namespace PageBridge.Windows;

/// <summary>Continuous PDF pages with lightweight geometry and a bounded visible-page image set.</summary>
internal sealed partial class ContinuousPdfPane
{
    internal readonly record struct Anchor(int Page, double Fraction);
    private sealed record PageSize(double Width, double Height, int Rotation);
    private sealed class PageView
    {
        internal required Grid Paper;
        internal required Image Image;
        internal required TextBlock Placeholder;
        internal readonly Viewbox Overlay = new() { Stretch = Stretch.Uniform };
        internal readonly Canvas Markup = new();
        internal readonly Canvas SelectionLayer = new() { IsHitTestVisible = false };
        internal readonly Canvas SearchLayer = new() { IsHitTestVisible = false };
        internal JsonArray Links = [];
        internal List<TextToken>? Tokens;
        internal Task? TextLoad;
        internal string SourceHash = "";
        internal int RenderWidth;
    }
    private readonly BackendClient backend;
    private readonly bool allowSelection;
    private readonly StackPanel stack = new() { Spacing = 16, HorizontalAlignment = HorizontalAlignment.Center };
    private readonly Grid contentHost;
    private readonly List<PageSize> sizes = [];
    private readonly List<PageView> views = [];
    private readonly Dictionary<(int Page, int Width), string> cache = [];
    private readonly HashSet<(int Page, int Width)> failed = [];
    private double[] offsets = [], pageHeights = [];
    private string documentId = "", identity = "";
    private int generation, zoomDebounceGeneration;
    private bool pumping, arranging, active = true;
    private double zoom = 1, paperWidth = 500;
    private Anchor? pending;
    internal ScrollViewer Scroll { get; }
    internal int CurrentPage => views.Count > 0 && Scroll.ScrollableHeight > 0 && Scroll.VerticalOffset >= Scroll.ScrollableHeight - 1 ? views.Count : Position.Page + 1;
    internal event Action<ContinuousPdfPane>? PositionChanged;
    internal event Action<ContinuousPdfPane>? Activated;
    internal event Action<string>? PreviewError;
    internal event Action<int>? ZoomWheelRequested;
    internal Func<int, double, double, ImageSource, Task<UIElement?>>? PageOverlayRequested;
    internal Anchor Position
    {
        get
        {
            double pixel = 1 / (Scroll.XamlRoot?.RasterizationScale ?? 1);
            var position = PageScrollGeometry.Locate(Scroll.VerticalOffset, offsets, pageHeights, pixel);
            return new Anchor(position.Page, position.Fraction);
        }
    }

    internal ContinuousPdfPane(BackendClient backend, bool allowSelection = true)
    {
        this.backend = backend;
        this.allowSelection = allowSelection;
        contentHost = new Grid { Background = new SolidColorBrush(Colors.Transparent), HorizontalAlignment = HorizontalAlignment.Stretch };
        contentHost.Children.Add(stack);
        contentHost.PointerWheelChanged += OnContentPointerWheelChanged;
        Scroll = new ScrollViewer { Content = contentHost, Padding = new Thickness(16), HorizontalScrollBarVisibility = ScrollBarVisibility.Auto, VerticalScrollBarVisibility = ScrollBarVisibility.Auto, HorizontalScrollMode = ScrollMode.Enabled, VerticalScrollMode = ScrollMode.Enabled, HorizontalContentAlignment = HorizontalAlignment.Stretch, ZoomMode = ZoomMode.Disabled };
        Scroll.SizeChanged += (_, _) => ArrangePages();
        Scroll.ViewChanged += (_, _) => { if (!arranging) { PositionChanged?.Invoke(this); RefreshVisible(); } };
        Scroll.AddHandler(UIElement.PointerWheelChangedEvent, new PointerEventHandler((_, _) => Activated?.Invoke(this)), true);
        Scroll.AddHandler(UIElement.PointerPressedEvent, new PointerEventHandler((_, _) => Activated?.Invoke(this)), true);
        Scroll.GotFocus += (_, _) => Activated?.Invoke(this);
        Scroll.Loaded += (_, _) => { ArrangePages(); RefreshVisible(); };
        Scroll.IsTabStop = true;
        if (allowSelection) AttachSelectionKeyboard();
    }

    private void OnContentPointerWheelChanged(object sender, PointerRoutedEventArgs e)
    {
        if ((e.KeyModifiers & global::Windows.System.VirtualKeyModifiers.Control) == 0) return;
        var props = e.GetCurrentPoint(Scroll).Properties;
        if (props.IsHorizontalMouseWheel || props.MouseWheelDelta == 0) return;
        e.Handled = true;
        Activated?.Invoke(this);
        ZoomWheelRequested?.Invoke(props.MouseWheelDelta);
    }

    internal async Task BindAsync(string id, string key, int page)
    {
        if (identity == key && sizes.Count > 0) { Jump(page); return; }
        Clear(); identity = key; documentId = id; pending = new Anchor(Math.Max(0, page - 1), 0);
        int current = generation;
        var data = await backend.CallAsync("page_info", new JsonObject { ["document_id"] = id });
        if (current != generation) return;
        foreach (var entry in data?["pages"]?.AsArray() ?? [])
        {
            double width = entry?["width"]?.GetValue<double>() ?? 0, height = entry?["height"]?.GetValue<double>() ?? 0;
            if (width <= 0 || height <= 0) throw new InvalidOperationException("PDF 页面的尺寸无效。");
            sizes.Add(new PageSize(width, height, entry?["rotation"]?.GetValue<int>() ?? 0));
            var image = new Image { Stretch = Stretch.Uniform, HorizontalAlignment = HorizontalAlignment.Stretch, VerticalAlignment = VerticalAlignment.Stretch };
            var placeholder = new TextBlock { Text = $"第 {sizes.Count} 页", Foreground = new SolidColorBrush(Colors.Gray), FontSize = 12, HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center };
            var paper = new Grid { Background = new SolidColorBrush(Colors.White), Width = paperWidth, Height = paperWidth * height / width };
            paper.Children.Add(placeholder); paper.Children.Add(image);
            var view = new PageView { Paper = paper, Image = image, Placeholder = placeholder };
            paper.Children.Add(view.Overlay);
            paper.Children.Add(view.SearchLayer); paper.Children.Add(view.Markup); paper.Children.Add(view.SelectionLayer);
            views.Add(view); if (allowSelection) AttachSelection(view, views.Count - 1); stack.Children.Add(paper);
        }
        ArrangePages();
    }

    internal void Clear()
    {
        generation++; identity = documentId = ""; pending = null;
        ClearSelection(); annotationItems = []; searchRectsByPage.Clear(); renderedSearchPages.Clear(); selectingPage = -1;
        foreach (var view in views) { view.Image.Source = null; view.Overlay.Child = null; }
        sizes.Clear(); views.Clear(); stack.Children.Clear(); offsets = []; pageHeights = []; cache.Clear(); failed.Clear();
    }
    internal bool HasPages => views.Count > 0;
    internal void InvalidateOverlays()
    {
        failed.Clear();
        foreach (var view in views) view.RenderWidth = 0;
        RefreshVisible();
    }
    internal void SetActive(bool value) { active = value; if (active) { failed.Clear(); ArrangePages(); RefreshVisible(); } }
    internal void SetZoom(double value)
    {
        if (Math.Abs(zoom - value) < .001) return;
        zoom = value;
        ArrangePages(deferRasterRefresh: true);
        int token = ++zoomDebounceGeneration;
        int current = generation;
        _ = Task.Delay(110).ContinueWith(_ =>
        {
            Scroll.DispatcherQueue?.TryEnqueue(() =>
            {
                if (token == zoomDebounceGeneration && current == generation) RefreshVisible();
            });
        }, TaskScheduler.Default);
    }
    internal void Jump(int page) { failed.Clear(); MoveTo(new Anchor(Math.Max(0, page - 1), 0)); }
    internal void MoveTo(Anchor anchor)
    {
        if (views.Count == 0 || offsets.Length != views.Count || Scroll.ActualWidth <= 40) { pending = anchor; return; }
        double target = PageScrollGeometry.Offset(anchor.Page, anchor.Fraction, offsets, pageHeights);
        if (Math.Abs(Scroll.VerticalOffset - target) > 1) Scroll.ChangeView(null, target, null, true);
        RefreshVisible();
    }
    private void ArrangePages(bool deferRasterRefresh = false)
    {
        if (arranging || views.Count == 0 || Scroll.ActualWidth <= 40) return;
        var anchor = pending ?? Position;
        arranging = true;
        try
        {
            paperWidth = Math.Max(120, Scroll.ActualWidth - 36) * zoom;
            double scale = Scroll.XamlRoot?.RasterizationScale ?? 1;
            for (int i = 0; i < views.Count; i++)
            {
                views[i].Paper.Width = paperWidth;
                // Give WinUI and our page anchors the same device-pixel height,
                // without querying an in-progress layout from SizeChanged.
                views[i].Paper.Height = PageScrollGeometry.PixelAlignedHeight(paperWidth * sizes[i].Height / sizes[i].Width, scale);
                DrawSearch(i); DrawMarkup(i); DrawSelection(i);
            }
            pageHeights = views.Select(view => view.Paper.Height).ToArray();
            offsets = PageScrollGeometry.Offsets(pageHeights, stack.Spacing, Scroll.Padding.Top);
            double target = PageScrollGeometry.Offset(anchor.Page, anchor.Fraction, offsets, pageHeights);
            pending = null;
            Scroll.ChangeView(null, target, null, true);
            if (target > Scroll.ScrollableHeight + 1)
            {
                int current = generation;
                Scroll.DispatcherQueue?.TryEnqueue(() =>
                {
                    if (current == generation && views.Count > 0 && pending is null)
                        Scroll.ChangeView(null, target, null, true);
                });
            }
        }
        finally { arranging = false; }
        if (!deferRasterRefresh) RefreshVisible();
    }
    private (int First, int Last) VisibleRange()
    {
        if (views.Count == 0 || offsets.Length == 0) return (0, -1);
        int first = Position.Page;
        double bottom = Scroll.VerticalOffset + Math.Max(100, Scroll.ViewportHeight);
        int last = first; while (last + 1 < views.Count && offsets[last + 1] < bottom) last++;
        return (Math.Max(0, first - 1), Math.Min(views.Count - 1, last + 1));
    }
    private int RenderWidth => Math.Clamp((int)Math.Ceiling(paperWidth * (Scroll.XamlRoot?.RasterizationScale ?? 1)), 140, 2800);
    private void RefreshVisible()
    {
        var range = VisibleRange();
        for (int i = 0; i < views.Count; i++) if ((i < range.First || i > range.Last) && (views[i].Image.Source is not null || views[i].RenderWidth != 0))
        {
            views[i].Image.Source = null; views[i].Overlay.Child = null; views[i].RenderWidth = 0; views[i].Placeholder.Visibility = Visibility.Visible;
        }
        if (searchRectsByPage.Count > 0 && range.Last >= range.First)
        {
            for (int i = range.First; i <= range.Last; i++)
                if (searchRectsByPage.ContainsKey(i) && !renderedSearchPages.Contains(i)) DrawSearch(i);
        }
        if (active && !pumping && range.Last >= range.First && Scroll.Visibility == Visibility.Visible) _ = PumpAsync();
    }
    private async Task PumpAsync()
    {
        pumping = true;
        try
        {
            while (active && views.Count > 0 && Scroll.ActualWidth > 40)
            {
                var range = VisibleRange(); int width = RenderWidth;
                var candidates = Enumerable.Range(range.First, Math.Max(0, range.Last - range.First + 1)).OrderBy(i => Math.Abs(i - Position.Page));
                int index = candidates.FirstOrDefault(i => views[i].RenderWidth != width && !failed.Contains((i, width)), -1);
                if (index < 0) return;
                int current = generation; var view = views[index]; var key = (index, width);
                try
                {
                    if (!cache.TryGetValue(key, out string? path) || !File.Exists(path))
                    {
                        var reply = await backend.CallAsync("render", new JsonObject { ["document_id"] = documentId, ["page"] = index, ["width"] = width });
                        if (current != generation) continue;
                        path = reply?["path"]?.GetValue<string>() ?? throw new InvalidOperationException("预览路径无效。"); cache[key] = path;
                    }
                    if (current != generation) continue;
                    range = VisibleRange();
                    if (index < range.First || index > range.Last) continue;
                    if (!active || width != RenderWidth) continue;
                    var bitmap = new BitmapImage();
                    try
                    {
                        var file = await global::Windows.Storage.StorageFile.GetFileFromPathAsync(path);
                        using var stream = await file.OpenReadAsync();
                        await bitmap.SetSourceAsync(stream);
                        if (bitmap.PixelWidth <= 0 || bitmap.PixelHeight <= 0)
                            throw new InvalidOperationException("预览图片为空。");
                    }
                    catch
                    {
                        if (current != generation) continue;
                        cache.Remove(key); failed.Add(key); view.RenderWidth = 0; view.Image.Source = null;
                        view.Placeholder.Text = $"第 {index + 1} 页 · 请重新定位此页以重试"; view.Placeholder.Visibility = Visibility.Visible;
                        continue;
                    }
                    if (current != generation) continue;
                    range = VisibleRange();
                    if (index < range.First || index > range.Last) continue;
                    if (!active || width != RenderWidth) continue;
                    view.Image.Source = bitmap; view.RenderWidth = width;
                    view.Placeholder.Visibility = Visibility.Collapsed;
                    if (PageOverlayRequested is not null)
                    {
                        var overlay = await PageOverlayRequested(index, sizes[index].Width, sizes[index].Height, bitmap);
                        if (current != generation) continue;
                        range = VisibleRange();
                        if (index >= range.First && index <= range.Last && width == RenderWidth) view.Overlay.Child = overlay;
                    }
                    if (allowSelection) _ = LoadTextAsync(index, view, current);
                }
                catch (Exception error)
                {
                    if (current != generation) continue;
                    view.RenderWidth = 0; view.Overlay.Child = null;
                    failed.Add(key); view.Placeholder.Text = $"第 {index + 1} 页 · 预览暂不可用";
                    PreviewError?.Invoke(error.Message);
                }
            }
        }
        finally { pumping = false; }
    }
}
