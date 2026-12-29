using System.Text;
using System.Text.Json.Nodes;
using Microsoft.UI;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Documents;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;
using global::Windows.Foundation;

namespace PageBridge.Windows;

internal sealed partial class StructuredReadingPane
{
    private readonly record struct MathFragment(string Text, JsonNode? Math);
    private sealed record ScaledAttachment(FrameworkElement Element, double BaseWidth, double BaseHeight, bool IsScriptText, bool IsSup);

    private static readonly FontFamily BodyFontFamily = new("Segoe UI, DengXian, Microsoft YaHei");
    private static readonly FontFamily HeadingFontFamily = new("Segoe UI, Microsoft YaHei");

    // Tokens are supplied by the parser, never inferred from document prose.
    private static IEnumerable<MathFragment> MathFragments(string template, JsonArray spans)
    {
        int cursor = 0;
        while (cursor < template.Length)
        {
            int position = template.Length; string token = ""; JsonNode? selected = null;
            foreach (var span in spans)
            {
                string candidate = span?["token"]?.GetValue<string>() ?? "";
                if (candidate.Length == 0) continue;
                int found = template.IndexOf(candidate, cursor, StringComparison.Ordinal);
                if (found >= 0 && found < position) { position = found; token = candidate; selected = span; }
            }
            if (position > cursor) yield return new MathFragment(template[cursor..position], null);
            if (selected is null) yield break;
            yield return new MathFragment("", selected);
            cursor = position + token.Length;
        }
    }

    private static bool TryFormatUnicodeScript(string text, string script, out string formatted)
    {
        formatted = "";
        if (string.IsNullOrEmpty(text)) return false;
        var sb = new StringBuilder(text.Length);
        foreach (char ch in text)
        {
            char mapped = script == "sup"
                ? ch switch
                {
                    '0' => '⁰', '1' => '¹', '2' => '²', '3' => '³', '4' => '⁴',
                    '5' => '⁵', '6' => '⁶', '7' => '⁷', '8' => '⁸', '9' => '⁹',
                    '+' => '⁺', '-' => '⁻', '=' => '⁼', '(' => '⁽', ')' => '⁾', 'n' => 'ⁿ',
                    _ => '\0'
                }
                : ch switch
                {
                    '0' => '₀', '1' => '₁', '2' => '₂', '3' => '₃', '4' => '₄',
                    '5' => '₅', '6' => '₆', '7' => '₇', '8' => '₈', '9' => '₉',
                    '+' => '₊', '-' => '₋', '=' => '₌', '(' => '₍', ')' => '₎',
                    'a' => 'ₐ', 'e' => 'ₑ', 'o' => 'ₒ', 'x' => 'ₓ',
                    _ => '\0'
                };
            if (mapped == '\0') return false;
            sb.Append(mapped);
        }
        formatted = sb.ToString();
        return true;
    }

    private static bool TryFormatLinearSegmentsAsPlainText(JsonNode? math, out string plain)
    {
        plain = "";
        if (math?["segments"] is not JsonArray { Count: > 0 } segments) return false;
        var sb = new StringBuilder();
        foreach (var seg in segments)
        {
            string segText = Text(seg, "text");
            string script = Text(seg, "script");
            if (script is "" or "normal") sb.Append(segText);
            else if (TryFormatUnicodeScript(segText, script, out string mapped)) sb.Append(mapped);
            else return false;
        }
        plain = sb.ToString();
        return plain.Length > 0;
    }

    internal static string FormatBlockDisplayText(JsonNode block, string fallback)
    {
        var spans = block["inlineMath"] as JsonArray;
        string template = Text(block, "translatedTemplate");
        if (spans is not { Count: > 0 } || template.Length == 0) return fallback;
        var sb = new StringBuilder(template.Length);
        foreach (var fragment in MathFragments(template, spans))
        {
            if (fragment.Math is null) { sb.Append(fragment.Text); continue; }
            if (TryFormatLinearSegmentsAsPlainText(fragment.Math, out string plain)) { sb.Append(plain); continue; }
            if (fragment.Math["segments"] is JsonArray { Count: > 0 } segments)
            {
                foreach (var seg in segments)
                {
                    string segText = Text(seg, "text");
                    string script = Text(seg, "script");
                    if (script is "sub" or "sup" && TryFormatUnicodeScript(segText, script, out string mapped)) sb.Append(mapped);
                    else sb.Append(segText);
                }
                continue;
            }
            sb.Append('$').Append(Text(fragment.Math, "latex")).Append('$');
        }
        return sb.ToString();
    }

    // Each explicit paragraph has its own first line. Wrapped lines use the normal left edge.
    private static Paragraph AddParagraph(RichTextBlock rich)
    {
        var paragraph = new Paragraph { Margin = new Thickness(0) };
        rich.Blocks.Add(paragraph);
        return paragraph;
    }

    private static Paragraph AppendParagraphText(RichTextBlock rich, Paragraph paragraph, string text)
    {
        var lines = text.ReplaceLineEndings("\n").Split('\n');
        for (int i = 0; i < lines.Length; i++)
        {
            if (i > 0) paragraph = AddParagraph(rich);
            if (lines[i].Length > 0) paragraph.Inlines.Add(new Run { Text = lines[i] });
        }
        return paragraph;
    }

    private static double ReferenceFontSize(JsonNode block)
    {
        if (block["sourceFontSize"] is JsonValue value && value.TryGetValue<double>(out double sourceSize)
            && double.IsFinite(sourceSize) && sourceSize > 0)
            return sourceSize;
        return Text(block, "kind") == "heading" ? 18 : 12;
    }

    private static bool HasCjk(string text)
    {
        foreach (char ch in text)
        {
            if ((ch >= '\u3040' && ch <= '\u30FF') || (ch >= '\u3400' && ch <= '\u9FFF') || (ch >= '\uAC00' && ch <= '\uD7AF'))
                return true;
        }
        return false;
    }

    private static bool IsMostlyLatin(string text)
    {
        if (string.IsNullOrEmpty(text) || HasCjk(text)) return false;
        int latin = 0;
        foreach (char ch in text)
        {
            if ((ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z')) latin++;
        }
        return latin >= 8;
    }

    private static bool IsCaptionSourceType(string sourceType) =>
        sourceType is "figure_caption" or "figure_footnote" or "table_caption" or "table_footnote";

    private static double OpticalFontSize(JsonNode block, double reference, bool isCjk)
    {
        string kind = Text(block, "kind"), sourceType = Text(block, "sourceType");
        string sourceText = Text(block, "sourceText").Trim();
        if (isCjk && kind == "text" && sourceType != "table_cell" && !IsCaptionSourceType(sourceType)
            && reference > 8.5 && sourceText.Length >= 60 && IsMostlyLatin(sourceText))
        {
            double factor = Math.Max(0.96, 1.0 - 0.02 * (reference - 8.5));
            return Math.Max(5.0, reference * factor);
        }
        return reference;
    }

    private static (double Leading, double Gap)[] LeadingTiers(JsonNode block, bool isCjk)
    {
        string sourceType = Text(block, "sourceType");
        if (sourceType == "table_cell")
            return [(1.22, 0.0), (1.16, 0.0)];
        if (Text(block, "kind") == "heading")
            return [(1.28, 0.0), (1.18, 0.0)];
        if (isCjk)
        {
            double sourceRatio = block["sourceLineHeightRatio"] is JsonValue v && v.TryGetValue<double>(out double r) && double.IsFinite(r) ? r : 0.0;
            double tier1 = Math.Clamp(Math.Max(1.45, sourceRatio + 0.04), 1.45, 1.50);
            double gap1 = Text(block, "kind") == "list" || IsCaptionSourceType(sourceType) ? 0.14 : 0.20;
            return [(tier1, gap1), (1.34, 0.12), (1.20, 0.04)];
        }
        return [(1.30, 0.16), (1.20, 0.04)];
    }

    private static global::Windows.UI.Text.FontWeight ResolveFontWeight(JsonNode block, bool heading)
    {
        if (heading) return Microsoft.UI.Text.FontWeights.SemiBold;
        if (block["sourceBold"]?.GetValue<bool>() == true)
        {
            string sourceType = Text(block, "sourceType");
            if (sourceType == "table_cell") return Microsoft.UI.Text.FontWeights.SemiBold;
            if (IsCaptionSourceType(sourceType)) return Microsoft.UI.Text.FontWeights.Normal;
            string sourceText = Text(block, "sourceText").Trim();
            bool endsSentence = sourceText.Length > 0 && sourceText[^1] is '.' or '?' or '!' or '。' or '？' or '！';
            if (Text(block, "kind") == "text" && sourceText.Length is > 0 and < 48 && !sourceText.Contains('\n') && !endsSentence)
                return Microsoft.UI.Text.FontWeights.SemiBold;
        }
        return Microsoft.UI.Text.FontWeights.Normal;
    }

    private static (bool Fits, double Size) FitBestSize(FrameworkElement text, double width, double height, double initial, double minimum, Action<double> apply)
    {
        bool Fits(double size)
        {
            apply(size);
            text.Measure(new Size(width, double.PositiveInfinity));
            return text.DesiredSize.Height <= height + .01 && text.DesiredSize.Width <= width + .01;
        }
        if (Fits(initial)) return (true, initial);
        if (!Fits(minimum)) return (false, minimum);
        double low = minimum, high = initial;
        for (int i = 0; i < 6; i++)
        {
            double middle = (low + high) / 2;
            if (Fits(middle)) low = middle;
            else high = middle;
        }
        Fits(low);
        return (true, low);
    }

    private static bool FitAdaptive(FrameworkElement text, double width, double height, double initial, double minimum,
        IReadOnlyList<(double Leading, double Gap)> tiers, Action<double, double, double> apply)
    {
        // 1. Try every leading tier at full 100% font size before shrinking glyphs.
        foreach (var (leading, gap) in tiers)
        {
            apply(initial, leading, gap);
            text.Measure(new Size(width, double.PositiveInfinity));
            if (text.DesiredSize.Height <= height + .01 && text.DesiredSize.Width <= width + .01)
                return true;
        }

        // 2. Binary search balanced vs compact tiers and prefer balanced when glyph loss < 5%.
        var balancedTier = tiers.Count >= 2 ? tiers[^2] : tiers[0];
        var compactTier = tiers[^1];
        var pref = FitBestSize(text, width, height, initial, minimum, size => apply(size, balancedTier.Leading, balancedTier.Gap));
        var comp = FitBestSize(text, width, height, initial, minimum, size => apply(size, compactTier.Leading, compactTier.Gap));
        if (pref.Fits && (!comp.Fits || pref.Size >= comp.Size * 0.95))
        {
            apply(pref.Size, balancedTier.Leading, balancedTier.Gap);
            text.Measure(new Size(width, double.PositiveInfinity));
            return true;
        }
        if (comp.Fits)
        {
            apply(comp.Size, compactTier.Leading, compactTier.Gap);
            text.Measure(new Size(width, double.PositiveInfinity));
            return true;
        }
        apply(minimum, compactTier.Leading, 0);
        text.Measure(new Size(width, double.PositiveInfinity));
        return false;
    }

    private static (FrameworkElement Content, bool Overflow) TranslatedContent(JsonNode block, double width, double height,
        double pageWidth, double pageHeight, ImageSource source, global::Windows.UI.Color background, string? alignment)
    {
        bool heading = Text(block, "kind") == "heading";
        double reference = ReferenceFontSize(block);
        double indent = block["firstLineIndent"]?.GetValue<double>() ?? 0;
        var color = (background.R * .299 + background.G * .587 + background.B * .114) < 128 ? Colors.White : Colors.Black;
        color = ReadColor(block["foregroundColor"], color);
        var foreground = new SolidColorBrush(color);
        TextAlignment? textAlignment = alignment switch { "center" => TextAlignment.Center, "right" => TextAlignment.Right,
            "left" => TextAlignment.Left, _ => null };
        double minimum = Math.Max(5, Math.Min(Text(block, "sourceType") == "table_cell" ? 6.5 : 8, reference * 0.85));
        bool isCjk = HasCjk(Text(block, "translatedText"));
        double initial = Math.Max(minimum, OpticalFontSize(block, reference, isCjk));
        var weight = ResolveFontWeight(block, heading);
        var fontFamily = (heading || weight.Weight >= Microsoft.UI.Text.FontWeights.SemiBold.Weight)
            ? HeadingFontFamily
            : BodyFontFamily;
        var tiers = LeadingTiers(block, isCjk);
        var spans = block["inlineMath"] as JsonArray;
        string template = Text(block, "translatedTemplate");
        bool hasMath = spans is { Count: > 0 } && template.Length > 0;

        // Fast path: if all inline math resolves to pure Unicode runs (e.g. OD₆₀₀, 37°C, 10 μl, 10⁻³),
        // render cleanly as a single native TextBlock when there is no indent or multi-paragraph gap.
        string? purePlainText = null;
        if (!hasMath)
        {
            purePlainText = Text(block, "translatedText");
        }
        else
        {
            var sb = new StringBuilder(template.Length);
            bool allPlain = true;
            foreach (var fragment in MathFragments(template, spans!))
            {
                if (fragment.Math is null) { sb.Append(fragment.Text); continue; }
                if (TryFormatLinearSegmentsAsPlainText(fragment.Math, out string mapped)) sb.Append(mapped);
                else { allPlain = false; break; }
            }
            if (allPlain) purePlainText = sb.ToString();
        }

        bool hasMultiParagraph = purePlainText is not null && purePlainText.ReplaceLineEndings("\n").Contains('\n');
        if (purePlainText is not null && indent == 0 && !hasMultiParagraph)
        {
            var plain = new TextBlock
            {
                Text = purePlainText,
                TextWrapping = TextWrapping.Wrap,
                TextTrimming = TextTrimming.CharacterEllipsis,
                FontFamily = fontFamily,
                FontWeight = weight,
                Foreground = foreground,
                LineStackingStrategy = LineStackingStrategy.BlockLineHeight,
                IsHitTestVisible = false
            };
            if (textAlignment.HasValue) plain.TextAlignment = textAlignment.Value;
            bool fitsPlain = FitAdaptive(plain, width, height, initial, minimum, tiers, (size, leading, _) =>
            {
                plain.FontSize = size;
                plain.LineHeight = size * leading;
            });
            plain.Width = width; plain.Height = height;
            return (plain, !fitsPlain);
        }

        var rich = new RichTextBlock
        {
            TextWrapping = TextWrapping.Wrap,
            TextTrimming = TextTrimming.CharacterEllipsis,
            FontFamily = fontFamily,
            FontWeight = weight,
            Foreground = foreground,
            IsTextSelectionEnabled = false,
            IsHitTestVisible = false
        };
        if (textAlignment.HasValue) rich.TextAlignment = textAlignment.Value;
        var paragraph = AddParagraph(rich);
        var attachments = new List<ScaledAttachment>();
        IEnumerable<MathFragment> fragments = hasMath
            ? MathFragments(template, spans!)
            : [new MathFragment(Text(block, "translatedText"), null)];
        foreach (var fragment in fragments)
        {
            if (fragment.Math is null)
            {
                paragraph = AppendParagraphText(rich, paragraph, fragment.Text);
                continue;
            }
            if (fragment.Math["segments"] is JsonArray { Count: > 0 } segments)
            {
                foreach (var seg in segments)
                {
                    string segText = Text(seg, "text");
                    string script = Text(seg, "script");
                    if (script is "" or "normal")
                    {
                        if (segText.Length > 0) paragraph.Inlines.Add(new Run { Text = segText });
                    }
                    else if (TryFormatUnicodeScript(segText, script, out string mapped))
                    {
                        paragraph.Inlines.Add(new Run { Text = mapped });
                    }
                    else
                    {
                        // Non-Unicode script (e.g. K_D, V_{max}): compact vector TextBlock shifted on baseline.
                        bool isSup = script == "sup";
                        var scriptBlock = new TextBlock
                        {
                            Text = segText,
                            FontFamily = fontFamily,
                            FontWeight = weight,
                            Foreground = foreground,
                            FontSize = initial * 0.72,
                            LineHeight = initial * 0.80,
                            LineStackingStrategy = LineStackingStrategy.BlockLineHeight,
                            IsHitTestVisible = false
                        };
                        attachments.Add(new ScaledAttachment(scriptBlock, 0, 0, IsScriptText: true, IsSup: isSup));
                        paragraph.Inlines.Add(new InlineUIContainer { Child = scriptBlock });
                    }
                }
                continue;
            }

            // Tier 3 genuine 2D math: prefer cached 288-DPI backend crop over low-DPI page preview.
            string cropPath = Text(fragment.Math, "cropPath");
            double? cropW = fragment.Math["cropWidth"]?.GetValue<double>();
            double? cropH = fragment.Math["cropHeight"]?.GetValue<double>();
            if (cropPath.Length > 0 && cropW is > 0 && cropH is > 0 && File.Exists(cropPath))
            {
                var img = new Image
                {
                    Source = new BitmapImage(new Uri(cropPath)),
                    Stretch = Stretch.Uniform,
                    Width = cropW.Value,
                    Height = cropH.Value,
                    IsHitTestVisible = false
                };
                attachments.Add(new ScaledAttachment(img, cropW.Value, cropH.Value, IsScriptText: false, IsSup: false));
                paragraph.Inlines.Add(new InlineUIContainer { Child = img });
                continue;
            }

            if (fragment.Math["bbox"] is not JsonArray { Count: 4 } box)
            {
                paragraph.Inlines.Add(new Run { Text = "$" + Text(fragment.Math, "latex") + "$" });
                continue;
            }
            double left = Math.Max(0, box[0]!.GetValue<double>() - .6), top = Math.Max(0, box[1]!.GetValue<double>() - .4);
            double fallbackWidth = Math.Min(pageWidth, box[2]!.GetValue<double>() + .6) - left;
            double fallbackHeight = Math.Min(pageHeight, box[3]!.GetValue<double>() + .4) - top;
            if (fallbackWidth <= 0 || fallbackHeight <= 0)
            {
                paragraph.Inlines.Add(new Run { Text = "$" + Text(fragment.Math, "latex") + "$" });
                continue;
            }
            var canvas = new Canvas { Width = fallbackWidth, Height = fallbackHeight, Clip = new RectangleGeometry { Rect = new Rect(0, 0, fallbackWidth, fallbackHeight) } };
            var original = new Image { Width = pageWidth, Height = pageHeight, Source = source, Stretch = Stretch.Fill };
            Canvas.SetLeft(original, -left); Canvas.SetTop(original, -top); canvas.Children.Add(original);
            var picture = new Viewbox { Child = canvas, Stretch = Stretch.Uniform, Width = fallbackWidth, Height = fallbackHeight };
            attachments.Add(new ScaledAttachment(picture, fallbackWidth, fallbackHeight, IsScriptText: false, IsSup: false));
            paragraph.Inlines.Add(new InlineUIContainer { Child = picture });
        }

        bool isTextProse = Text(block, "kind") is "text" or "list";
        bool has2DCrops = attachments.Any(a => !a.IsScriptText);
        bool fits = FitAdaptive(rich, width, height, initial, minimum, tiers, (size, leading, paraGap) =>
        {
            rich.FontSize = size;
            rich.LineHeight = size * leading;
            rich.LineStackingStrategy = has2DCrops ? LineStackingStrategy.MaxHeight : LineStackingStrategy.BlockLineHeight;
            rich.TextIndent = indent * size / reference;
            int blockCount = rich.Blocks.Count;
            double gap = isTextProse && blockCount > 1 ? size * paraGap : 0;
            for (int i = 0; i < blockCount; i++)
            {
                if (rich.Blocks[i] is Paragraph p)
                    p.Margin = new Thickness(0, 0, 0, i + 1 < blockCount ? gap : 0);
            }
            foreach (var item in attachments)
            {
                if (item.IsScriptText && item.Element is TextBlock tb)
                {
                    tb.FontSize = size * 0.72;
                    tb.LineHeight = size * 0.80;
                    double shift = item.IsSup ? -size * 0.24 : size * 0.14;
                    tb.RenderTransform = new TranslateTransform { Y = shift };
                    tb.Margin = new Thickness(0, 0, 0, item.IsSup ? 0 : -size * 0.10);
                }
                else
                {
                    double scaledW = item.BaseWidth * size / reference;
                    double scaledH = item.BaseHeight * size / reference;
                    item.Element.Width = scaledW;
                    item.Element.Height = scaledH;
                    double descent = Math.Max(0, (scaledH - size * 0.72) * 0.5);
                    item.Element.Margin = new Thickness(0, 0, 0, -descent);
                    item.Element.RenderTransform = new TranslateTransform { Y = descent };
                }
            }
        });
        rich.Width = width; rich.Height = height;
        return (rich, !fits);
    }
}
