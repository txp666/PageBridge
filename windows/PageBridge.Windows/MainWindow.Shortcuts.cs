using System.Diagnostics;
using System.Globalization;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;
using global::Windows.System;

namespace PageBridge.Windows;

public sealed partial class MainWindow
{
    private bool updatingReaderZoom;
    private int customZoomItemIndex = -1;

    private void InitializeShortcuts()
    {
        root.KeyboardAcceleratorPlacementMode = KeyboardAcceleratorPlacementMode.Hidden;
        AddShortcut(VirtualKey.O, VirtualKeyModifiers.Control, ImportAsync,
            () => translationCancellation is null && !translationPreparing);
        AddShortcut(VirtualKey.E, VirtualKeyModifiers.Control | VirtualKeyModifiers.Shift,
            () => ExportTranslationAsync("translated"), () => ReadingExportAvailable);
        AddShortcut((VirtualKey)188, VirtualKeyModifiers.Control, SettingsAsync);
        AddShortcut(VirtualKey.F, VirtualKeyModifiers.Control,
            () => { ShowDocumentSearch(); return Task.CompletedTask; }, () => selected is not null && settingsOverlay is null);
        AddShortcut(VirtualKey.F, VirtualKeyModifiers.Control | VirtualKeyModifiers.Shift,
            LibrarySearchAsync, () => settingsOverlay is null);
        bool DocumentSearchActive() => selected is not null && settingsOverlay is null && documentSearchBar.Visibility == Visibility.Visible && searchHitsList.Count > 0;
        AddShortcut(VirtualKey.F3, VirtualKeyModifiers.None, () => { StepDocumentSearchHit(1); return Task.CompletedTask; }, DocumentSearchActive);
        AddShortcut(VirtualKey.F3, VirtualKeyModifiers.Shift, () => { StepDocumentSearchHit(-1); return Task.CompletedTask; }, DocumentSearchActive);
        AddShortcut(VirtualKey.G, VirtualKeyModifiers.Control, () => { StepDocumentSearchHit(1); return Task.CompletedTask; }, DocumentSearchActive);
        AddShortcut(VirtualKey.G, VirtualKeyModifiers.Control | VirtualKeyModifiers.Shift, () => { StepDocumentSearchHit(-1); return Task.CompletedTask; }, DocumentSearchActive);
        AddShortcut(VirtualKey.D, VirtualKeyModifiers.Control | VirtualKeyModifiers.Shift,
            () => AddTermDialogAsync(originalPages.Selection?.Text.Trim() ?? "", ""), () => selected is not null && settingsOverlay is null);

        bool ReaderAvailable() => selected is not null && settingsOverlay is null;
        Task ZoomBy(double change) { SetReaderZoom(magnification + change); return Task.CompletedTask; }
        AddShortcut((VirtualKey)187, VirtualKeyModifiers.Control, () => ZoomBy(.25), ReaderAvailable);
        AddShortcut((VirtualKey)187, VirtualKeyModifiers.Control | VirtualKeyModifiers.Shift, () => ZoomBy(.25), ReaderAvailable);
        AddShortcut(VirtualKey.Add, VirtualKeyModifiers.Control, () => ZoomBy(.25), ReaderAvailable);
        AddShortcut((VirtualKey)189, VirtualKeyModifiers.Control, () => ZoomBy(-.25), ReaderAvailable);
        AddShortcut(VirtualKey.Subtract, VirtualKeyModifiers.Control, () => ZoomBy(-.25), ReaderAvailable);
        AddShortcut(VirtualKey.Number0, VirtualKeyModifiers.Control, () => { SetReaderZoom(1.0); return Task.CompletedTask; }, ReaderAvailable);
        AddShortcut(VirtualKey.NumberPad0, VirtualKeyModifiers.Control, () => { SetReaderZoom(1.0); return Task.CompletedTask; }, ReaderAvailable);

        // A focused text field keeps its own undo.
        bool AnnotationHistoryAvailable() => ReaderAvailable() && FocusManager.GetFocusedElement(root.XamlRoot) is not (TextBox or PasswordBox or RichEditBox);
        AddShortcut(VirtualKey.Z, VirtualKeyModifiers.Control, () => StepAnnotationsAsync(false), AnnotationHistoryAvailable);
        AddShortcut(VirtualKey.Y, VirtualKeyModifiers.Control, () => StepAnnotationsAsync(true), AnnotationHistoryAvailable);
        AddShortcut(VirtualKey.Z, VirtualKeyModifiers.Control | VirtualKeyModifiers.Shift, () => StepAnnotationsAsync(true), AnnotationHistoryAvailable);
    }

    private void AddShortcut(VirtualKey key, VirtualKeyModifiers modifiers, Func<Task> action, Func<bool>? available = null)
    {
        // Native accelerators match the complete modifier chord. Plain typing,
        // text selection shortcuts and editor Return/Escape remain with controls.
        var shortcut = new KeyboardAccelerator { Key = key, Modifiers = modifiers };
        shortcut.Invoked += async (_, args) =>
        {
            if (updateInstallPreparing) { args.Handled = true; return; }
            if (windowClosed || dialogs.CurrentCount == 0 || available?.Invoke() == false) return;
            args.Handled = true;
            await Attempt(action);
        };
        root.KeyboardAccelerators.Add(shortcut);
    }

    private void ZoomByWheel(int delta)
    {
        if (selected is null || settingsOverlay is not null || delta == 0) return;
        double next = Math.Round(magnification * Math.Pow(1.12, delta / 120.0), 2);
        if (Math.Abs(next - magnification) < 0.01) next = magnification + (delta > 0 ? 0.05 : -0.05);
        SetReaderZoom(next);
    }

    private void SetReaderZoom(double scale)
    {
        if (updatingReaderZoom || !double.IsFinite(scale)) return;
        scale = Math.Clamp(scale, .5, 3);
        if (Math.Abs(magnification - scale) < .001) return;
        updatingReaderZoom = true;
        try
        {
            magnification = scale;
            originalPages.SetZoom(scale); structuredReading.SetZoom(scale);
            SynchronizeReaders();
            if (Math.Abs(scale - 1) < .001 && zoom.SelectedItem?.ToString() == "适合宽度") return;
            string label = Math.Round(scale * 100).ToString(CultureInfo.InvariantCulture) + "%";
            int index = -1;
            for (int i = 0; i < zoom.Items.Count; i++)
                if (i != customZoomItemIndex && string.Equals(zoom.Items[i]?.ToString(), label, StringComparison.Ordinal)) { index = i; break; }
            if (index >= 0)
            {
                if (customZoomItemIndex >= 0 && customZoomItemIndex < zoom.Items.Count)
                {
                    zoom.Items.RemoveAt(customZoomItemIndex);
                    if (index > customZoomItemIndex) index--;
                    customZoomItemIndex = -1;
                }
                zoom.SelectedIndex = index;
            }
            else
            {
                if (customZoomItemIndex >= 0 && customZoomItemIndex < zoom.Items.Count)
                    zoom.Items[customZoomItemIndex] = label;
                else
                {
                    zoom.Items.Add(label);
                    customZoomItemIndex = zoom.Items.Count - 1;
                }
                zoom.SelectedIndex = customZoomItemIndex;
            }
        }
        finally { updatingReaderZoom = false; }
    }

    private static Task RevealPDFAsync(string path)
    {
        if (string.IsNullOrWhiteSpace(path) || !Path.IsPathFullyQualified(path) || !File.Exists(path))
            throw new InvalidOperationException("文件不存在，请确认文档仍在本机。");
        string fullPath = Path.GetFullPath(path);
        // Windows file paths cannot contain a quote. Reject one explicitly so
        // the Explorer command always receives exactly one existing file path.
        if (fullPath.Contains('"')) throw new InvalidOperationException("文件路径无效。");
        Process.Start(new ProcessStartInfo("explorer.exe")
        {
            Arguments = "/select,\"" + fullPath + "\"",
            UseShellExecute = true
        });
        return Task.CompletedTask;
    }
}
