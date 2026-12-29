using System.Text.Json.Nodes;
using Microsoft.UI;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;
using global::Windows.Foundation;

namespace PageBridge.Windows;

/// <summary>Original PDF page with translations confined to the parser's source rectangles.</summary>
internal sealed partial class StructuredReadingPane
{
    private readonly BackendClient backend;
    private readonly ContinuousPdfPane pages;
    private readonly Dictionary<int, JsonNode> metadata = [];
    private readonly Dictionary<int, int> pageOverflowCounts = [];
    private string identity = "", documentId = "";
    private int generation;
    internal Grid View { get; } = new();
    internal ContinuousPdfPane.Anchor Position => pages.Position;
    internal int CurrentPage => pages.CurrentPage;
    internal IReadOnlyList<string> RetryableBlockIds { get; private set; } = [];
    internal IReadOnlyList<int> RetryablePages { get; private set; } = [];
    internal event Action? PositionChanged;
    internal event Action? PageMetadataChanged;
    internal event Action? Activated;
    internal event Action<string>? PreviewError;
    internal event Action<int>? ZoomWheelRequested;
    internal event Action<int, JsonArray?>? LocateRequested;
    internal event Func<string, Task>? RetryRequested;
    internal event Func<int, Task>? RetryPageRequested;
    internal event Func<string, string, Task>? EditBlockRequested;
    /// Asks to add a term from this paragraph (source text and current translated text).
    internal event Action<string, string>? AddTermRequested;
    /// Asks the document assistant about this paragraph (0-based page, excerpt).
    internal event Action<int, string>? AskAssistantRequested;

    internal StructuredReadingPane(BackendClient backend)
    {
        this.backend = backend;
        pages = new ContinuousPdfPane(backend, allowSelection: false);
        // Use exactly the same viewport and padding as the original pane.
        // Normal reading has no translation-only toolbar above the page.
        View.Children.Add(pages.Scroll);
        AutomationProperties.SetName(pages.Scroll, "保持原页版式的译文");
        AutomationProperties.SetAutomationId(pages.Scroll, "StructuredReading");
        pages.PageOverlayRequested = BuildOverlayAsync;
        pages.PositionChanged += _ => PositionChanged?.Invoke();
        pages.Activated += _ => Activated?.Invoke();
        pages.PreviewError += message => PreviewError?.Invoke(message);
        pages.ZoomWheelRequested += delta => ZoomWheelRequested?.Invoke(delta);
    }

    internal void Clear()
    {
        generation++; identity = documentId = ""; RetryableBlockIds = []; RetryablePages = []; metadata.Clear(); pageOverflowCounts.Clear(); pages.Clear();
        PageMetadataChanged?.Invoke();
    }
    internal void SetZoom(double value) => pages.SetZoom(value);
    internal void SetActive(bool value) => pages.SetActive(value);
    internal void MoveTo(ContinuousPdfPane.Anchor anchor) => pages.MoveTo(anchor);
    internal void Jump(int page) => pages.Jump(page);
    internal void ClearSearchHits() => pages.ClearSearchHits();
    internal void AppendSearchHits(JsonArray hits) => pages.AppendSearchHits(hits);
    internal void RevealSearchHit(JsonNode hit) => pages.RevealSearchHit(hit);

    private static string Text(JsonNode? value, string key) => value?[key]?.GetValue<string>() ?? "";
    private static TextBlock Prose(string text, double size = 15, bool monospace = false)
    {
        var block = new TextBlock { Text = text, FontSize = size, TextWrapping = TextWrapping.Wrap, IsTextSelectionEnabled = true, LineHeight = size * 1.5 };
        if (monospace) block.FontFamily = new FontFamily("Consolas");
        return block;
    }

    internal async Task BindAsync(string id, string revision, int page)
    {
        string key = id + "/" + revision;
        if (identity == key) return;
        if (documentId == id && pages.HasPages)
        {
            generation++;
            identity = key;
            metadata.Clear();
            pageOverflowCounts.Clear();
            PageMetadataChanged?.Invoke();
            pages.InvalidateOverlays();
            return;
        }
        Clear(); identity = key; documentId = id;
        try { await pages.BindAsync(id, key, page); }
        catch { identity = ""; throw; }
    }

    private async Task<UIElement?> BuildOverlayAsync(int pageNumber, double pageWidth, double pageHeight, ImageSource source)
    {
        int current = generation;
        if (!metadata.TryGetValue(pageNumber, out var result)
            || (Text(result, "decorationsImage") is { Length: > 0 } cached && !File.Exists(cached))
            || (Text(result, "backgroundImage") is { Length: > 0 } cachedBackground && !File.Exists(cachedBackground)))
        {
            result = await backend.CallAsync("reading_page", new JsonObject { ["document_id"] = documentId, ["page"] = pageNumber, ["include_decorations"] = false });
            if (current != generation || result is null) return null;
            metadata[pageNumber] = result;
            if (result["retryable_block_ids"] is JsonArray retryList)
                RetryableBlockIds = retryList.Select(item => item?.GetValue<string>() ?? "").Where(id => id.Length > 0).ToArray();
            if (result["retryable_pages"] is JsonArray retryPageList)
                RetryablePages = retryPageList.OfType<JsonValue>().Select(v => v.TryGetValue<int>(out var idx) ? idx : -1).Where(idx => idx >= 0).ToArray();
            PageMetadataChanged?.Invoke();
        }
        var overlay = new Canvas { Width = pageWidth, Height = pageHeight, Clip = new RectangleGeometry { Rect = new Rect(0, 0, pageWidth, pageHeight) } };
        var blocks = result["blocks"]?.AsArray() ?? [];
        string backgroundPath = Text(result, "backgroundImage");
        bool hasBackground = backgroundPath.Length > 0;
        var positioned = result["backgroundBlocks"]?.AsArray().Select(value => value!.GetValue<string>()).ToHashSet();
        if (hasBackground)
        {
            // A URI source loads asynchronously and does not throw on decode failure.
            // Publish the cleared background and its translations together; otherwise
            // the original page shows through underneath the translated text.
            var background = new BitmapImage();
            try
            {
                var file = await global::Windows.Storage.StorageFile.GetFileFromPathAsync(backgroundPath);
                using var stream = await file.OpenReadAsync();
                await background.SetSourceAsync(stream);
                if (background.PixelWidth <= 0 || background.PixelHeight <= 0)
                    throw new InvalidOperationException("背景图片为空。");
            }
            catch (Exception error)
            {
                throw new InvalidOperationException("译文背景未能加载，已保留原页。请重新定位此页以重试。", error);
            }
            if (current != generation) return null;
            overlay.Children.Add(new Image { Source = background, Width = pageWidth,
                Height = pageHeight, Stretch = Stretch.Fill, IsHitTestVisible = false });
        }
        int overflowCount = 0;
        void AddRegions(bool sourceRegions)
        {
            foreach (var block in blocks)
            {
                if (block?["bbox"] is not JsonArray { Count: 4 } bbox || IsSourceRegion(Text(block, "kind")) != sourceRegions) continue;
                string id = Text(block, "id");
                bool unmaskedEdit = hasBackground && positioned is not null && !positioned.Contains(id) && block["editedByUser"]?.GetValue<bool>() == true;
                if (AddBlock(overlay, block, bbox, current, pageNumber, pageWidth, pageHeight, source,
                    hasBackground, positioned is null || (hasBackground && positioned.Contains(id)), unmaskedEdit,
                    result["layoutRightEdges"]?[id]?.GetValue<double>(),
                    result["layoutBottomEdges"]?[id]?.GetValue<double>(),
                    result["cellLayouts"]?[id]))
                    overflowCount++;
            }
        }
        if (hasBackground) AddRegions(true);
        AddRegions(false);
        int previousOverflow = pageOverflowCounts.GetValueOrDefault(pageNumber, 0);
        pageOverflowCounts[pageNumber] = overflowCount;
        if (previousOverflow != overflowCount) PageMetadataChanged?.Invoke();
        // This trusted local image contains original pixels only on PDF strokes.
        if (!hasBackground && Text(result, "decorationsImage") is { Length: > 0 } path)
            overlay.Children.Add(new Image { Source = new BitmapImage(new Uri(path)), Width = pageWidth, Height = pageHeight, Stretch = Stretch.Fill, IsHitTestVisible = false });
        // Source-region pixels and hit targets remain above text and strokes.
        if (!hasBackground) AddRegions(true);
        return overlay;
    }

    private static string PageMessage(JsonNode result)
    {
        string message = Text(result, "page_status") switch
        {
            "not_selected" => "本页未生成译文，显示原页。",
            "source_fallback" => Text(result, "error") is { Length: > 0 } error ? error : "本页解析未完成，保留原页。",
            _ => ""
        };
        if (Text(result, "decorations_error") is { Length: > 0 } decorationError) message += " " + decorationError;
        return message.Trim();
    }

    private static JsonNode[] UnlocatedBlocks(JsonNode result) => (result["blocks"]?.AsArray() ?? [])
        .OfType<JsonNode>().Where(block => block["bbox"] is not JsonArray { Count: 4 }).ToArray();

    internal (string Label, string Message)? CurrentPageNotice
    {
        get
        {
            if (!metadata.TryGetValue(CurrentPage - 1, out var result)) return null;
            string message = PageMessage(result);
            int count = UnlocatedBlocks(result).Length;
            int overflows = pageOverflowCounts.GetValueOrDefault(CurrentPage - 1, 0);
            if (message.Length == 0 && count == 0 && overflows == 0) return null;
            string label = Text(result, "page_status") is "not_selected" or "source_fallback" ? "原文保留" : message.Length > 0 ? "页面提示" : "";
            if (count > 0)
            {
                label += (label.Length > 0 ? " · " : "") + $"未定位 {count} 段";
                message += (message.Length > 0 ? "\n" : "") + $"有 {count} 个未定位段落，点击查看完整译文与原文。";
            }
            if (overflows > 0)
            {
                label += (label.Length > 0 ? " · " : "") + $"超出 {overflows} 段";
                message += (message.Length > 0 ? "\n" : "") + $"有 {overflows} 处译文超出原框，点击对应段落可在弹窗查看完整译文。";
            }
            return (label, $"第 {CurrentPage} 页：{message}");
        }
    }

    // Page notices belong to the existing pane header, never on top of PDF pixels.
    internal Flyout? CurrentPageDetails()
    {
        int pageNumber = CurrentPage - 1, current = generation;
        if (!metadata.TryGetValue(pageNumber, out var result) || CurrentPageNotice is not { } notice) return null;
        var details = new StackPanel { Spacing = 20 };
        var flyout = DetailsFlyout(details);
        details.Children.Add(Prose(notice.Message, 12));
        if (Text(result, "page_status") == "source_fallback")
        {
            var retryPage = new Button { Content = "重新解析本页", HorizontalAlignment = HorizontalAlignment.Left };
            retryPage.Click += (_, _) =>
            {
                flyout.Hide();
                if (current == generation && RetryPageRequested is not null) _ = RetryPageRequested(pageNumber);
            };
            details.Children.Add(retryPage);
        }
        foreach (var block in UnlocatedBlocks(result))
            details.Children.Add(BlockDetails(block, null, current, pageNumber, flyout));
        return flyout;
    }

    private bool AddBlock(Canvas overlay, JsonNode block, JsonArray bbox, int current, int pageNumber, double pageWidth, double pageHeight,
        ImageSource source, bool hasBackground, bool positioned, bool unmaskedEdit, double? layoutRight, double? layoutBottom, JsonNode? cellLayout)
    {
        double origX = bbox[0]!.GetValue<double>(), y = bbox[1]!.GetValue<double>();
        double origWidth = Math.Min(pageWidth, bbox[2]!.GetValue<double>()) - origX;
        double origHeight = Math.Min(pageHeight, bbox[3]!.GetValue<double>()) - y;
        if (origWidth <= 0 || origHeight <= 0) return false;
        double x = origX, width = origWidth, height = origHeight;
        if (hasBackground && positioned && cellLayout is not null)
        {
            x = cellLayout["left"]!.GetValue<double>();
            width = cellLayout["right"]!.GetValue<double>() - x;
        }
        else if (hasBackground && positioned)
        {
            if (layoutRight is double right) width = Math.Max(width, Math.Min(right, pageWidth) - x);
            if (layoutBottom is double bottom) height = Math.Max(height, Math.Min(bottom, pageHeight) - y);
        }
        string kind = Text(block, "kind"), status = Text(block, "status"), translated = Text(block, "translatedText");
        var area = new Grid { Width = width, Height = height, Background = new SolidColorBrush(Colors.Transparent), Clip = new RectangleGeometry { Rect = new Rect(0, 0, width, height) } };
        bool overflow = false;
        if (IsSourceRegion(kind) && !hasBackground)
        {
            var original = new Image { Width = pageWidth, Height = pageHeight, Stretch = Stretch.Fill, IsHitTestVisible = false, Source = source };
            var crop = new Canvas { Width = width, Height = height, IsHitTestVisible = false, Clip = new RectangleGeometry { Rect = new Rect(0, 0, width, height) } };
            Canvas.SetLeft(original, -x); Canvas.SetTop(original, -y); crop.Children.Add(original);
            area.Children.Add(crop);
        }
        if (kind is "text" or "heading" or "list" && status == "translated" && !string.IsNullOrWhiteSpace(translated) && (positioned || unmaskedEdit))
        {
            var color = ReadColor(block["backgroundColor"], Colors.White);
            if (!hasBackground || unmaskedEdit) area.Background = new SolidColorBrush(color);
            var translatedContent = TranslatedContent(block, width, height, pageWidth, pageHeight, source, color,
                cellLayout?["alignment"]?.GetValue<string>());
            overflow = translatedContent.Overflow;
            area.Children.Add(translatedContent.Content);
        }
        Border? hoverBorder = null;
        if (overflow)
        {
            // Never paint an opaque orange square floating in blank paper: inline
            // ellipsis already marks truncation, and hover reveals the exact region.
            hoverBorder = new Border
            {
                BorderThickness = new Thickness(0.75),
                BorderBrush = new SolidColorBrush(global::Windows.UI.Color.FromArgb(0, 10, 132, 255)),
                CornerRadius = new CornerRadius(1.5),
                IsHitTestVisible = false
            };
            area.Children.Add(hoverBorder);
        }
        if (status == "source_fallback")
        {
            double pillSize = Math.Clamp(origHeight * 0.65, 6, 9);
            var badge = new Border
            {
                Background = new SolidColorBrush(global::Windows.UI.Color.FromArgb(220, 217, 119, 6)),
                CornerRadius = new CornerRadius(2),
                Width = pillSize,
                Height = pillSize,
                HorizontalAlignment = HorizontalAlignment.Left,
                VerticalAlignment = VerticalAlignment.Bottom,
                Margin = new Thickness(Math.Max(0, origWidth - pillSize), 0, 0, 0),
                IsHitTestVisible = false,
                Child = new TextBlock
                {
                    Text = "!",
                    FontSize = Math.Max(5, pillSize * 0.72),
                    FontWeight = Microsoft.UI.Text.FontWeights.SemiBold,
                    HorizontalAlignment = HorizontalAlignment.Center,
                    VerticalAlignment = VerticalAlignment.Center,
                    Foreground = new SolidColorBrush(Colors.White)
                }
            };
            area.Children.Add(badge);
        }
        var target = new Button { Content = area, Width = width, Height = height, MinWidth = 0, MinHeight = 0, Padding = new Thickness(0), BorderThickness = new Thickness(0),
            CornerRadius = new CornerRadius(0), Background = new SolidColorBrush(Colors.Transparent), HorizontalContentAlignment = HorizontalAlignment.Stretch, VerticalContentAlignment = VerticalAlignment.Stretch,
            Clip = new RectangleGeometry { Rect = new Rect(0, 0, width, height) } };
        if (hoverBorder is not null)
        {
            target.PointerEntered += (_, _) => hoverBorder.BorderBrush = new SolidColorBrush(global::Windows.UI.Color.FromArgb(135, 10, 132, 255));
            target.PointerExited += (_, _) => hoverBorder.BorderBrush = new SolidColorBrush(global::Windows.UI.Color.FromArgb(0, 10, 132, 255));
        }
        string hint = overflow ? "此段译文超出原区域，点击查看全文" : status == "source_fallback" ? "此段未译，点击查看原因或重试" : "点击查看译文与原文";
        AutomationProperties.SetName(target, KindLabel(kind) + "：" + hint); ToolTipService.SetToolTip(target, hint);
        AutomationProperties.SetAutomationId(target, "ReadingBlock-" + Text(block, "id"));
        var flyout = DetailsFlyout();
        flyout.Opening += (_, _) =>
        {
            if (flyout.Content is null)
                flyout.Content = DetailsScroll(BlockDetails(block, bbox, current, pageNumber, flyout));
        };
        target.Flyout = flyout;
        Canvas.SetLeft(target, x); Canvas.SetTop(target, y); overlay.Children.Add(target);
        return overflow;
    }

    private static bool FitContent(FrameworkElement text, double width, double height, double initial, Action<double> setSize, double minimum)
    {
        bool Fits(double size)
        {
            setSize(size);
            text.Measure(new Size(width, double.PositiveInfinity));
            return text.DesiredSize.Height <= height + .01 && text.DesiredSize.Width <= width + .01;
        }
        if (Fits(initial)) return true;
        if (!Fits(minimum)) return false;
        double low = minimum, high = initial;
        for (int i = 0; i < 6; i++) { double middle = (low + high) / 2; if (Fits(middle)) low = middle; else high = middle; }
        Fits(low); return true;
    }

    private static global::Windows.UI.Color ReadColor(JsonNode? node, global::Windows.UI.Color fallback)
    {
        if (node is JsonArray { Count: 3 } rgb)
        {
            var channels = new byte[3];
            for (int i = 0; i < 3; i++)
            {
                if (rgb[i] is not JsonValue value) return fallback;
                double channel;
                if (value.TryGetValue<double>(out var number)) channel = number;
                else if (value.TryGetValue<int>(out var integer)) channel = integer;
                else return fallback;
                if (!double.IsFinite(channel) || channel < 0 || channel > 255) return fallback;
                channels[i] = (byte)Math.Round(channel);
            }
            return global::Windows.UI.Color.FromArgb(255, channels[0], channels[1], channels[2]);
        }
        return fallback;
    }

    private static string KindLabel(string kind) => kind switch { "heading" => "标题", "list" => "列表", "table" => "表格", "formula" => "公式", "figure" => "图片", "code" => "代码", _ => "段落" };
    private static bool IsSourceRegion(string kind) => kind is "table" or "formula" or "figure" or "code";
    private static ScrollViewer DetailsScroll(UIElement details)
    {
        var scroll = new ScrollViewer { Content = details, MaxWidth = 580, MaxHeight = 560,
            HorizontalContentAlignment = HorizontalAlignment.Stretch, HorizontalScrollMode = ScrollMode.Disabled,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled, VerticalScrollBarVisibility = ScrollBarVisibility.Auto };
        AutomationProperties.SetAutomationId(scroll, "ReadingDetailsScroll");
        return scroll;
    }
    private static Flyout DetailsFlyout(UIElement? details = null)
    {
        // The presenter has its own ScrollViewer. Disable horizontal scrolling
        // there too, so paragraphs measure against the available popup width.
        var style = new Style { TargetType = typeof(FlyoutPresenter) };
        style.Setters.Add(new Setter(FrameworkElement.MaxWidthProperty, 580d));
        style.Setters.Add(new Setter(ScrollViewer.HorizontalScrollModeProperty, ScrollMode.Disabled));
        style.Setters.Add(new Setter(ScrollViewer.HorizontalScrollBarVisibilityProperty, ScrollBarVisibility.Disabled));
        style.Setters.Add(new Setter(Control.IsTabStopProperty, true));
        return new Flyout { Content = details is null ? null : DetailsScroll(details), FlyoutPresenterStyle = style };
    }

    private StackPanel BlockDetails(JsonNode block, JsonArray? bbox, int current, int pageNumber, Flyout flyout)
    {
        string kind = Text(block, "kind"), status = Text(block, "status"), translated = Text(block, "translatedText"), source = Text(block, "sourceText");
        var details = new StackPanel { Spacing = 10, MaxWidth = 540 };
        details.Children.Add(new TextBlock { Text = KindLabel(kind) + (status == "source_fallback" ? " · 未译，原文保留" : status == "preserved" ? " · 原文保留" : ""), FontWeight = Microsoft.UI.Text.FontWeights.SemiBold });
        if (status == "source_fallback" && Text(block, "error") is { Length: > 0 } error) details.Children.Add(Prose(error, 12));
        bool returnedSource = status == "preserved" && Text(block, "model").Length > 0 ||
                              status == "translated" && translated.Trim() == source.Trim();
        if (returnedSource) details.Children.Add(Prose("模型返回了原文。", 12));
        if (status == "translated" && !returnedSource && !string.IsNullOrWhiteSpace(translated))
        {
            details.Children.Add(new TextBlock { Text = "完整译文", FontSize = 12 });
            string displayTranslated = FormatBlockDisplayText(block, translated);
            double indent = block["firstLineIndent"]?.GetValue<double>() ?? 0;
            if (indent > 0)
            {
                var prose = new RichTextBlock { FontSize = 15, LineHeight = 22.5, TextIndent = indent * 15 / ReferenceFontSize(block),
                    TextWrapping = TextWrapping.Wrap, IsTextSelectionEnabled = true };
                AppendParagraphText(prose, AddParagraph(prose), displayTranslated);
                details.Children.Add(prose);
            }
            else details.Children.Add(Prose(displayTranslated));
        }
        if (source.Length > 0)
        {
            details.Children.Add(new TextBlock { Text = kind == "code" ? "代码原文" : "原文", FontSize = 12 });
            details.Children.Add(Prose(source, kind == "code" ? 13 : 14, kind == "code"));
        }
        var actions = new WrapPanel { HorizontalSpacing = 8, VerticalSpacing = 8 };
        var locate = new Button { Content = "定位原文", FontSize = 12 };
        locate.Click += (_, _) => { if (current != generation) return; flyout.Hide(); LocateRequested?.Invoke(pageNumber, bbox?.DeepClone() as JsonArray); };
        actions.Children.Add(locate);
        if (!string.IsNullOrWhiteSpace(translated))
        {
            var copyTrans = new Button { Content = "复制译文", FontSize = 12 };
            copyTrans.Click += (_, _) =>
            {
                var pkg = new global::Windows.ApplicationModel.DataTransfer.DataPackage();
                pkg.SetText(translated);
                global::Windows.ApplicationModel.DataTransfer.Clipboard.SetContent(pkg);
            };
            actions.Children.Add(copyTrans);
        }
        string assistantText = (!string.IsNullOrWhiteSpace(translated) && translated.Trim() != source.Trim())
            ? $"原文：\n{source}\n\n译文：\n{translated}"
            : (source.Length > 0 ? source : translated);
        if (!string.IsNullOrWhiteSpace(assistantText))
        {
            var askBtn = new Button { Content = "询问助手", FontSize = 12 };
            askBtn.Click += (_, _) => { if (current != generation) return; flyout.Hide(); AskAssistantRequested?.Invoke(pageNumber, assistantText); };
            actions.Children.Add(askBtn);
        }
        var addTerm = new Button { Content = "加入术语…", FontSize = 12 };
        ToolTipService.SetToolTip(addTerm, "把这段里的某个词加入术语表，并重译含该词的段落");
        addTerm.Click += (_, _) => { if (current != generation) return; flyout.Hide(); AddTermRequested?.Invoke(source, translated); };
        actions.Children.Add(addTerm);
        bool canRetranslate = !IsSourceRegion(kind) && source.Trim().Length > 0;
        if (canRetranslate)
        {
            var editorPanel = new StackPanel { Spacing = 8, Visibility = Visibility.Collapsed };
            bool hasInlineMath = block["inlineMath"] is JsonArray { Count: > 0 };
            if (hasInlineMath)
                editorPanel.Children.Add(Prose("保留原有的行内公式占位符（[[PBM_...]]）不变，保存后自动恢复公式排版。", 12));
            string initialEdit = hasInlineMath
                ? (Text(block, "translatedTemplate") is { Length: > 0 } tmpl ? tmpl : Text(block, "sourceTemplate") is { Length: > 0 } srcTmpl ? srcTmpl : source)
                : (translated.Length > 0 ? translated : source);
            var editor = new TextBox { Text = initialEdit, AcceptsReturn = true, TextWrapping = TextWrapping.Wrap, MinHeight = 96, MaxHeight = 220, FontSize = 14 };
            var editError = new TextBlock { FontSize = 12, Foreground = new SolidColorBrush(Colors.Firebrick), TextWrapping = TextWrapping.Wrap, Visibility = Visibility.Collapsed };
            var editorActions = new WrapPanel { HorizontalSpacing = 8, VerticalSpacing = 8, RowAlignment = HorizontalAlignment.Right };
            var cancelEdit = new Button { Content = "取消", FontSize = 12 };
            var saveAndAddTerm = new Button { Content = "保存并加术语…", FontSize = 12 };
            var saveEdit = new Button { Content = "保存译文", FontSize = 12 };
            cancelEdit.Click += (_, _) => { editorPanel.Visibility = Visibility.Collapsed; editError.Visibility = Visibility.Collapsed; };
            async Task SaveAsync(bool openAddTerm)
            {
                if (current != generation) return;
                saveEdit.IsEnabled = false;
                saveAndAddTerm.IsEnabled = false;
                editError.Visibility = Visibility.Collapsed;
                try
                {
                    string edited = editor.Text;
                    if (EditBlockRequested is not null) await EditBlockRequested(Text(block, "id"), edited);
                    flyout.Hide();
                    if (openAddTerm) AddTermRequested?.Invoke(source, edited);
                }
                catch (Exception error)
                {
                    editError.Text = error.Message;
                    editError.Visibility = Visibility.Visible;
                }
                finally { if (current == generation) { saveEdit.IsEnabled = true; saveAndAddTerm.IsEnabled = true; } }
            }
            saveEdit.Click += async (_, _) => await SaveAsync(false);
            saveAndAddTerm.Click += async (_, _) => await SaveAsync(true);
            editorActions.Children.Add(cancelEdit);
            editorActions.Children.Add(saveAndAddTerm);
            editorActions.Children.Add(saveEdit);
            editorPanel.Children.Add(editor);
            editorPanel.Children.Add(editError);
            editorPanel.Children.Add(editorActions);
            details.Children.Add(editorPanel);

            var edit = new Button { Content = "编辑译文", FontSize = 12 };
            edit.Click += (_, _) =>
            {
                editorPanel.Visibility = editorPanel.Visibility == Visibility.Visible ? Visibility.Collapsed : Visibility.Visible;
                if (editorPanel.Visibility == Visibility.Visible) editor.Focus(FocusState.Programmatic);
            };
            actions.Children.Add(edit);

            var retry = new Button { Content = (status == "source_fallback" || returnedSource) ? "重试此段" : "重新翻译", FontSize = 12 };
            AutomationProperties.SetAutomationId(retry, "ReadingBlockRetryButton");
            retry.Click += async (_, _) => { if (current != generation) return; retry.IsEnabled = false; flyout.Hide(); try { if (RetryRequested is not null) await RetryRequested(Text(block, "id")); } finally { if (current == generation) retry.IsEnabled = true; } };
            actions.Children.Add(retry);
        }
        details.Children.Add(actions); return details;
    }
}
