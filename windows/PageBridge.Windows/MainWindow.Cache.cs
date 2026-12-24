using System.Diagnostics;
using System.Text.Json.Nodes;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace PageBridge.Windows;

public sealed partial class MainWindow
{
    private static readonly (string Key, string Title, string Detail, string? Action)[] CacheRows =
    [
        ("currentReadings", "当前阅读稿", "文档库正在使用的已保存译稿。", null),
        ("readingHistory", "历史阅读稿", "追加或重译时留下的旧版本。", "移到回收站"),
        ("taskFiles", "任务临时文件", "解析和排版过程中写入的临时文件。", "清理"),
        ("pendingReadings", "未提交的阅读稿", "已生成、尚待保存到文档库的译稿所在目录。", null),
        ("searchIndex", "全文搜索缓存", "用于加快下次搜索的原文提取结果。", "清理"),
        ("pagePreviews", "页面预览缓存", "阅读时生成的页面和缩略图。", "清理"),
        ("minerU", "MinerU 本地组件", "首次安装需约 4 GB 空间。更新只下载有变化的模型文件。", null),
        ("minerUDownloads", "MinerU 下载缓存", "安装组件时缓存的依赖包和模型副本。", "清理")
    ];

    private CancellationTokenSource? minerUUpdateCancellation;
    private bool CacheCleanupAvailable => translationCancellation is null && !translationPreparing && exportCancellation is null && minerUUpdateCancellation is null;

    private async Task ShowCacheSettingsAsync()
    {
        string summary = "";
        JsonNode? latestUsage = null;
        while (!windowClosed)
        {
            string? requested = null;
            bool closed = false, refreshing = false;
            var panel = new StackPanel { Spacing = 10, Width = 480 };
            var rowsPanel = new StackPanel { Spacing = 10, Visibility = Visibility.Collapsed };
            var loadingRing = new ProgressRing { IsActive = true, Width = 26, Height = 26 };
            var loadingPanel = new StackPanel
            {
                Spacing = 10,
                HorizontalAlignment = HorizontalAlignment.Center,
                Margin = new Thickness(0, 56, 0, 56),
                Children =
                {
                    loadingRing,
                    new TextBlock { Text = "正在统计本地文件…", FontSize = 12, Opacity = 0.7 }
                }
            };
            var notice = new TextBlock { TextWrapping = TextWrapping.Wrap, FontSize = 12 };
            var dialog = new ContentDialog
            {
                XamlRoot = root.XamlRoot, Title = "组件与缓存",
                PrimaryButtonText = "刷新", CloseButtonText = "完成",
                IsPrimaryButtonEnabled = false,
                Content = new ScrollViewer { Content = panel, VerticalScrollBarVisibility = ScrollBarVisibility.Auto }
            };
            dialog.Resources["ContentDialogMaxWidth"] = 580d;
            var folder = new HyperlinkButton { Content = "打开存储目录", Padding = new Thickness(0) };
            folder.Click += async (_, _) => await OpenLocation(backend.DataRoot);
            panel.Children.Add(folder);
            panel.Children.Add(loadingPanel);
            panel.Children.Add(rowsPanel);
            panel.Children.Add(notice);

            void RenderRows(JsonNode? usage, string? errorMessage)
            {
                rowsPanel.Children.Clear();
                foreach (var item in CacheRows)
                {
                    JsonNode? size = usage?[item.Key];
                    long bytes = size?["bytes"]?.GetValue<long>() ?? 0;
                    string path = Text(size, "location");
                    var row = new Grid { ColumnSpacing = 12 };
                    row.ColumnDefinitions.Add(new() { Width = new GridLength(1, GridUnitType.Star) });
                    row.ColumnDefinitions.Add(new() { Width = GridLength.Auto });
                    row.ColumnDefinitions.Add(new() { Width = GridLength.Auto });
                    row.Children.Add(new StackPanel { Spacing = 3, Children =
                    {
                        new TextBlock { Text = item.Title, FontWeight = Microsoft.UI.Text.FontWeights.SemiBold },
                        new TextBlock { Text = item.Detail, TextWrapping = TextWrapping.Wrap, FontSize = 11, Opacity = 0.7 }
                    } });
                    var count = new TextBlock { Text = item.Key == "minerU" && size is null ? "未安装" : CacheSize(bytes), VerticalAlignment = VerticalAlignment.Center };
                    Grid.SetColumn(count, 1); row.Children.Add(count);
                    var controls = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
                    var reveal = new Button { Content = "查看", IsEnabled = !refreshing && path != "" };
                    Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(reveal, $"查看{item.Title}");
                    reveal.Click += async (_, _) => await OpenLocation(path);
                    controls.Children.Add(reveal);
                    if (item.Key == "minerU")
                    {
                        var update = new Button { Content = size is null ? "安装模型" : "更新模型", IsEnabled = !refreshing && CacheCleanupAvailable };
                        update.Click += (_, _) => { requested = item.Key; dialog.Hide(); };
                        controls.Children.Add(update);
                    }
                    else if (item.Action is { } action)
                    {
                        var clear = new Button { Content = action, IsEnabled = !refreshing && path != "" && CacheCleanupAvailable };
                        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(clear, $"{action}{item.Title}");
                        clear.Click += (_, _) =>
                        {
                            if (!CacheCleanupAvailable) { notice.Text = "当前任务结束后可清理缓存。"; return; }
                            requested = item.Key;
                            dialog.Hide();
                        };
                        controls.Children.Add(clear);
                    }
                    Grid.SetColumn(controls, 2); row.Children.Add(controls);
                    rowsPanel.Children.Add(row);
                }
                notice.Text = errorMessage ?? (summary != "" ? summary : CacheCleanupAvailable ? "" : "当前任务结束后可清理缓存。");
            }

            async Task RefreshUsageAsync()
            {
                if (refreshing || closed || windowClosed) return;
                refreshing = true;
                dialog.IsPrimaryButtonEnabled = false;
                if (latestUsage is null)
                {
                    loadingRing.IsActive = true;
                    loadingPanel.Visibility = Visibility.Visible;
                    rowsPanel.Visibility = Visibility.Collapsed;
                }
                else
                {
                    RenderRows(latestUsage, null);
                }
                string? errorMessage = null;
                try
                {
                    var fresh = await backend.CallAsync("cache_usage");
                    if (closed || windowClosed) return;
                    latestUsage = fresh;
                }
                catch (Exception error)
                {
                    if (closed || windowClosed) return;
                    errorMessage = error.Message;
                }
                finally
                {
                    refreshing = false;
                    if (!closed && !windowClosed)
                    {
                        loadingRing.IsActive = false;
                        loadingPanel.Visibility = Visibility.Collapsed;
                        rowsPanel.Visibility = Visibility.Visible;
                        RenderRows(latestUsage, errorMessage);
                        dialog.IsPrimaryButtonEnabled = true;
                    }
                }
            }

            if (latestUsage is not null)
            {
                loadingRing.IsActive = false;
                loadingPanel.Visibility = Visibility.Collapsed;
                rowsPanel.Visibility = Visibility.Visible;
                RenderRows(latestUsage, null);
            }

            dialog.Opened += async (_, _) => await RefreshUsageAsync();
            dialog.PrimaryButtonClick += async (_, args) => { args.Cancel = true; summary = ""; await RefreshUsageAsync(); };
            dialog.Closed += (_, _) => { closed = true; loadingRing.IsActive = false; };
            await ShowDialogAsync(dialog);
            if (requested is null) return;
            if (requested == "minerU")
            {
                if (CacheCleanupAvailable) { summary = await ShowMinerUUpdateAsync(); latestUsage = null; }
                continue;
            }
            var chosen = CacheRows.First(item => item.Key == requested);
            bool history = chosen.Key == "readingHistory";
            var confirm = new ContentDialog
            {
                XamlRoot = root.XamlRoot,
                Title = history ? "将历史阅读稿移到回收站？" : $"清理{chosen.Title}？",
                Content = history ? "历史版本可在回收站恢复。" : chosen.Detail + "清理后可按需重新生成。",
                PrimaryButtonText = chosen.Action,
                CloseButtonText = "取消",
                DefaultButton = ContentDialogButton.Close
            };
            if (await ShowDialogAsync(confirm) != ContentDialogResult.Primary || !CacheCleanupAvailable) continue;
            var cleanup = await backend.CallAsync("cache_clear", new JsonObject { ["category"] = requested });
            int removed = cleanup?["removed"]?.GetValue<int>() ?? 0, failed = cleanup?["failed"]?.GetValue<int>() ?? 0;
            summary = history ? $"已将 {removed} 项移到回收站。" : $"已清理 {removed} 项。";
            if (failed > 0) summary += $"{failed} 项未能处理。";
            latestUsage = null;

            async Task OpenLocation(string path)
            {
                try
                {
                    if (Directory.Exists(path)) Process.Start(new ProcessStartInfo(path) { UseShellExecute = true });
                    else await RevealPDFAsync(path);
                }
                catch (Exception error) { notice.Text = error.Message; }
            }
        }
    }

    private async Task<string> ShowMinerUUpdateAsync()
    {
        using var cancellation = new CancellationTokenSource();
        minerUUpdateCancellation = cancellation;
        var message = new TextBlock { Text = "正在检查已安装的模型…", TextWrapping = TextWrapping.Wrap };
        var dialog = new ContentDialog
        {
            XamlRoot = root.XamlRoot, Title = "更新 MinerU 模型", CloseButtonText = "取消更新",
            Content = new StackPanel { Spacing = 12, Children = { new ProgressBar { IsIndeterminate = true }, message } }
        };
        string summary = "";
        bool finished = false;
        dialog.Closing += (_, args) =>
        {
            if (finished) return;
            args.Cancel = true;
            cancellation.Cancel();
            message.Text = "正在取消更新…";
        };
        dialog.Opened += async (_, _) =>
        {
            try
            {
                var result = await backend.UpdateMinerUModelsAsync(evt => DispatchJobProgressAsync(() =>
                {
                    if (!cancellation.IsCancellationRequested && Text(evt, "message") is { Length: > 0 } note) message.Text = note;
                }), cancellation.Token);
                summary = Text(result, "message");
            }
            catch (OperationCanceledException) { summary = "已取消更新 MinerU 模型。"; }
            catch (Exception error) { summary = error.Message; }
            finally { finished = true; if (!windowClosed) dialog.Hide(); }
        };
        try { await ShowDialogAsync(dialog); }
        finally { minerUUpdateCancellation = null; }
        return summary;
    }

    private static string CacheSize(long bytes) => bytes switch
    {
        >= 1_000_000_000 => $"{bytes / 1_000_000_000d:0.0} GB",
        >= 1_000_000 => $"{bytes / 1_000_000d:0.0} MB",
        >= 1_000 => $"{bytes / 1_000d:0.0} KB",
        _ => $"{bytes} B"
    };
}
