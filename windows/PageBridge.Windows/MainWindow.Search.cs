using System.Text.Json.Nodes;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Automation;
using global::Windows.System;

namespace PageBridge.Windows;

public sealed partial class MainWindow
{
    private readonly Grid documentSearchBar = new() { Visibility = Visibility.Collapsed, Padding = new Thickness(19, 7, 19, 7), ColumnSpacing = 8 };
    private readonly TextBox documentQuery = new() { Width = 280, MaxLength = 200, Height = 30, MinHeight = 0, FontSize = 12, Padding = new Thickness(8, 4, 8, 4) };
    private readonly ComboBox searchScopeBox = new() { Width = 78, MinHeight = 0, Height = 28, FontSize = 12 };
    private readonly Button searchPrevButton = new() { Content = "↑", IsEnabled = false, MinWidth = 28, MinHeight = 0, Height = 28, Padding = new Thickness(6, 0, 6, 0), FontSize = 12 };
    private readonly Button searchNextButton = new() { Content = "↓", IsEnabled = false, MinWidth = 28, MinHeight = 0, Height = 28, Padding = new Thickness(6, 0, 6, 0), FontSize = 12 };
    private readonly Button searchResultsButton = new() { Content = "列表 0", IsEnabled = false, MinHeight = 0, Height = 28, FontSize = 12 };
    private readonly TextBlock searchProgress = new() { FontSize = 11, Opacity = .65, VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis };
    private readonly ListView searchResultList = new() { Width = 370, MaxHeight = 340, SelectionMode = ListViewSelectionMode.Single };
    private readonly Flyout searchResultsFlyout = new();
    private readonly List<JsonNode> searchHitsList = [];
    private int currentSearchHitIndex = -1;
    private string lastSearchedQuery = "";
    private CancellationTokenSource? documentSearchCancellation;
    private int documentSearchGeneration;

    private void InitializeDocumentSearch()
    {
        foreach (var width in new[] { GridLength.Auto, GridLength.Auto, GridLength.Auto, GridLength.Auto, GridLength.Auto, GridLength.Auto, new GridLength(1, GridUnitType.Star), GridLength.Auto })
            documentSearchBar.ColumnDefinitions.Add(new() { Width = width });
        AutomationProperties.SetAutomationId(documentQuery, "DocumentSearchQuery");
        AutomationProperties.SetName(documentQuery, "文内搜索词"); documentSearchBar.Children.Add(documentQuery);
        foreach (var label in new[] { "全部", "原文", "译文" }) searchScopeBox.Items.Add(label);
        searchScopeBox.SelectedIndex = 0;
        searchScopeBox.SelectionChanged += async (_, _) =>
        {
            if (documentSearchBar.Visibility == Visibility.Visible && documentQuery.Text.Trim().Length > 0)
                await Attempt(SearchDocumentAsync);
        };
        Grid.SetColumn(searchScopeBox, 1); documentSearchBar.Children.Add(searchScopeBox);
        var run = ActionButton("搜索", SearchDocumentAsync); Grid.SetColumn(run, 2); documentSearchBar.Children.Add(run);
        AutomationProperties.SetAutomationId(run, "DocumentSearchRun");
        ToolTipService.SetToolTip(searchPrevButton, "上一项 (Shift+F3 / Ctrl+Shift+G)");
        searchPrevButton.Click += (_, _) => StepDocumentSearchHit(-1);
        Grid.SetColumn(searchPrevButton, 3); documentSearchBar.Children.Add(searchPrevButton);
        ToolTipService.SetToolTip(searchNextButton, "下一项 (F3 / Ctrl+G)");
        searchNextButton.Click += (_, _) => StepDocumentSearchHit(1);
        Grid.SetColumn(searchNextButton, 4); documentSearchBar.Children.Add(searchNextButton);
        searchResultList.IsItemClickEnabled = true;
        searchResultList.ItemClick += (_, args) =>
        {
            if (args.ClickedItem is ListViewItem { Tag: int idx } && idx >= 0 && idx < searchHitsList.Count)
            {
                currentSearchHitIndex = idx;
                RevealDocumentSearchHit(searchHitsList[idx]);
                UpdateSearchCounter();
                searchResultsFlyout.Hide();
            }
        };
        searchResultsFlyout.Content = searchResultList;
        searchResultsButton.Flyout = searchResultsFlyout; Grid.SetColumn(searchResultsButton, 5); documentSearchBar.Children.Add(searchResultsButton);
        AutomationProperties.SetAutomationId(searchResultsButton, "DocumentSearchResults");
        Grid.SetColumn(searchProgress, 6); documentSearchBar.Children.Add(searchProgress);
        var close = Tool("close", null, "关闭搜索", () => { HideDocumentSearch(); return Task.CompletedTask; }); Grid.SetColumn(close, 7); documentSearchBar.Children.Add(close);
        Grid.SetRow(documentSearchBar, 2); workspace.Children.Add(documentSearchBar); themedBars.Add(documentSearchBar);
        documentQuery.KeyDown += async (_, e) =>
        {
            if (e.Key == VirtualKey.Enter)
            {
                e.Handled = true;
                string trimmed = documentQuery.Text.Trim();
                if (trimmed.Length > 0 && trimmed == lastSearchedQuery && searchHitsList.Count > 0)
                    StepDocumentSearchHit(1);
                else
                    await Attempt(SearchDocumentAsync);
            }
            else if (e.Key == VirtualKey.Escape) { HideDocumentSearch(); e.Handled = true; }
        };
        documentQuery.PlaceholderText = "搜索原文或译文中的文字";
        documentQuery.TextChanged += (_, _) => ResetDocumentSearch();
        originalPages.LinkInvoked += async (_, link) => await Attempt(async () =>
        {
            ActivateOriginal();
            if (Text(link, "kind") == "page") { NavigateReading(link["page"]!.GetValue<int>()); return; }
            if (!Uri.TryCreate(Text(link, "url"), UriKind.Absolute, out var uri) || uri.Scheme is not ("https" or "http" or "mailto") || uri.UserInfo.Length > 0) return;
            if (!await Launcher.LaunchUriAsync(uri)) throw new InvalidOperationException("无法打开此链接，请检查默认浏览器。");
        });
    }

    private void ShowDocumentSearch()
    {
        if (selected is null) return;
        searchScopeBox.Visibility = HasReading ? Visibility.Visible : Visibility.Collapsed;
        documentSearchBar.Visibility = Visibility.Visible;
        documentQuery.Focus(FocusState.Programmatic); documentQuery.SelectAll();
    }

    private void HideDocumentSearch() { ResetDocumentSearch(); documentSearchBar.Visibility = Visibility.Collapsed; }

    private void ResetDocumentSearch()
    {
        documentSearchGeneration++; documentSearchCancellation?.Cancel(); documentSearchCancellation = null;
        searchResultsFlyout.Hide(); searchResultList.Items.Clear(); searchHitsList.Clear();
        currentSearchHitIndex = -1; lastSearchedQuery = "";
        searchResultsButton.Content = "列表 0"; searchResultsButton.IsEnabled = false;
        searchPrevButton.IsEnabled = false; searchNextButton.IsEnabled = false;
        searchProgress.Text = "";
        originalPages.ClearSearchHits();
        structuredReading.ClearSearchHits();
    }

    private void UpdateSearchCounter()
    {
        bool hasHits = searchHitsList.Count > 0;
        searchPrevButton.IsEnabled = hasHits;
        searchNextButton.IsEnabled = hasHits;
        searchResultsButton.IsEnabled = hasHits;
        searchResultsButton.Content = "列表 " + searchHitsList.Count;
        if (hasHits)
            searchProgress.Text = $"{Math.Max(1, currentSearchHitIndex + 1)} / {searchHitsList.Count}";
    }

    private void StepDocumentSearchHit(int delta)
    {
        if (searchHitsList.Count == 0) return;
        int count = searchHitsList.Count;
        if (currentSearchHitIndex < 0 || currentSearchHitIndex >= count)
            currentSearchHitIndex = delta >= 0 ? 0 : count - 1;
        else
            currentSearchHitIndex = (currentSearchHitIndex + (delta % count) + count) % count;
        RevealDocumentSearchHit(searchHitsList[currentSearchHitIndex]);
        UpdateSearchCounter();
    }

    private void RevealDocumentSearchHit(JsonNode hit)
    {
        int targetPage = hit["page"]!.GetValue<int>();
        bool inTranslation = Flag(hit, "in_translation");
        if (inTranslation && HasReading)
        {
            if (mode.SelectedIndex == 0) mode.SelectedIndex = 1;
            if (sync.IsOn || mode.SelectedIndex == 2)
                page.Value = targetPage + 1;
            structuredReading.RevealSearchHit(hit);
        }
        else
        {
            NavigateReading(targetPage);
            originalPages.RevealSearchHit(hit);
        }
    }

    private async Task SearchDocumentAsync()
    {
        ResetDocumentSearch();
        string query = documentQuery.Text.Trim(), id = Text(selected, "id");
        if (id == "" || query == "") return;
        int generation = documentSearchGeneration, scanned = 0;
        using var cancellation = new CancellationTokenSource(); documentSearchCancellation = cancellation;
        var hits = new List<JsonNode>();
        string searchMode = !HasReading ? "original"
            : searchScopeBox.SelectedIndex == 1 ? "original"
            : searchScopeBox.SelectedIndex == 2 ? "translated"
            : mode.SelectedIndex == 2 ? "translated" : "dual";
        string hash = "", readingHash = ""; bool limited = false; int rectangleCount = 0;
        try
        {
            while (true)
            {
                searchProgress.Text = "正在搜索 · 已检查 " + scanned + " 页";
                var data = await backend.CallAsync("search_document", new JsonObject
                {
                    ["document_id"] = id, ["query"] = query, ["start_page"] = scanned, ["mode"] = searchMode
                }, cancellation.Token);
                if (generation != documentSearchGeneration) return;
                var nextHash = Text(data, "source_sha256");
                var nextReadingHash = Text(data, "reading_sha256");
                if (hash != "" && hash != nextHash) throw new InvalidOperationException("PDF 内容已变化，请重新搜索。");
                if (readingHash != "" && readingHash != nextReadingHash) throw new InvalidOperationException("译文已更新，请重新搜索。");
                hash = nextHash; readingHash = nextReadingHash;
                var origBatch = new JsonArray();
                foreach (var hit in data?["hits"]?.AsArray() ?? [])
                {
                    if (hit is null) continue;
                    int count = hit["rects"]?.AsArray().Count ?? 0;
                    if (rectangleCount + count > 5000) { limited = true; break; }
                    hits.Add(hit.DeepClone());
                    origBatch.Add(hit.DeepClone());
                    rectangleCount += count;
                }
                if (origBatch.Count > 0) originalPages.AppendSearchHits(origBatch);
                var transBatch = new JsonArray();
                foreach (var hit in data?["translation_hits"]?.AsArray() ?? [])
                {
                    if (hit is null) continue;
                    int count = hit["rects"]?.AsArray().Count ?? 0;
                    if (rectangleCount + count > 5000) { limited = true; break; }
                    hits.Add(hit.DeepClone());
                    transBatch.Add(hit.DeepClone());
                    rectangleCount += count;
                }
                if (transBatch.Count > 0) structuredReading.AppendSearchHits(transBatch);
                limited |= data?["truncated"]?.GetValue<bool>() ?? false;
                if (limited || hits.Count >= 2000) { limited = true; break; }
                if (data?["next_page"] is not JsonNode next) break;
                scanned = next.GetValue<int>();
            }
            hits.Sort((a, b) =>
            {
                int pageCmp = (a["page"]?.GetValue<int>() ?? 0).CompareTo(b["page"]?.GetValue<int>() ?? 0);
                if (pageCmp != 0) return pageCmp;
                return Flag(a, "in_translation").CompareTo(Flag(b, "in_translation"));
            });
            searchHitsList.AddRange(hits);
            lastSearchedQuery = query;
            for (int idx = 0; idx < searchHitsList.Count; idx++)
            {
                var hit = searchHitsList[idx];
                bool inTranslation = Flag(hit, "in_translation");
                int matchCount = hit["count"]?.GetValue<int>() ?? 1;
                var content = new StackPanel { Spacing = 4, Padding = new Thickness(6, 6, 6, 6) };
                content.Children.Add(new TextBlock
                {
                    Text = $"第 {(hit["page"]!.GetValue<int>() + 1)} 页 · {(inTranslation ? "译文" : "原文")}" + (matchCount > 1 ? $" · {matchCount} 处" : ""),
                    FontSize = 12, Foreground = Blue
                });
                content.Children.Add(new TextBlock { Text = Text(hit, "text"), FontSize = 12, TextWrapping = TextWrapping.Wrap, MaxLines = 3 });
                var item = new ListViewItem { Content = content, Tag = idx, HorizontalContentAlignment = HorizontalAlignment.Stretch };
                AutomationProperties.SetName(item, "搜索结果第 " + (hit["page"]!.GetValue<int>() + 1) + " 页");
                searchResultList.Items.Add(item);
            }
            if (searchHitsList.Count > 0)
            {
                currentSearchHitIndex = 0;
                RevealDocumentSearchHit(searchHitsList[0]);
                UpdateSearchCounter();
                if (limited) searchProgress.Text += "（部分命中）";
            }
            else
            {
                UpdateSearchCounter();
                searchProgress.Text = "未找到匹配文字";
            }
        }
        catch (OperationCanceledException) { }
        catch { if (generation != documentSearchGeneration || windowClosed) return; searchProgress.Text = "搜索失败，请重试"; throw; }
        finally { if (ReferenceEquals(documentSearchCancellation, cancellation)) documentSearchCancellation = null; }
    }
}
