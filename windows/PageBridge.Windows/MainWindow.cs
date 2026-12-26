using System.Text.Json.Nodes;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Microsoft.Windows.Storage.Pickers;

namespace PageBridge.Windows;

public sealed partial class MainWindow : Window
{
    private readonly BackendClient backend;
    private readonly Grid root = new();
    private readonly ContentControl interactionHost = new() { IsTabStop = false, HorizontalContentAlignment = HorizontalAlignment.Stretch, VerticalContentAlignment = VerticalAlignment.Stretch };
    private readonly ListView library = new() { SelectionMode = ListViewSelectionMode.Single };
    private readonly TextBox search = new() { PlaceholderText = "搜索文档名称" };
    private string libraryFilter = "all";
    private readonly TextBlock title = new() { Text = "打开一份 PDF", FontSize = 14, FontWeight = Microsoft.UI.Text.FontWeights.SemiBold, TextTrimming = TextTrimming.CharacterEllipsis };
    private readonly TextBlock subtitle = new() { Text = $"PageBridge {AppVersion.Display} · Windows", Opacity = .65, FontSize = 12 };
    private readonly TextBlock status = new() { Text = "就绪", TextTrimming = TextTrimming.CharacterEllipsis, VerticalAlignment = VerticalAlignment.Center };
    private readonly ProgressBar progress = new() { Minimum = 0, Maximum = 100, Width = 170, Visibility = Visibility.Collapsed };
    private readonly ComboBox mode = new() { Width = 100 };
    private readonly ComboBox zoom = new() { Width = 88 };
    private readonly PageNumberInput page = new();
    private readonly TextBlock pageCount = new() { Text = "/ 0 页", VerticalAlignment = VerticalAlignment.Center };
    private readonly ToggleSwitch sync = new() { IsOn = true, OnContent = "", OffContent = "", MinWidth = 0 };
    private ContinuousPdfPane originalPages = null!;
    private readonly Dictionary<string, int> pendingReading = [];
    private Microsoft.UI.Dispatching.DispatcherQueueTimer? readingTimer;
    private bool bindingPages, savingReading, closingAfterReading, allowClose;
    private readonly SemaphoreSlim readingGate = new(1, 1);
    private readonly Grid reader = new() { ColumnSpacing = 2 };
    private Grid leftPane = null!;
    private Grid rightPane = null!;
    private readonly TextBlock emptyTranslation = new() { Text = "完成翻译后在这里阅读译文", HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center, Opacity = .55 };
    private readonly Button translateButton = new() { Content = "翻译", MinWidth = 90 };
    private readonly SemaphoreSlim dialogs = new(1, 1);
    private JsonArray documents = [];
    private JsonArray folders = [];
    private JsonObject? selected;
    private CancellationTokenSource? translationCancellation;
    private bool loading, translationPreparing, windowClosed;
    private WindowSizing? sizing;
    private int renderGeneration, selectionGeneration;
    private int activeUiOperations;
    private double magnification = 1;

    public MainWindow(string? dataRoot = null)
    {
        backend = new BackendClient(dataRoot);
        Title = $"PageBridge {AppVersion.Display} · Windows" + (dataRoot is null ? "" : " · 验证文档库");
        SystemBackdrop = new MicaBackdrop();
        var iconPath = Path.Combine(AppContext.BaseDirectory, "Assets", "PageBridge.ico");
        if (File.Exists(iconPath)) AppWindow.SetIcon(iconPath);
        BuildMacLayout();
        InitializeDocumentSearch(); InitializeShortcuts();

        search.TextChanged += async (_, _) => { if (loading) return; RefreshList(); await Attempt(ReconcileSelectionAsync); };
        library.SelectionChanged += async (_, _) => { if (!loading && library.SelectedItem is ListViewItem { Tag: JsonObject doc }) await Attempt(() => OpenAsync(doc)); };
        mode.SelectionChanged += (_, _) => ApplyMode();
        zoom.SelectionChanged += (_, _) => { var text = zoom.SelectedItem?.ToString() ?? ""; if (double.TryParse(text.TrimEnd('%'), out var percent)) SetReaderZoom(percent / 100); else if (text == "适合宽度") SetReaderZoom(1); };
        page.ValueChanged += (_, _) => { if (!loading && selected is not null && !double.IsNaN(page.Value)) JumpToPage((int)page.Value); };
        translateButton.Click += async (_, _) => await Attempt(() => RunTranslationAsync(null));
        originalPages.Activated += _ => ActivateOriginal();
        originalPages.PositionChanged += ReaderPositionChanged;
        originalPages.PreviewError += message => status.Text = "预览加载失败：" + message;
        originalPages.ZoomWheelRequested += ZoomByWheel;
        structuredReading.ZoomWheelRequested += ZoomByWheel;
        sync.Toggled += (_, _) => { SynchronizeReaders(); UpdatePDFPaneLabels(); };
        Closed += (_, _) => { windowClosed = true; updatesPolling?.Cancel(); documentSearchCancellation?.Cancel(); readingTimer?.Stop(); assistantPanel.Dispose(); annotationsPanel.Dispose(); originalPages.Clear(); structuredReading.Clear(); backend.Dispose(); };
        AppWindow.Closing += async (_, e) =>
        {
            if (allowClose) return;
            if (minerUUpdateCancellation is not null) { e.Cancel = true; minerUUpdateCancellation.Cancel(); status.Text = "正在取消 MinerU 模型更新…"; return; }
            if (updateInstallPreparing) { e.Cancel = true; status.Text = "正在校验更新包，请稍候。"; return; }
            if (translationCancellation is not null || translationPreparing) { e.Cancel = true; status.Text = "请先结束或取消翻译，任务结束后再关闭窗口。"; return; }
            if (exportCancellation is not null) { e.Cancel = true; status.Text = "请先等待导出完成或取消导出，再关闭窗口。"; return; }
            if (pendingReading.Count == 0 && !savingReading) return;
            e.Cancel = true;
            if (closingAfterReading) return;
            closingAfterReading = true; root.IsHitTestVisible = false; readingTimer?.Stop();
            try { await PersistReadingAsync(); }
            catch (Exception error) { if (Application.Current is App app) app.RecordUiException(error); }
            finally { allowClose = true; }
            try { Close(); } catch { }
        };
        root.Loaded += async (_, _) =>
        {
            await Attempt(async () => { sizing ??= new WindowSizing(this, root.XamlRoot.RasterizationScale); await backend.CallAsync("recover"); await ReloadAsync(); });
            _ = CheckStartupUpdatesAsync();
        };
        ApplyMode();
    }

    private Button ActionButton(string label, Func<Task> action)
    {
        var button = new Button { Content = label, HorizontalAlignment = HorizontalAlignment.Stretch, FontSize = 12, MinHeight = 0, Padding = new Thickness(8, 4, 8, 4), CornerRadius = new CornerRadius(5) };
        button.Click += async (_, _) => await Attempt(action);
        return button;
    }
    private static string Text(JsonNode? node, string key) => node?[key]?.GetValue<string>() ?? "";
    private static bool Flag(JsonNode? node, string key) => node?[key]?.GetValue<bool>() ?? false;
    private async Task<ContentDialogResult> ShowDialogAsync(ContentDialog dialog)
    {
        await dialogs.WaitAsync();
        try
        {
            if (windowClosed || root.XamlRoot is null) return ContentDialogResult.None;
            dialog.RequestedTheme = root.ActualTheme;
            return await dialog.ShowAsync();
        }
        catch (Exception) when (windowClosed || root.XamlRoot is null) { return ContentDialogResult.None; }
        finally { dialogs.Release(); }
    }
    private async Task Attempt(Func<Task> action)
    {
        if (updateInstallPreparing || windowClosed) return;
        activeUiOperations++;
        try { await action(); }
        catch (Exception error)
        {
            if (Application.Current is App app) app.RecordUiException(error);
            if (windowClosed) return;
            status.Text = error.Message;
            try
            {
                if (root.XamlRoot is not null)
                    await ShowDialogAsync(new ContentDialog { XamlRoot = root.XamlRoot, Title = "无法完成操作", Content = error.Message, CloseButtonText = "好" });
            }
            catch (Exception dialogError)
            {
                if (Application.Current is App currentApp) currentApp.RecordUiException(dialogError);
            }
        }
        finally { activeUiOperations--; }
    }
    private Task DispatchJobProgressAsync(Action update)
    {
        // Await the UI callback so its exception reaches the operation's catch.
        var completion = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        if (!DispatcherQueue.TryEnqueue(() =>
        {
            try { if (!windowClosed) update(); completion.SetResult(); }
            catch (Exception error) { completion.SetException(error); }
        })) completion.SetCanceled();
        return completion.Task;
    }
    private async Task ReloadAsync(string? selectId = null)
    {
        documents = (await backend.CallAsync("list"))?.AsArray() ?? [];
        folders = (await backend.CallAsync("folders"))?.AsArray() ?? [];
        if (FilterName(libraryFilter) is null) libraryFilter = "all";
        RefreshList(); RefreshNavigation();
        if (selectId is not null)
        {
            var doc = documents.OfType<JsonObject>().FirstOrDefault(x => Text(x, "id") == selectId);
            if (doc is not null && !Flag(doc, "trashed")) await OpenAsync(doc);
            else await ReconcileSelectionAsync();
        }
        else if (selected is null && documents.OfType<JsonObject>().FirstOrDefault(x => !Flag(x, "trashed")) is { } first) await OpenAsync(first);
    }
    private void RefreshList()
    {
        if (loading) return;
        var query = search.Text.Trim(); loading = true; library.Items.Clear();
        foreach (var doc in SortedDocuments())
        {
            if (!InFilter(doc, libraryFilter) || !Text(doc, "name").Contains(query, StringComparison.CurrentCultureIgnoreCase)) continue;
            var item = new ListViewItem { Content = DocumentCard(doc), Tag = doc, HorizontalContentAlignment = HorizontalAlignment.Stretch, Padding = new Thickness(4, 3, 4, 3), CornerRadius = new CornerRadius(7), Margin = new Thickness(0, 2, 0, 2) };
            item.Resources["ListViewItemBackgroundSelected"] = new SolidColorBrush(global::Windows.UI.Color.FromArgb(36, 10, 132, 255));
            item.Resources["ListViewItemBackgroundSelectedPointerOver"] = new SolidColorBrush(global::Windows.UI.Color.FromArgb(48, 10, 132, 255));
            item.Resources["ListViewItemSelectionIndicatorBrush"] = Clear;
            item.Resources["ListViewItemSelectionIndicatorBrushPointerOver"] = Clear;
            item.Resources["ListViewItemSelectionIndicatorBrushPressed"] = Clear;
            item.ContextFlyout = DocumentMenu(doc);
            library.Items.Add(item);
            if (Text(doc, "id") == Text(selected, "id")) library.SelectedItem = item;
        }
        loading = false;
    }
    // A result counts only with a reading draft; anything else reads as untranslated.
    private static string StatusName(JsonObject? doc) => Text(doc, "status") switch { "completed" or "partial" when Text(doc, "reading_path") == "" => "未翻译", "completed" => "已完成", "partial" => "部分完成", "running" => "翻译中", "failed" => "翻译失败", "cancelled" => "已取消", _ => "未翻译" };
    private async Task OpenAsync(JsonObject doc)
    {
        int generation = ++selectionGeneration;
        if (!await CloseSettingsAsync() || generation != selectionGeneration) return;
        await UnbindDocumentAsync();
        if (generation != selectionGeneration) return;
        ContinuousPdfPane.Anchor? retainedPosition = Text(selected, "id") == Text(doc, "id") ? ActiveReadingPosition : null;
        if (Text(selected, "id") != Text(doc, "id")) annotationHistory.Clear();
        bindingPages = true; selected = doc; loading = true; title.Text = Path.GetFileNameWithoutExtension(Text(doc, "name")); subtitle.Text = $"{LanguageName(Text(doc, "source_language"))} → {LanguageName(Text(doc, "target_language"))} · {doc["page_count"]} 页";
        ResetStructuredReading();
        if (mode.SelectedIndex == 2 && !HasReading) mode.SelectedIndex = 0;
        page.Maximum = Math.Max(1, doc["page_count"]?.GetValue<int>() ?? 1); page.Value = Math.Clamp(doc["current_page"]?.GetValue<int>() ?? 1, 1, page.Maximum);
        pageCount.Text = $"/ {page.Maximum} 页"; loading = false; RefreshList(); UpdateDocumentState(); await RenderAsync(retainedPosition);
        if (generation == selectionGeneration) await LoadReadingAsync();
    }
    private async Task RenderAsync(ContinuousPdfPane.Anchor? retainedPosition)
    {
        if (selected is null) return;
        int generation = ++renderGeneration; var doc = selected; string id = Text(doc, "id");
        int targetPage = Math.Clamp((int)page.Value, 1, (int)page.Maximum);
        bindingPages = true;
        try
        {
            await originalPages.BindAsync(id, id + "/original/" + Text(doc, "input_path"), targetPage);
            if (generation != renderGeneration) return;
            ApplyStructuredVisibility();
            await RefreshStructuredPageAsync();
            if (retainedPosition is { } position)
            {
                if (HasReading) structuredReading.MoveTo(position);
                originalPages.MoveTo(position);
            }
        }
        finally { if (generation == renderGeneration) bindingPages = false; }
        if (generation == renderGeneration) RememberReading(id, Math.Clamp((int)page.Value, 1, (int)page.Maximum));
    }
    private void ApplyMode()
    {
        var anchor = ActiveReadingPosition;
        bool wasBinding = bindingPages;
        bindingPages = true;
        try
        {
            ResetDocumentSearch();
            UpdateModeButtons();
            leftPane.Visibility = mode.SelectedIndex == 2 ? Visibility.Collapsed : Visibility.Visible;
            rightPane.Visibility = mode.SelectedIndex == 0 ? Visibility.Collapsed : Visibility.Visible;
            originalPages.SetActive(mode.SelectedIndex != 2);
            structuredReading.SetActive(mode.SelectedIndex != 0 && HasReading);
            reader.ColumnDefinitions[0].Width = mode.SelectedIndex == 2 ? new GridLength(0) : new GridLength(1, GridUnitType.Star);
            reader.ColumnDefinitions[1].Width = mode.SelectedIndex == 0 ? new GridLength(0) : new GridLength(1, GridUnitType.Star);
            structuredActive = HasReading && mode.SelectedIndex == 2;
            if (wasBinding || selected is null) return;
            // ChangeView clamps against the measured extent. A wider pane can
            // put the saved page beyond the previous extent until layout finishes.
            reader.UpdateLayout();
            if (structuredActive) structuredReading.MoveTo(anchor);
            else
            {
                originalPages.MoveTo(anchor);
                if (mode.SelectedIndex == 1 && sync.IsOn && HasReading)
                    structuredReading.MoveTo(anchor);
            }
        }
        // ChangeView reports the final offset through ViewChanged. Reading it
        // synchronously here would publish the previous, clamped page number.
        finally { bindingPages = wasBinding; }
    }
    private void JumpToPage(int value)
    {
        value = Math.Clamp(value, 1, (int)page.Maximum);
        if (HasReading && structuredActive) structuredReading.Jump(value);
        else originalPages.Jump(value);
        if (sync.IsOn && mode.SelectedIndex == 1 && HasReading) { originalPages.Jump(value); structuredReading.Jump(value); }
        if (selected is not null) RememberReading(Text(selected, "id"), value);
        UpdateNavigationPage();
    }
    private void ReaderPositionChanged(ContinuousPdfPane pane)
    {
        if (bindingPages || selected is null || (HasReading && structuredActive)) return;
        SynchronizeReaders();
        AcceptReadingPosition(pane.CurrentPage);
    }
    private void RememberReading(string id, int value)
    {
        foreach (var document in documents.OfType<JsonObject>().Where(d => Text(d, "id") == id)) document["current_page"] = value;
        if (selected is not null && Text(selected, "id") == id) selected["current_page"] = value;
        pendingReading[id] = value;
        if (readingTimer is null)
        {
            readingTimer = DispatcherQueue.CreateTimer(); readingTimer.IsRepeating = true; readingTimer.Interval = TimeSpan.FromMilliseconds(350);
            readingTimer.Tick += async (_, _) => { if (!savingReading) await PersistReadingAsync(); };
        }
        readingTimer.Start();
    }
    private async Task PersistReadingAsync()
    {
        if (windowClosed) return;
        await readingGate.WaitAsync();
        if (windowClosed) { readingGate.Release(); return; }
        savingReading = true;
        try
        {
            foreach (var (id, value) in pendingReading.ToArray())
            {
                var reading = await backend.CallAsync("reading", new JsonObject { ["document_id"] = id, ["page"] = value });
                if (pendingReading.TryGetValue(id, out int latest) && latest == value) pendingReading.Remove(id);
                foreach (var document in documents.OfType<JsonObject>().Where(d => Text(d, "id") == id))
                    if (reading?["last_opened"] is JsonNode timestamp) document["last_opened"] = timestamp.DeepClone();
            }
            if (readingTimer is not null) readingTimer.Interval = TimeSpan.FromMilliseconds(350);
        }
        catch (Exception error)
        {
            if (!windowClosed) status.Text = "阅读位置保存失败：" + error.Message;
            if (readingTimer is not null) readingTimer.Interval = TimeSpan.FromSeconds(2);
        }
        finally { savingReading = false; readingGate.Release(); if (pendingReading.Count == 0) readingTimer?.Stop(); }
    }
    private Task ChangePage(int delta) { page.Value = Math.Clamp(page.Value + delta, 1, page.Maximum); return Task.CompletedTask; }
    private async Task ImportAsync()
    {
        var picker = new FileOpenPicker(AppWindow.Id);
        picker.FileTypeFilter.Add(".pdf");
        var files = await picker.PickMultipleFilesAsync();
        await ImportPathsAsync(files.Select(file => file.Path));
    }
    private async Task<string?> PickSavePathAsync(string name, string kind, string extension)
    {
        var picker = new FileSavePicker(AppWindow.Id) { SuggestedFileName = name, DefaultFileExtension = extension };
        picker.FileTypeChoices.Add(kind, new List<string> { extension });
        return (await picker.PickSaveFileAsync())?.Path;
    }
    private async Task ExportAsync(string kind)
    {
        if (selected is null) return;
        var documentId = Text(selected, "id");
        if (await PickSavePathAsync(Path.GetFileNameWithoutExtension(Text(selected, "name")) + "-" + kind, "PDF 文档", ".pdf") is not { } path) return;
        await backend.CallAsync("export", new JsonObject { ["document_id"] = documentId, ["kind"] = kind, ["destination"] = path }); status.Text = "已导出：" + path;
    }
    private async Task<string?> PromptAsync(string heading, string value = "")
    {
        var input = new TextBox { Text = value, MinWidth = 320, MaxLength = 100 };
        var dialog = new ContentDialog { XamlRoot = root.XamlRoot, Title = heading, Content = input, PrimaryButtonText = "保存", CloseButtonText = "取消", DefaultButton = ContentDialogButton.Primary };
        return await ShowDialogAsync(dialog) == ContentDialogResult.Primary ? input.Text.Trim() : null;
    }
    private async Task CreateFolderAsync() { if (await PromptAsync("新建文件夹") is { Length: > 0 } name) { await backend.CallAsync("create_folder", new JsonObject { ["name"] = name }); await ReloadAsync(); } }

    private async Task UpdateReadingBlockAsync(string blockId, string translatedText)
    {
        if (selected is null) return;
        if (translationCancellation is not null || translationPreparing)
            throw new InvalidOperationException("当前文档正在翻译，请完成后再修改译文。");
        string docId = Text(selected, "id");
        var updated = await backend.CallAsync("update_reading_block", new JsonObject
        {
            ["document_id"] = docId,
            ["block_id"] = blockId,
            ["translated_text"] = translatedText
        });
        if (updated is JsonObject record)
        {
            for (int i = 0; i < documents.Count; i++)
                if (Text(documents[i], "id") == docId) { documents[i] = record.DeepClone(); break; }
            if (selected is not null && Text(selected, "id") == docId)
            {
                selected = record.DeepClone() as JsonObject;
                UpdateDocumentState();
                await RefreshStructuredPageAsync();
            }
            RefreshList();
            status.Text = "已保存译文修改。";
        }
    }

    private async Task RunTranslationAsync(IReadOnlyList<string>? retryBlockIds, IReadOnlyList<string>? retryTerms = null,
        IReadOnlyList<int>? retryPages = null)
    {
        bool hasRetryIds = retryBlockIds is { Count: > 0 };
        bool hasRetryPages = retryPages is { Count: > 0 };
        bool isRetry = hasRetryIds || hasRetryPages || retryTerms is not null;
        if (translationCancellation is not null)
        {
            if (!isRetry) { translationCancellation.Cancel(); status.Text = "正在取消并清理任务…"; }
            else status.Text = "已有翻译正在进行，请完成后再重试。";
            return;
        }
        if (translationPreparing || minerUUpdateCancellation is not null || selected is null) return;
        if (exportCancellation is not null) { status.Text = "正在导出 PDF，请完成或取消导出后再翻译。"; return; }
        if (Flag(selected, "trashed")) throw new InvalidOperationException("请先从回收站恢复文档。");
        var docId = Text(selected, "id");
        var name = Text(selected, "name");
        var initialSource = Text(selected, "source_language");
        var initialTarget = Text(selected, "target_language");
        translationPreparing = true;
        try
        {
            var services = await backend.CallAsync("profiles"); var serviceId = Text(services, "active_id");
            if (serviceId == "") { await SettingsAsync(); return; }
            var choice = !isRetry ? await TranslationDialogAsync(name, services)
                : new TranslationChoice(initialSource, initialTarget, null);
            if (choice is null) return;
            var profileNode = services?["profiles"]?.AsArray().FirstOrDefault(p => Text(p, "id") == serviceId);
            bool isLocalService = Text(profileNode, "kind") == "ollama";
            int serviceConcurrency = profileNode?["concurrency"]?.GetValue<int>() ?? 2;
            int totalPageCount = Math.Max(1, selected?["page_count"]?.GetValue<int>() ?? (int)page.Maximum);
            int currentVisiblePage = Math.Clamp((int)page.Value, 1, totalPageCount);
            var existingDraftPages = choice.Append
                ? (selected?["reading_pages"]?.AsArray().Select(n => n?.GetValue<int>() ?? 0).ToHashSet() ?? new HashSet<int>())
                : new HashSet<int>();
            using var cancellation = new CancellationTokenSource();
            translationCancellation = cancellation; translationPreparing = false;
            translateButton.Content = "取消翻译"; progress.Visibility = Visibility.Visible; progress.IsIndeterminate = true;
            foreach (var document in documents.OfType<JsonObject>().Where(d => Text(d, "id") == docId)) document["status"] = "running";
            if (selected is not null && Text(selected, "id") == docId) { selected["status"] = "running"; UpdateDocumentState(); translateButton.Content = "取消翻译"; }
            RefreshList();
            try
            {
                if (!isRetry)
                {
                    var planned = ParsePageSelection(choice.Pages, totalPageCount)
                        .Where(n => !existingDraftPages.Contains(n)).ToList();
                    var batches = PlanProgressiveBatches(planned, currentVisiblePage, isLocalService, serviceConcurrency);
                    int totalPlanned = planned.Count;
                    int completedBefore = 0;
                    int savedPageCount = existingDraftPages.Count;
                    bool appending = choice.Append;
                    for (int i = 0; i < batches.Count; i++)
                    {
                        cancellation.Token.ThrowIfCancellationRequested();
                        int batch = i + 1;
                        var batchPages = batches[i];
                        string rangeArg = FormatPageSelection(batchPages);
                        string prefix = batches.Count > 1 ? $"已完成 {completedBefore} / {totalPlanned} 页 · 第 {batch} 批 · " : "";
                        double? parseSeconds = null;
                        string WithParseTime(string message) => parseSeconds is double elapsed
                            ? $"{message} · MinerU 解析耗时 {elapsed:F1} 秒" : message;
                        progress.IsIndeterminate = batches.Count == 1;
                        status.Text = prefix + "正在准备对照阅读…";
                        var completed = await backend.TranslateAsync(docId, serviceId, choice.Source, choice.Target, rangeArg, evt => DispatchJobProgressAsync(() =>
                        {
                            if (!ReferenceEquals(translationCancellation, cancellation) || cancellation.IsCancellationRequested) return;
                            if (evt["progress"] is JsonValue value && value.TryGetValue<double>(out var amount))
                            {
                                progress.IsIndeterminate = false;
                                if (batches.Count > 1 && totalPlanned > 0)
                                    progress.Value = (completedBefore + Math.Clamp(amount, 0, 1) * batchPages.Count) / totalPlanned * 100;
                                else
                                    progress.Value = amount * 100;
                            }
                            if (evt["parseSeconds"] is JsonValue time && time.TryGetValue<double>(out var seconds) && double.IsFinite(seconds) && seconds >= 0)
                                parseSeconds = seconds;
                            var message = Text(evt, "message"); if (message != "") status.Text = WithParseTime(prefix + message);
                        }), cancellation.Token, null, choice.GlossaryIds, null,
                            appending, choice.TranslateTables, choice.ParseWorkers, null);
                        if (completed is not null)
                        {
                            for (int d = 0; d < documents.Count; d++)
                                if (Text(documents[d], "id") == docId) { documents[d] = completed.DeepClone(); break; }
                            if (selected is not null && Text(selected, "id") == docId)
                            {
                                selected = completed.DeepClone() as JsonObject;
                                UpdateDocumentState();
                                translateButton.Content = "取消翻译";
                                if (batch == 1 && mode.SelectedIndex == 0 && HasReading)
                                {
                                    mode.SelectedIndex = 1;
                                    if (!batchPages.Contains(Math.Clamp((int)page.Value, 1, totalPageCount)))
                                        JumpToPage(batchPages[0]);
                                }
                                ApplyStructuredVisibility();
                                await RefreshStructuredPageAsync();
                            }
                            RefreshList();
                        }
                        cancellation.Token.ThrowIfCancellationRequested();
                        if (completed?["parseSeconds"] is JsonValue duration && duration.TryGetValue<double>(out var finalSeconds)
                            && double.IsFinite(finalSeconds) && finalSeconds >= 0) parseSeconds = finalSeconds;
                        completedBefore = Math.Min(totalPlanned, completedBefore + batchPages.Count);
                        if (completed?["rateLimitPaused"] is JsonValue rlPaused && rlPaused.TryGetValue<bool>(out var pausedByRateLimit) && pausedByRateLimit)
                        {
                            status.Text = $"触发接口限流保护，已保存已完成批次（{completedBefore} / {totalPlanned} 页）并暂停自动续译；稍后可继续翻译剩余页面。";
                            break;
                        }
                        if (i + 1 < batches.Count)
                        {
                            if (completed is null || completed["reading_pages"] is not JsonArray translatedPages || translatedPages.Count <= savedPageCount)
                            {
                                status.Text = $"第 {batch} 批已保存。页码进度未推进，自动翻译已暂停。";
                                break;
                            }
                            savedPageCount = translatedPages.Count;
                            appending = true;
                        }
                        else
                        {
                            string finished = batches.Count > 1
                                ? $"已完成 {totalPlanned} / {totalPlanned} 页，阅读稿已全部保存。"
                                : Text(completed, "status") == "partial" ? "部分完成，未译段落可单独重试" : "翻译完成";
                            if (batches.Count > 1 && Text(completed, "status") == "partial")
                                finished += "部分内容保留原文，未译段落可单独重试。";
                            status.Text = WithParseTime(finished);
                        }
                    }
                }
                else
                {
                    cancellation.Token.ThrowIfCancellationRequested();
                    double? parseSeconds = null;
                    string WithParseTime(string message) => parseSeconds is double elapsed
                        ? $"{message} · MinerU 解析耗时 {elapsed:F1} 秒" : message;
                    progress.IsIndeterminate = true;
                    status.Text = "正在重试未完成内容…";
                    var completed = await backend.TranslateAsync(docId, serviceId, choice.Source, choice.Target, null, evt => DispatchJobProgressAsync(() =>
                    {
                        if (!ReferenceEquals(translationCancellation, cancellation) || cancellation.IsCancellationRequested) return;
                        if (evt["progress"] is JsonValue value && value.TryGetValue<double>(out var amount)) { progress.IsIndeterminate = false; progress.Value = amount * 100; }
                        if (evt["parseSeconds"] is JsonValue time && time.TryGetValue<double>(out var seconds) && double.IsFinite(seconds) && seconds >= 0)
                            parseSeconds = seconds;
                        var message = Text(evt, "message"); if (message != "") status.Text = WithParseTime(message);
                    }), cancellation.Token, hasRetryIds ? retryBlockIds : null, choice.GlossaryIds, retryTerms,
                        false, choice.TranslateTables, choice.ParseWorkers, hasRetryPages ? retryPages : null);
                    cancellation.Token.ThrowIfCancellationRequested();
                    if (completed?["parseSeconds"] is JsonValue duration && duration.TryGetValue<double>(out var finalSeconds)
                        && double.IsFinite(finalSeconds) && finalSeconds >= 0) parseSeconds = finalSeconds;
                    status.Text = WithParseTime(retryTerms is not null ? "已按术语重译相关段落"
                        : Text(completed, "status") == "partial" ? "部分完成，未译段落可单独重试" : "重试完成");
                }
            }
            catch (OperationCanceledException) { status.Text = "已取消，已保存的译稿可继续使用。"; }
            finally
            {
                translationPreparing = true;
                translationCancellation = null; translateButton.Content = "翻译"; progress.Visibility = Visibility.Collapsed;
                await ReloadAsync(Text(selected, "id")); if (docId == Text(selected, "id") && HasReading && mode.SelectedIndex == 0) mode.SelectedIndex = 1;
            }
        }
        finally { translationPreparing = false; }
    }

    private static List<int> ParsePageSelection(string? range, int pageCount)
    {
        if (pageCount <= 0) return [];
        if (string.IsNullOrWhiteSpace(range)) return Enumerable.Range(1, pageCount).ToList();
        var selected = new SortedSet<int>();
        foreach (var part in range.Split(','))
        {
            var bounds = part.Trim().Split('-');
            if (bounds.Length is < 1 or > 2 || !int.TryParse(bounds[0], out int first) || !int.TryParse(bounds[^1], out int last)
                || first < 1 || last < first || last > pageCount) continue;
            for (int n = first; n <= last; n++) selected.Add(n);
        }
        return selected.ToList();
    }

    private static string FormatPageSelection(IReadOnlyList<int> pages)
    {
        var sorted = pages.Distinct().OrderBy(n => n).ToList();
        if (sorted.Count == 0) return "";
        var ranges = new List<string>();
        int start = sorted[0], end = sorted[0];
        for (int i = 1; i < sorted.Count; i++)
        {
            if (sorted[i] == end + 1) end = sorted[i];
            else { ranges.Add(start == end ? start.ToString() : $"{start}-{end}"); start = end = sorted[i]; }
        }
        ranges.Add(start == end ? start.ToString() : $"{start}-{end}");
        return string.Join(",", ranges);
    }

    private static List<List<int>> PlanProgressiveBatches(List<int> targetPages, int currentPage, bool isLocal, int concurrency)
    {
        if (targetPages.Count == 0) return [];
        int singleMax = (isLocal || concurrency <= 1) ? 8 : SingleBatchPageLimit;
        if (targetPages.Count <= singleMax) return [targetPages];
        var ordered = targetPages.Contains(currentPage)
            ? targetPages.Where(p => p >= currentPage).Concat(targetPages.Where(p => p < currentPage)).ToList()
            : targetPages;
        int firstSize = (isLocal || concurrency <= 1) ? 4 : (concurrency >= 4 ? 8 : 6);
        int steadySize = (isLocal || concurrency <= 1) ? 15 : 30;
        int coalesceMax = Math.Min(TranslationBatchLimit, steadySize + 8);
        var batches = new List<List<int>>();
        int firstEnd = Math.Min(ordered.Count, firstSize);
        batches.Add(ordered.GetRange(0, firstEnd));
        int cursor = firstEnd;
        while (cursor < ordered.Count)
        {
            int remaining = ordered.Count - cursor;
            int take = remaining <= coalesceMax ? remaining : Math.Min(steadySize, remaining);
            batches.Add(ordered.GetRange(cursor, take));
            cursor += take;
        }
        return batches;
    }

}
