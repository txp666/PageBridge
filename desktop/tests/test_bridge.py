"""Cross-request identity, freshness, framing and locking of the bridge protocol."""
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bridge
import pymupdf
from pagebridge.core import DocumentStore


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.data = self.root / "文档库"
        self.source = self.root / "公开测试.pdf"
        with pymupdf.open() as pdf:
            for index in range(2):
                pdf.new_page().insert_text((50, 50), f"Public synthetic page {index + 1}")
            pdf.save(self.source)
        self.process = None

    def tearDown(self):
        if self.process is not None:
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait(timeout=10)
            for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
                stream.close()
        self.temporary.cleanup()

    def envelope(self, action, **values):
        return dict(action=action, protocolVersion=1, requestId=str(uuid.uuid4()),
                    dataRoot=str(self.data), **values)

    def start(self):
        self.process = subprocess.Popen([sys.executable, "-B", "-u", bridge.__file__],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.responses = queue.Queue()

        def collect():
            while line := self.process.stdout.readline(1_048_577):
                self.responses.put(line)

        self.reader = threading.Thread(target=collect, daemon=True)
        self.reader.start()
        self.assertEqual(self.send(self.envelope("serve"))["result"], {"mode": "serve"})
        return self.process.pid

    def once(self, action, **values):
        request = dict(action=action, dataRoot=str(self.data), **values)
        result = subprocess.run([sys.executable, "-B", "-u", bridge.__file__], capture_output=True, timeout=20,
                                input=(json.dumps(request, ensure_ascii=False) + "\n").encode())
        self.assertEqual(result.stderr, b"")
        return json.loads(result.stdout)

    def send(self, request):
        self.process.stdin.write((json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8"))
        self.process.stdin.flush()
        raw = self.responses.get(timeout=20)
        response = json.loads(raw)
        self.assertEqual(response["requestId"], request["requestId"])
        self.assertEqual(response["protocolVersion"], 1)
        self.assertNotIn(b"fixture-private-key", raw)
        return response

    def test_reuses_process_and_observes_external_library_changes(self):
        pid = self.start()
        doc = self.send(self.envelope("import", path=str(self.source)))["result"]
        self.send(self.envelope("reading", document_id=doc["id"], page=2))
        self.assertTrue(self.once("rename", document_id=doc["id"], name="外部更新.pdf")["ok"])
        [latest] = self.send(self.envelope("list"))["result"]
        self.assertEqual(latest["current_page"], 2)
        self.assertEqual(latest["name"], "外部更新.pdf")
        self.assertEqual(self.process.pid, pid)
        self.assertIsNone(self.process.poll())
        self.process.stdin.close()
        self.assertEqual(self.process.wait(timeout=10), 0)
        self.assertEqual(self.process.stderr.read(), b"")

    def test_application_errors_do_not_poison_next_request(self):
        self.start()
        doc = self.send(self.envelope("import", path=str(self.source)))["result"]
        self.assertFalse(self.send(self.envelope("render", document_id=doc["id"], page=99))["ok"])
        listed = self.send(self.envelope("list"))["result"]
        self.assertEqual([item["id"] for item in listed], [doc["id"]])

    def test_session_rejects_other_roots_and_nonlocal_actions_without_secret_echo(self):
        self.start()
        foreign = self.envelope("create_folder", name="should not exist")
        foreign["dataRoot"] = str(self.root / "other")
        self.assertFalse(self.send(foreign)["ok"])
        self.assertFalse((self.root / "other").exists())
        for action in ("probe", "list_models", "assistant_ask", "literature_search", "literature_open",
                       "translate", "export_reading", "suggest_terms", "update_mineru_models", "serve"):
            self.assertFalse(self.send(self.envelope(action, apiKey="fixture-private-key"))["ok"])
        self.assertEqual(self.send(self.envelope("list"))["result"], [])

    def test_local_session_handles_service_profiles_and_cache_without_secret_echo(self):
        pid = self.start()
        preset = self.send(self.envelope("new_profile", provider="custom"))["result"]
        self.assertEqual(preset["provider"], "custom")
        self.assertFalse(self.send(self.envelope("save_profile", apiKey="fixture-private-key"))["ok"])
        self.assertEqual(self.send(self.envelope("profiles"))["result"]["profiles"], [])
        usage = self.send(self.envelope("cache_usage"))["result"]
        self.assertIsInstance(usage, dict)
        self.assertEqual(self.send(self.envelope("cache_clear", category="pagePreviews"))["result"],
                         {"removed": 0, "failed": 0})
        if os.name != "nt" or os.environ.get("PAGEBRIDGE_TEST_WINDOWS_CREDENTIALS") == "1":
            preset["model"] = "fixture-model"
            preset["baseURL"] = "https://tokenhub.tencentmaas.com/v1"
            saved = self.send(self.envelope("save_profile", profile=preset, apiKey="fixture-private-key"))
            self.assertTrue(saved["ok"])
            self.assertNotIn("apiKey", saved["result"])
            self.assertTrue(self.send(self.envelope("set_active", service_id=preset["id"]))["ok"])
            listed = self.send(self.envelope("profiles"))["result"]
            self.assertEqual(listed["active_id"], preset["id"])
            self.assertEqual([item["id"] for item in listed["profiles"]], [preset["id"]])
            self.assertEqual(listed["saved_key_ids"], [preset["id"]])
            # Issue #41 regression: renaming a saved profile without sending apiKey preserves the stored key.
            renamed = dict(saved["result"], name="Hy-MT3-Pro", model="hy-mt2-pro")
            resaved = self.send(self.envelope("save_profile", profile=renamed))
            self.assertTrue(resaved["ok"])
            self.assertEqual(resaved["result"]["name"], "Hy-MT3-Pro")
            listed_after = self.send(self.envelope("profiles"))["result"]
            self.assertEqual(listed_after["saved_key_ids"], [preset["id"]])
            # Changing destination without apiKey clears the old key and removes it from saved_key_ids.
            moved = dict(resaved["result"], baseURL="https://another.example.com/v1")
            self.assertTrue(self.send(self.envelope("save_profile", profile=moved))["ok"])
            self.assertEqual(self.send(self.envelope("profiles"))["result"]["saved_key_ids"], [])
            self.assertTrue(self.send(self.envelope("delete_profile", service_id=preset["id"]))["ok"])
            self.assertEqual(self.send(self.envelope("profiles"))["result"]["profiles"], [])
        self.assertEqual(self.process.pid, pid)
        self.assertIsNone(self.process.poll())

    def test_cache_usage_releases_library_lock_before_scanning_storage(self):
        locked = []

        @contextmanager
        def lock(_):
            locked.append(True)
            try:
                yield
            finally:
                locked.pop()

        def usage_for(root, documents):
            self.assertEqual(locked, [])
            self.assertEqual(root, self.data)
            self.assertEqual(documents, [])
            return {"pagePreviews": {"bytes": 0, "count": 0, "location": str(self.data / "preview-cache")}}

        with patch.object(bridge, "library_lock", lock), patch.object(bridge.cache_storage, "usage_for", usage_for):
            result = bridge.dispatch(dict(action="cache_usage"), self.data)
        self.assertIn("pagePreviews", result)

    def test_network_request_reuses_saved_key_with_trailing_slash_on_base_url(self):
        if os.name == "nt" and os.environ.get("PAGEBRIDGE_TEST_WINDOWS_CREDENTIALS") != "1":
            self.skipTest("Avoid mutating real Windows Credential Manager unless explicitly enabled")
        profile = bridge.new_profile("custom")
        profile["name"] = "Hy-MT3-Pro"
        profile["baseURL"] = "https://tokenhub.tencentmaas.com/v1"
        profile["model"] = "hy-mt2-pro"
        bridge.dispatch(dict(action="save_profile", profile=profile, apiKey="fixture-saved-key"), self.data)
        try:
            with patch.object(bridge, "probe_service", return_value="文档已就绪。") as probe:
                draft = dict(profile, name="Hy-MT3-Renamed", baseURL="https://tokenhub.tencentmaas.com/v1/")
                result = bridge.network_request(dict(action="probe", profile=draft), self.data)
                self.assertEqual(result, "文档已就绪。")
                self.assertEqual(probe.call_args.args[1], "fixture-saved-key")
        finally:
            bridge.dispatch(dict(action="delete_profile", service_id=profile["id"]), self.data)

    def test_windows_client_local_actions_match_bridge(self):
        client_path = Path(__file__).resolve().parents[2] / "windows/PageBridge.Windows/BackendClient.cs"
        source = client_path.read_text(encoding="utf-8")
        match = re.search(r"LocalActions\s*=\s*new\(StringComparer\.Ordinal\)\s*\{([^}]*)\}", source, re.S)
        self.assertIsNotNone(match)
        client_actions = set(re.findall(r'"([^"]+)"', match.group(1)))
        self.assertEqual(client_actions, bridge.LOCAL_ACTIONS)

    def test_invalid_or_overlong_frame_ends_session_before_following_write(self):
        for invalid in (b'{"bad":"\xff"}\n', b"x" * (bridge.MAX_REQUEST_BYTES + 1) + b"\n", b'[]\n'):
            with self.subTest(frame=invalid[:12]):
                handshake = self.envelope("serve")
                after = self.envelope("create_folder", name="must not run")
                payload = json.dumps(handshake).encode() + b"\n" + invalid + json.dumps(after).encode() + b"\n"
                result = subprocess.run([sys.executable, "-B", "-u", bridge.__file__], input=payload,
                                        capture_output=True, timeout=20)
                replies = [json.loads(line) for line in result.stdout.splitlines()]
                self.assertEqual(result.returncode, 1)
                self.assertEqual(len(replies), 2)
                self.assertIsNone(replies[-1]["requestId"])
                self.assertFalse(replies[-1]["ok"])
                self.assertEqual(result.stderr, b"")
        state = self.data / "desktop-library.json"
        self.assertFalse(state.exists())

    def test_truncated_frame_does_not_execute_a_complete_json_without_newline(self):
        payload = (json.dumps(self.envelope("serve")) + "\n" +
                   json.dumps(self.envelope("create_folder", name="must not run"))).encode()
        result = subprocess.run([sys.executable, "-B", "-u", bridge.__file__], input=payload,
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 1)
        self.assertFalse((self.data / "desktop-library.json").exists())

    def test_response_bound_is_checked_before_any_bytes_are_written(self):
        output = io.BytesIO()
        with patch.object(bridge, "PROTOCOL_FD", None), patch.object(sys, "stdout", type("Out", (), {"buffer": output})()):
            with self.assertRaises(bridge.AppError):
                bridge.emit({"ok": True, "result": "x" * bridge.MAX_RESPONSE_BYTES})
        self.assertEqual(output.getvalue(), b"")

    def test_provider_network_request_holds_no_library_lock(self):
        locked = []

        @contextmanager
        def lock(_):
            locked.append(True)
            try:
                yield
            finally:
                locked.pop()

        class Services:
            def __init__(self, _):
                self.unused = None

        def probe(profile, key):
            self.assertEqual(locked, [])
            self.assertEqual(key, "fixture-private-key")
            return {"connected": True}

        with patch.object(bridge, "library_lock", lock), patch.object(bridge, "ServiceStore", Services), patch.object(bridge, "probe_service", probe):
            self.assertEqual(bridge.dispatch(dict(action="probe", profile={"id": "fixture"},
                                                  apiKey="fixture-private-key"), self.data), {"connected": True})

    def test_reading_export_never_writes_into_the_library(self):
        # The worker only refuses its own original; another document's copy is library data too.
        store = DocumentStore(self.data)
        doc = store.import_pdf(self.source)
        other = self.root / "other.pdf"
        with pymupdf.open() as pdf:
            pdf.new_page()
            pdf.save(other)
        target = store.import_pdf(other)["input_path"]
        events = []
        with patch.object(bridge, "emit", events.append), patch.object(bridge, "WorkerTask", side_effect=AssertionError("worker started")):
            bridge.dispatch(dict(action="export_reading", document_id=doc["id"], kind="translated", destination=target), self.data)
        self.assertEqual([event["type"] for event in events], ["error"])
        self.assertIn("工作目录之外", events[0]["message"])

    def test_short_lived_list_keeps_active_attempt(self):
        store = DocumentStore(self.data)
        doc = store.import_pdf(self.source)
        store.new_attempt(doc["id"])
        self.assertEqual(self.once("list")["result"][0]["status"], "running")
        self.assertEqual(self.once("recover")["result"][0]["status"], "interrupted")

    def test_protocol_buffer_reads_chunked_large_frame_and_rejects_over_limit(self):
        payload = json.dumps({"action": "list", "padding": "a" * 120_000}).encode("utf-8") + b"\n"
        offset = 0

        def chunked_read(count):
            nonlocal offset
            end = min(len(payload), offset + min(count, 1024))
            chunk = payload[offset:end]
            offset = end
            return chunk

        buf = bridge.ProtocolBuffer(chunked_read)
        line = buf.read_line(limit=bridge.MAX_REQUEST_BYTES, require_newline=True)
        self.assertEqual(json.loads(line)["padding"], "a" * 120_000)
        self.assertEqual(buf.read_line(limit=bridge.MAX_REQUEST_BYTES, require_newline=True), b"")

        over_chunks = iter([b"x" * 50, b"x" * 50, b"\n"])
        over = bridge.ProtocolBuffer(lambda _count: next(over_chunks, b""))
        with self.assertRaises(bridge.AppError):
            over.read_line(limit=64, require_newline=True)

        missing_chunks = iter([b'{"ok":true}'])
        missing_nl = bridge.ProtocolBuffer(lambda _count: next(missing_chunks, b""))
        with self.assertRaises(bridge.AppError):
            missing_nl.read_line(limit=128, require_newline=True)

    def test_trim_glossary_cuts_at_line_boundary(self):
        text = "alpha\t阿尔法\nbeta\t贝塔\ngamma\t伽马"
        trimmed = bridge._trim_glossary(text, limit=len("alpha\t阿尔法\nbeta\t贝塔") + 2)
        self.assertEqual(trimmed, "alpha\t阿尔法\nbeta\t贝塔")
        self.assertEqual(bridge._trim_glossary("single-long-entry", limit=6), "")

    def test_suggest_terms_forwards_valid_limit_and_rejects_out_of_range(self):
        from pagebridge.services import ServiceStore, new_profile
        store = DocumentStore(self.data)
        doc = store.import_pdf(self.source)
        profile = new_profile("ollama")
        profile["model"] = "qwen3"
        ServiceStore(self.data).save(profile, "")
        captured = {}

        class FakeTask:
            cancelled = False
            error = None
            result = {"terms": [], "message": "ok"}
            running = False

            def join(self, timeout=None):
                return None

        def fake_start(envelope, events):
            captured["envelope"] = envelope
            return FakeTask()

        events = []
        with patch.object(bridge, "emit", events.append), patch.object(bridge, "start_task", side_effect=fake_start):
            bridge.dispatch(dict(action="suggest_terms", document_id=doc["id"], limit=150), self.data)
        self.assertEqual(captured["envelope"]["limit"], 150)

        events.clear()
        with patch.object(bridge, "emit", events.append), patch.object(bridge, "start_task", side_effect=AssertionError("should reject")):
            bridge.dispatch(dict(action="suggest_terms", document_id=doc["id"], limit=201), self.data)
        self.assertEqual(events[-1]["type"], "error")
        self.assertIn("术语数量上限无效", events[-1]["message"])

    @unittest.skipIf(os.name == "nt", "Mac-specific protection")
    def test_existing_mac_library_is_rejected_without_reading(self):
        self.data = Path.home() / "Library/Application Support/PageBridge"
        response = self.once("list")
        self.assertFalse(response["ok"])
        self.assertIn("Mac", response["error"])


if __name__ == "__main__":
    unittest.main()
