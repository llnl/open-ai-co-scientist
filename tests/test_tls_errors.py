"""TLS certificate failures are reported early and clearly (issue llnl#31).

Behind a TLS-inspecting proxy, every OpenRouter call fails with
CERTIFICATE_VERIFY_FAILED. The app used to only log this, then silently fall
back to default models. Offline: requests and the OpenAI client are mocked.
"""

import importlib.util
import os
import ssl
from unittest.mock import MagicMock, patch

import pytest
import requests

from app.utils import TLS_VERIFY_ERROR_HELP, _attempt_model, classify_llm_error, is_tls_verification_error

CERT_MSG = (
    "HTTPSConnectionPool(host='openrouter.ai', port=443): Max retries exceeded with url: /api/v1/models "
    "(Caused by SSLError(SSLCertVerificationError(1, '[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify "
    "failed: self-signed certificate in certificate chain (_ssl.c:1000)')))"
)


def _wrapped_cert_error():
    """Like the OpenAI SDK: a generic message whose cause is the real SSL error."""
    try:
        try:
            raise ssl.SSLCertVerificationError(1, "certificate verify failed: self-signed certificate")
        except ssl.SSLCertVerificationError as inner:
            raise ConnectionError("Connection error.") from inner
    except ConnectionError as outer:
        return outer


def test_detects_requests_ssl_error():
    assert is_tls_verification_error(requests.exceptions.SSLError(CERT_MSG))


def test_detects_cert_error_in_cause_chain():
    assert is_tls_verification_error(_wrapped_cert_error())


def test_ignores_other_errors():
    assert not is_tls_verification_error(requests.exceptions.ConnectionError("Name or service not known"))
    assert not is_tls_verification_error(RuntimeError("offline test"))
    assert not is_tls_verification_error(None)


def test_classify_llm_error_names_tls_problem():
    assert classify_llm_error(CERT_MSG) == "TLS certificate verification failed (proxy or custom CA)"


def test_attempt_model_returns_actionable_error_without_retrying():
    client = MagicMock()
    client.chat.completions.create.side_effect = _wrapped_cert_error()
    with patch("app.utils.time.sleep") as sleep:
        result = _attempt_model(client, "vendor/model:free", "prompt", 0.7)
    assert result.startswith("Error: TLS certificate verification failed")
    assert "REQUESTS_CA_BUNDLE" in result
    assert client.chat.completions.create.call_count == 1  # no retries
    sleep.assert_not_called()


@pytest.fixture
def gradio_app_module():
    """Load the root app.py as a module (the app/ package shadows it on import)."""
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location("gradio_app_tls", os.path.join(repo_root, "app.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_startup_reports_tls_failure(gradio_app_module, monkeypatch):
    monkeypatch.delenv("SPACE_ID", raising=False)
    with (
        patch.object(gradio_app_module.requests, "get", side_effect=requests.exceptions.SSLError(CERT_MSG)),
        patch.object(gradio_app_module, "fetch_free_models", return_value=[]),
    ):
        models = gradio_app_module.fetch_available_models()
    assert models  # still falls back to a usable default
    assert gradio_app_module.startup_warnings == [TLS_VERIFY_ERROR_HELP]


def test_startup_has_no_warning_for_other_failures(gradio_app_module, monkeypatch):
    monkeypatch.delenv("SPACE_ID", raising=False)
    with (
        patch.object(gradio_app_module.requests, "get", side_effect=RuntimeError("offline test")),
        patch.object(gradio_app_module, "fetch_free_models", return_value=[]),
    ):
        gradio_app_module.fetch_available_models()
    assert gradio_app_module.startup_warnings == []


def test_ui_builds_with_tls_warning(gradio_app_module, monkeypatch):
    monkeypatch.delenv("SPACE_ID", raising=False)
    with (
        patch.object(gradio_app_module.requests, "get", side_effect=requests.exceptions.SSLError(CERT_MSG)),
        patch.object(gradio_app_module, "fetch_free_models", return_value=[]),
    ):
        demo = gradio_app_module.create_gradio_interface()
    markdown = [c.value for c in demo.blocks.values() if type(c).__name__ == "Markdown"]
    assert any("Startup problem" in (m or "") for m in markdown)
