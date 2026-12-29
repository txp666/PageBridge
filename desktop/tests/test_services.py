import os
from pathlib import Path
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pagebridge.core import AppError
from pagebridge.services import (
    CredentialVault,
    ServiceStore,
    list_models,
    new_profile,
    probe_service,
    same_credential_destination,
    validate_profile,
    worker_service,
)


class MemoryVault:
    """Test dependency, never selected by the production Windows application."""
    persistent = False
    storage_description = "test memory"

    def __init__(self):
        self.values = {}

    def get(self, identifier):
        return self.values.get(identifier, "")

    def set(self, identifier, secret):
        if secret:
            self.values[identifier] = secret
        else:
            self.delete(identifier)

    def delete(self, identifier):
        self.values.pop(identifier, None)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = ServiceStore(Path(self.temp.name), vault=MemoryVault())
        self.ids = []

    def tearDown(self):
        for identifier in self.ids:
            self.store.vault.delete(identifier)
        self.temp.cleanup()

    def profile(self, provider="custom"):
        profile = new_profile(provider)
        profile["model"] = "test-model"
        self.ids.append(profile["id"])
        return profile

    def test_secret_only_in_vault_and_stdin_service(self):
        profile = self.profile()
        profile["apiKey"] = "must-not-persist"
        self.store.save(profile, "fake-test-secret")
        raw = self.store.path.read_text()
        self.assertNotIn("fake-test-secret", raw)
        self.assertNotIn("apiKey", raw)
        self.assertNotIn("must-not-persist", raw)
        self.assertEqual(self.store.key(profile["id"]), "fake-test-secret")
        self.assertEqual(worker_service(self.store.get(profile["id"]), self.store.key(profile["id"]))["apiKey"], "fake-test-secret")

    def test_destination_change_clears_old_secret(self):
        profile = self.profile()
        self.store.save(profile, "test-secret")
        profile["baseURL"] = "https://another.example.com/v1"
        self.store.save(profile)
        self.assertEqual(self.store.key(profile["id"]), "")

    def test_same_destination_keeps_secret_and_failed_save_rolls_back(self):
        profile = self.profile()
        self.store.save(profile, "old-secret")
        self.assertEqual(self.store.saved_key_ids(), [profile["id"]])
        profile["name"] = "Renamed Profile"
        profile["model"] = "different-model"
        profile["baseURL"] = profile["baseURL"] + "/"
        self.store.save(profile)
        self.assertEqual(self.store.key(profile["id"]), "old-secret")
        self.assertEqual(self.store.saved_key_ids(), [profile["id"]])
        with patch("pagebridge.services.atomic_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.store.save(profile, "new-secret")
        self.assertEqual(self.store.key(profile["id"]), "old-secret")

    def test_same_credential_destination_normalization_and_saved_key_ids(self):
        base = self.profile("custom")
        base["baseURL"] = "https://tokenhub.tencentmaas.com/v1"
        renamed = dict(base, name="Hy-MT3-Pro", model="hy-mt2-pro", baseURL=" https://tokenhub.tencentmaas.com/v1/ ")
        self.assertTrue(same_credential_destination(base, renamed))
        self.assertFalse(same_credential_destination(base, dict(base, baseURL="https://other.example.com/v1")))
        self.assertFalse(same_credential_destination(base, dict(base, provider="openAI")))
        ollama = self.profile("ollama")
        self.store.save(base, "secret-key")
        self.store.save(ollama, "")
        self.assertEqual(self.store.saved_key_ids(), [base["id"]])
        self.store.save(dict(base, baseURL="https://other.example.com/v1"))
        self.assertEqual(self.store.saved_key_ids(), [])

    def test_remote_http_and_embedded_credentials_rejected(self):
        profile = self.profile()
        for url in ["http://192.168.1.2/v1", "https://user:secret@example.com/v1", "https://example.com/v1?api_key=bad", "https://example.com/v1/chat/completions"]:
            profile["baseURL"] = url
            with self.assertRaises(AppError):
                validate_profile(profile)

    def test_provider_endpoint_and_ollama_loopback_only(self):
        profile = self.profile("deepSeek")
        profile["baseURL"] = "https://arbitrary.example.com"
        with self.assertRaises(AppError):
            validate_profile(profile)
        profile = self.profile("ollama")
        profile["baseURL"] = "https://remote.example.com"
        with self.assertRaises(AppError):
            validate_profile(profile)

    def test_proxy_settings_round_trip_and_reach_worker(self):
        profile = self.profile()
        profile.pop("proxyMode")
        profile.pop("proxyURL")
        self.assertEqual(validate_profile(profile)["proxyMode"], "system")
        profile.update(proxyMode="manual", proxyURL=" http://127.0.0.1:7890/ ")
        self.store.save(profile, "fixture")
        saved = ServiceStore(self.store.root, vault=self.store.vault).get(profile["id"])
        service = worker_service(saved, "fixture")
        self.assertEqual((service["proxyMode"], service["proxyURL"]), ("manual", "http://127.0.0.1:7890"))
        for invalid in ("http://127.0.0.1", "http://user:password@127.0.0.1:7890", "http://127.0.0.1:7890/path"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(AppError, "代理地址"):
                validate_profile(profile | {"proxyURL": invalid}, require_model=False)
        self.assertEqual(validate_profile(profile | {"proxyMode": "direct"})["proxyURL"], "")
        self.assertEqual(validate_profile(profile | {"baseURL": "http://127.0.0.1:11434/v1"})["proxyURL"], "")

    def test_model_list_and_truncation_validation(self):
        profile = self.profile()
        with patch("pagebridge.services._request", return_value={"data": [{"id": "b"}, {"id": "a"}, {"id": "b"}]}):
            self.assertEqual(list_models(profile), ["a", "b"])
        openai_profile = self.profile("openAI")
        with patch("pagebridge.services._request", return_value={"data": [
            {"id": "gpt-6.3-astra"}, {"id": "gpt-6-luna"}, {"id": "whisper-1"},
            {"id": "text-embedding-3-small"}, {"id": "sora-2"}, {"id": "gpt-image-1"},
            {"id": "no-text", "output_modalities": ["image"]},
        ]}):
            self.assertEqual(list_models(openai_profile), ["gpt-6-luna", "gpt-6.3-astra"])
        with patch("pagebridge.services._request", return_value={"choices": [{"finish_reason": "length", "message": {"content": "partial"}}]}):
            with self.assertRaises(AppError):
                probe_service(profile)

    def test_openai_probe_uses_supported_reasoning_effort(self):
        for model, effort in [("gpt-6-astra", "low"), ("gpt-6.1-sol", "low"),
                              ("gpt-6.2-astra", "low"), ("gpt-6.2-sol", "low"),
                              ("gpt-6.3-astra", "low"),
                              ("gpt-6.1-terra", "none"), ("gpt-6-sol", "none"), ("gpt-6-luna", "none"),
                              ("gpt-7-test-model", None)]:
            profile = self.profile("openAI")
            profile["model"] = model
            response = {"choices": [{"finish_reason": "stop", "message": {"content": "文档已就绪。"}}]}
            with self.subTest(model=model), patch("pagebridge.services._request", return_value=response) as request:
                self.assertEqual(probe_service(profile, "fixture"), "文档已就绪。")
                body = request.call_args.args[3]
                self.assertEqual(body.get("reasoning_effort"), effort)
                self.assertEqual(body["max_completion_tokens"], 1024)
                self.assertNotIn("temperature", body)

    def test_reasoning_choice_persists_and_reaches_requests(self):
        profile = self.profile("openAI")
        profile.update(model="gpt-6-astra", reasoningEffort="high")
        self.store.save(profile, "fixture")
        saved = ServiceStore(self.store.root, vault=self.store.vault).get(profile["id"])
        self.assertEqual(saved["reasoningEffort"], "high")
        self.assertEqual(worker_service(saved, "fixture")["reasoningEffort"], "high")
        with patch("pagebridge.services._request", return_value={"choices": [{"message": {"content": "就绪"}}]}) as request:
            probe_service(saved, "fixture")
            self.assertEqual(request.call_args.args[3]["reasoning_effort"], "high")
        saved.pop("reasoningEffort")
        self.assertEqual(validate_profile(saved)["reasoningEffort"], "auto")
        saved["reasoningEffort"] = "none"
        with self.assertRaisesRegex(AppError, "推理强度"):
            validate_profile(saved)

    def test_delete_clears_credential_and_active_selection(self):
        first, second = self.profile(), self.profile()
        self.store.save(first, "secret")
        self.store.save(second)
        self.store.delete(first["id"])
        self.assertEqual(self.store.active_id, second["id"])
        self.assertEqual(self.store.vault.get(first["id"]), "")

    def test_http_request_sets_pagebridge_user_agent(self):
        from pagebridge.services import _http_request
        req = _http_request("https://api.example.com/v1/models", "fixture-key")
        ua = req.get_header("User-agent")
        self.assertTrue(ua.startswith("PageBridge/"), ua)
        self.assertTrue(ua.endswith(" (Windows)"), ua)

    def test_corrupt_state_does_not_get_overwritten(self):
        self.store.path.write_text('{"version":3}')
        with self.assertRaises(AppError):
            ServiceStore(self.store.root)
        self.assertEqual(self.store.path.read_text(), '{"version":3}')


@unittest.skipUnless(os.name == "nt" and os.environ.get("PAGEBRIDGE_TEST_WINDOWS_CREDENTIALS") == "1",
                     "Explicit logged-in Windows Credential Manager integration")
class WindowsCredentialIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.vault = CredentialVault()
        self.identifier = str(uuid.uuid4())

    def tearDown(self):
        self.vault.delete(self.identifier)
        self.temp.cleanup()

    def test_real_vault_roundtrip_and_delete(self):
        self.assertEqual(self.vault.get(self.identifier), "")
        self.vault.set(self.identifier, "fake-integration-密钥")
        self.assertEqual(CredentialVault().get(self.identifier), "fake-integration-密钥")
        self.vault.delete(self.identifier)
        self.assertEqual(CredentialVault().get(self.identifier), "")

    def test_real_service_key_preservation_destination_change_and_rollback(self):
        store = ServiceStore(Path(self.temp.name))
        profile = new_profile("custom")
        profile.update(id=self.identifier, model="integration-fixture")
        store.save(profile, "fake-integration-original")
        store.save(profile)
        self.assertEqual(store.key(self.identifier), "fake-integration-original")
        with patch("pagebridge.services.atomic_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                store.save(profile, "fake-integration-replacement")
        self.assertEqual(store.key(self.identifier), "fake-integration-original")
        profile["baseURL"] = "https://other.example.com/v1"
        store.save(profile)
        self.assertEqual(store.key(self.identifier), "")
        self.assertNotIn("fake-integration", store.path.read_text())


if __name__ == "__main__":
    unittest.main()
