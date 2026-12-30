"""Environment settings: defaults, overrides, mock-upstream routing, validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from hulansiao.core.errors import ConfigError
from hulansiao.service.config import DEFAULT_MODELS, LLM_PROVIDERS, load_settings, read_dotenv


def test_defaults_without_any_variable(tmp_path: Path) -> None:
    settings = load_settings({"XDG_DATA_HOME": str(tmp_path)})
    assert settings.home == tmp_path / "hulansiao"
    assert settings.db_path == tmp_path / "hulansiao" / "hulansiao.sqlite3"
    assert not settings.offline
    assert settings.llm_provider is None
    assert settings.provider() is None
    assert set(settings.providers) == set(LLM_PROVIDERS)
    anthropic = settings.provider("anthropic")
    assert anthropic is not None
    assert anthropic.model == DEFAULT_MODELS["anthropic"]
    assert anthropic.base_url == "https://api.anthropic.com"
    assert not anthropic.configured
    ollama = settings.provider("ollama")
    assert ollama is not None
    assert ollama.configured
    assert settings.services["crossref"] == "https://api.crossref.org"
    assert settings.user_agent.startswith("hulansiao/")
    assert "@" not in settings.user_agent


def test_keys_models_and_urls_from_environment() -> None:
    settings = load_settings(
        {
            "HULANSIAO_HOME": "/srv/hl",
            "HULANSIAO_LLM": "Anthropic",
            "ANTHROPIC_API_KEY": "test-key",
            "HULANSIAO_ANTHROPIC_MODEL": "claude-test",
            "OLLAMA_HOST": "http://gpu-box:11434/",
            "HULANSIAO_CROSSREF_URL": "https://crossref.example/",
            "HULANSIAO_OFFLINE": "yes",
        }
    )
    assert settings.home == Path("/srv/hl")
    assert settings.offline
    selected = settings.provider()
    assert selected is not None
    assert selected.name == "anthropic"
    assert selected.model == "claude-test"
    assert selected.configured
    assert "test-key" not in repr(selected)
    ollama = settings.provider("ollama")
    assert ollama is not None
    assert ollama.base_url == "http://gpu-box:11434"
    assert settings.services["crossref"] == "https://crossref.example"


def test_mock_upstream_routes_every_service() -> None:
    settings = load_settings({"HULANSIAO_MOCK_UPSTREAM": "http://127.0.0.1:8791/"})
    assert settings.mock_upstream == "http://127.0.0.1:8791"
    for name in LLM_PROVIDERS:
        provider = settings.provider(name)
        assert provider is not None
        assert provider.base_url == f"http://127.0.0.1:8791/{name}"
    assert settings.services["openalex"] == "http://127.0.0.1:8791/openalex"
    assert settings.services["cofacts"] == "http://127.0.0.1:8791/cofacts"


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"HULANSIAO_LLM": "bard"}, "HULANSIAO_LLM must be one of"),
        ({"HULANSIAO_OFFLINE": "maybe"}, "HULANSIAO_OFFLINE must be"),
        ({"HULANSIAO_MOCK_UPSTREAM": "ftp://x"}, "must be an http"),
    ],
)
def test_invalid_values_raise_config_error(env: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_settings(env)


def test_llm_none_disables_the_second_stage() -> None:
    assert load_settings({"HULANSIAO_LLM": "none"}).llm_provider is None


def test_dotenv_fills_but_never_overrides(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "# comment\n\nexport HULANSIAO_LLM=gemini\nGEMINI_API_KEY='from-file'\n"
        'COFACTS_APP_ID="app-1"\nHULANSIAO_MBFC_CSV=~/mbfc.csv\n',
        encoding="utf-8",
    )
    settings = load_settings({"HULANSIAO_LLM": "ollama"}, dotenv=dotenv)
    assert settings.llm_provider == "ollama"
    gemini = settings.provider("gemini")
    assert gemini is not None
    assert gemini.api_key == "from-file"
    assert settings.cofacts_app_id == "app-1"
    assert settings.mbfc_csv == Path("~/mbfc.csv").expanduser()


def test_dotenv_rejects_garbage(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text("just words\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="line 1 is not KEY=VALUE"):
        read_dotenv(dotenv)
    assert read_dotenv(tmp_path / "missing.env") == {}
