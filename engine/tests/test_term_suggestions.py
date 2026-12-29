import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import term_suggestions as ts
import worker


class Events:
    def __init__(self):
        self.items = []

    def emit(self, kind, **fields):
        self.items.append(dict(type=kind, **fields))


class TermSuggestionTests(unittest.TestCase):
    def test_known_exclusion_happens_before_candidate_slicing_and_handles_plurals(self):
        # 220 distinct high-frequency acronyms; first 160 are already known.
        tokens = [f"TERM{i:03d}" for i in range(220)]
        text = "\n".join(f"The sample measured {tok} levels.\nRepeat {tok} assay.\nConfirm {tok} signal." for tok in tokens)
        text += "\nThe algorithm works. The algorithm scales. All algorithms converge.\n"
        known = tokens[:160] + ["algorithms"]
        found = ts.candidates(text, known=known, max_candidates=150)
        found_names = {phrase for phrase, _ in found}
        self.assertNotIn("TERM000", found_names)
        self.assertNotIn("TERM159", found_names)
        self.assertIn("TERM160", found_names)
        self.assertIn("TERM219", found_names)
        self.assertNotIn("algorithm", {p.lower() for p in found_names})
        self.assertGreaterEqual(len(found), 60)

    def test_parse_terms_strips_think_block_and_salvages_truncated_json(self):
        doc = "COP2 isolate and PAO1 reference strain show biofilm formation and transcriptional profile."
        with_think = '<think>Check [1] and [2] first.</think>\n[{"source": "COP2", "target": null}, {"source": "biofilm", "target": "生物膜"}]'
        parsed = ts.parse_terms(with_think, doc, [], 60)
        self.assertEqual([t["source"] for t in parsed], ["COP2", "biofilm"])

        truncated = '[{"source": "COP2", "target": null}, {"source": "PAO1", "target": null}, {"source": "biofi'
        salvaged = ts.parse_terms(truncated, doc, [], 60)
        self.assertEqual([t["source"] for t in salvaged], ["COP2", "PAO1"])

        with self.assertRaises(ts.SuggestionError):
            ts.parse_terms("<think>unfinished reasoning without end tag", doc, [], 60)

    def test_worker_parse_request_accepts_limit_up_to_200(self):
        base = {
            "protocolVersion": 1,
            "jobId": "job-1",
            "attemptId": "att-1",
            "action": "suggest_terms",
            "inputPath": str(Path(__file__).resolve().with_name("sample.pdf")),
            "service": {"kind": "ollama", "baseURL": "http://127.0.0.1:11434", "model": "qwen3"},
        }
        req_default = worker.parse_request(json.dumps(base))
        self.assertEqual(req_default["limit"], 60)
        req_200 = worker.parse_request(json.dumps({**base, "limit": 200}))
        self.assertEqual(req_200["limit"], 200)
        with self.assertRaises(worker.WorkerError):
            worker.parse_request(json.dumps({**base, "limit": 0}))
        with self.assertRaises(worker.WorkerError):
            worker.parse_request(json.dumps({**base, "limit": 201}))

    def test_suggest_batches_high_limit_and_retains_first_batch_if_second_fails(self):
        tokens = [f"GENE{i:03d}" for i in range(260)]
        doc_text = "\n".join(f"{tok} {tok} {tok}." for tok in tokens)
        with tempfile.TemporaryDirectory() as folder:
            reading_path = Path(folder) / "reading.json"
            reading_path.write_text(json.dumps({"pages": [{"blocks": [{"sourceText": doc_text}]}]}), encoding="utf-8")
            calls = []

            async def fake_request(client, service, limiter, payload):
                calls.append(payload)
                if len(calls) == 1:
                    return json.dumps([{"source": f"GENE{i:03d}", "target": f"基因{i}"} for i in range(100)])
                return json.dumps([{"source": f"GENE{i:03d}", "target": f"基因{i}"} for i in range(200, 260)])

            events = Events()
            request = {
                "inputPath": str(Path(folder) / "dummy.pdf"),
                "readingPath": str(reading_path),
                "sourceLanguage": "en",
                "targetLanguage": "zh",
                "limit": 150,
                "service": {"kind": "ollama", "provider": "ollama", "baseURL": "http://127.0.0.1:11434/v1",
                            "model": "qwen3", "apiKey": "ollama-local", "timeoutSeconds": 60, "concurrency": 1,
                            "reasoningEffort": "auto", "proxyMode": "direct", "proxyURL": ""},
            }
            with patch.object(ts, "_request_batch", side_effect=fake_request):
                asyncio.run(ts.suggest(request, events))
            self.assertEqual(len(calls), 2)
            result = [e for e in events.items if e["type"] == "result"][-1]
            self.assertEqual(len(result["terms"]), 150)

            # Second batch failure still preserves batch 1 results.
            calls.clear()
            events2 = Events()

            async def partial_fail(client, service, limiter, payload):
                calls.append(payload)
                if len(calls) == 1:
                    return json.dumps([{"source": f"GENE{i:03d}", "target": f"基因{i}"} for i in range(80)])
                raise ts.SuggestionError("timeout")

            with patch.object(ts, "_request_batch", side_effect=partial_fail):
                asyncio.run(ts.suggest(request, events2))
            result2 = [e for e in events2.items if e["type"] == "result"][-1]
            self.assertEqual(len(result2["terms"]), 80)
            self.assertIn("第 2 批提取未完成", result2["message"])

    def test_parse_terms_handles_inner_braces_truncation_plural_dedup_and_non_leading_think(self):
        doc = "The V_{max} parameter, Control System, Control Systems, and <think> tag appear here."
        truncated = '[{"source": "V_{max}", "target": null}, {"source": "Control System", "target": "控制系统"}, {"source": "Control Systems", "target": "控制系统"}, {"source": "trun'
        salvaged = ts.parse_terms(truncated, doc, [], 60)
        self.assertEqual([t["source"] for t in salvaged], ["V_{max}", "Control System"])

        non_leading = '[{"source": "<think>", "target": null}, {"source": "V_{max}", "target": null}]'
        parsed = ts.parse_terms(non_leading, doc, [], 60)
        self.assertEqual([t["source"] for t in parsed], ["<think>", "V_{max}"])

    def test_cjk_sparse_latin_runs_second_batch_for_high_limit(self):
        cjk_terms = [f"第{i:03d}号生物膜通路" for i in range(160)]
        doc_text = "。".join(f"实验检测到{term}显著上调并伴随代谢重编程" for term in cjk_terms) * 2
        self.assertGreater(len(doc_text), ts.SAMPLE)
        with tempfile.TemporaryDirectory() as folder:
            reading_path = Path(folder) / "reading.json"
            reading_path.write_text(json.dumps({"pages": [{"blocks": [{"sourceText": doc_text}]}]}), encoding="utf-8")
            calls = []

            async def fake_request(client, service, limiter, payload):
                calls.append(payload)
                if len(calls) == 1:
                    return json.dumps([{"source": cjk_terms[i], "target": f"Pathway {i}"} for i in range(90)], ensure_ascii=False)
                return json.dumps([{"source": cjk_terms[i], "target": f"Pathway {i}"} for i in range(90, 150)], ensure_ascii=False)

            events = Events()
            request = {
                "inputPath": str(Path(folder) / "cjk.pdf"),
                "readingPath": str(reading_path),
                "sourceLanguage": "zh",
                "targetLanguage": "en",
                "limit": 150,
                "service": {"kind": "ollama", "provider": "ollama", "baseURL": "http://127.0.0.1:11434/v1",
                            "model": "qwen3", "apiKey": "ollama-local", "timeoutSeconds": 60, "concurrency": 1,
                            "reasoningEffort": "auto", "proxyMode": "direct", "proxyURL": ""},
            }
            with patch.object(ts, "_request_batch", side_effect=fake_request):
                asyncio.run(ts.suggest(request, events))
            self.assertEqual(len(calls), 2)
            self.assertIn("Already selected terms", calls[1]["messages"][1]["content"])
            result = [e for e in events.items if e["type"] == "result"][-1]
            self.assertEqual(len(result["terms"]), 150)


if __name__ == "__main__":
    unittest.main()
