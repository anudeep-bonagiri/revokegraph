"""CrewAI drops the provider prefix; the LiteLLM wrapper puts it back."""

from sre_agent import llm


def test_bare_model_gets_configured_provider(monkeypatch):
    monkeypatch.delenv("OLLAMA_ENDPOINT", raising=False)
    monkeypatch.setenv("MODEL", "openai/gpt-6.1-terra")
    assert llm.with_provider("gpt-6.1-terra") == "openai/gpt-6.1-terra"


def test_qualified_or_other_models_unchanged(monkeypatch):
    monkeypatch.delenv("OLLAMA_ENDPOINT", raising=False)
    monkeypatch.setenv("MODEL", "openai/gpt-6.1-terra")
    assert llm.with_provider("openai/gpt-6.1-terra") == "openai/gpt-6.1-terra"
    assert llm.with_provider("anthropic/claude-sonnet-4-5") == "anthropic/claude-sonnet-4-5"
    assert llm.with_provider("some-other-model") == "some-other-model"
