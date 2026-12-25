"""Model capabilities and proxy settings shared by the engine and Windows backend."""

import copy
import functools
import json
from pathlib import Path
from urllib.parse import urlsplit

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
CAPABILITIES_PATH = Path(__file__).resolve().with_name("model-capabilities.json")


class ServiceOptionError(ValueError):
    """A fixed validation message for a model or network setting."""


@functools.lru_cache(maxsize=1)
def load_capabilities():
    data = json.loads(CAPABILITIES_PATH.read_text(encoding="utf-8"))
    by_id = {entry["id"]: entry for entry in data.get("providers", ())}
    return data, by_id


def provider_spec(provider):
    _, by_id = load_capabilities()
    return by_id.get(provider) or by_id["custom"]


def provider_endpoints():
    data, _ = load_capabilities()
    return {
        entry["id"]: tuple(entry["acceptedBaseURLs"])
        for entry in data.get("providers", ())
        if entry.get("acceptedBaseURLs")
    }


def provider_presets():
    data, _ = load_capabilities()
    return {
        entry["id"]: {
            "name": entry["title"],
            "kind": entry["kind"],
            "baseURL": entry["baseURL"],
            "models": list(entry.get("suggestedModels", ())),
        }
        for entry in data.get("providers", ())
    }


def token_limit_key_for_provider(provider):
    return provider_spec(provider).get("tokenLimitKey", "max_tokens")


def provider_extra_body(provider, model):
    spec = provider_spec(provider)
    extra = copy.deepcopy(spec.get("defaultExtraBody") or {})
    model_cfg = (spec.get("models") or {}).get(model) or {}
    for key, value in (model_cfg.get("extraBody") or {}).items():
        extra[key] = copy.deepcopy(value)
    return extra


def models_query_params(provider):
    return dict(provider_spec(provider).get("modelsQueryParams") or {})


def is_chat_model(provider, identifier, output_modalities=None):
    if not isinstance(identifier, str):
        return False
    cleaned = identifier.strip()
    if not 0 < len(cleaned) <= 256 or any(ord(c) < 32 for c in cleaned):
        return False
    if isinstance(output_modalities, list) and "text" not in output_modalities:
        return False
    substrings = provider_spec(provider).get("nonChatModelSubstrings") or ()
    lowered = cleaned.lower()
    if any(term in lowered for term in substrings):
        return False
    return True


def openai_reasoning_effort(provider, model, effort="auto"):
    spec = provider_spec(provider)
    model_cfg = (spec.get("models") or {}).get(model) or {}
    reasoning = model_cfg.get("reasoning") or spec.get("unknownModelReasoning") or {}
    mode = reasoning.get("mode", "none")
    levels = tuple(reasoning.get("levels") or ())
    if effort == "auto":
        return reasoning.get("defaultEffort")
    if mode == "none" or effort not in levels:
        raise ServiceOptionError("当前模型不支持此推理强度，请选择“自动”或其他可用强度。")
    return effort


def proxy_settings(service, *, local):
    mode = service.get("proxyMode", "system")
    if mode not in ("system", "direct", "manual"):
        raise ServiceOptionError("代理模式无效。")
    if local or mode != "manual":
        return "system" if local else mode, ""

    address = service.get("proxyURL")
    message = "请输入 HTTP 代理地址和端口（如 http://127.0.0.1:7890），地址中不要包含用户名或密码。"
    if not isinstance(address, str):
        raise ServiceOptionError(message)
    address = address.strip()
    if len(address) > 2048 or any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c in "\\?#" for c in address):
        raise ServiceOptionError(message)
    try:
        proxy = urlsplit(address)
        port = proxy.port
    except ValueError:
        raise ServiceOptionError(message) from None
    if (proxy.scheme != "http" or not proxy.hostname or not port or proxy.username is not None
            or proxy.password is not None or proxy.path not in ("", "/")):
        raise ServiceOptionError(message)
    return mode, "http://" + proxy.netloc
