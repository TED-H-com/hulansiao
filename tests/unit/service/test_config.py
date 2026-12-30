"""Environment settings: defaults, overrides, mock-upstream routing, validation."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from hulansiao.core.errors import ConfigError
from hulansiao.service.config import (
    DEFAULT_MODELS,
    LLM_PROVIDERS,
    choose_llm,
    load_settings,
    read_dotenv,
)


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


def test_llm_and_model_options_override_the_environment_for_one_run() -> None:
    loaded = load_settings({"HULANSIAO_LLM": "gemini", "HULANSIAO_OPENAI_MODEL": "gpt-from-env"})
    assert choose_llm(loaded) is loaded
    assert not loaded.llm_from_option
    chosen = choose_llm(loaded, llm=" OpenAI ", model=" mock-model ")
    assert chosen.llm_provider == "openai"
    assert chosen.llm_from_option
    selected = chosen.provider()
    assert selected is not None
    assert selected.model == "mock-model"
    assert chosen.providers["gemini"].model == DEFAULT_MODELS["gemini"]
    assert loaded.providers["openai"].model == "gpt-from-env"  # the loaded settings stay as read


def test_the_model_option_applies_to_the_provider_the_environment_selects() -> None:
    chosen = choose_llm(load_settings({"HULANSIAO_LLM": "ollama"}), model="llama-test")
    assert not chosen.llm_from_option
    selected = chosen.provider()
    assert selected is not None
    assert (selected.name, selected.model) == ("ollama", "llama-test")


def test_llm_option_none_turns_the_review_off() -> None:
    chosen = choose_llm(load_settings({"HULANSIAO_LLM": "openai"}), llm="none")
    assert chosen.llm_provider is None
    assert chosen.provider() is None


@pytest.mark.parametrize(
    ("llm", "model", "message"),
    [
        ("bard", None, f"--llm must be one of {', '.join(LLM_PROVIDERS)} or none, not 'bard'"),
        (None, "  ", "--model needs a model name"),
        (None, "gpt-x", "--model gpt-x needs an LLM provider, and none is selected"),
        ("none", "gpt-x", "--model gpt-x needs an LLM provider, and none is selected"),
    ],
)
def test_invalid_llm_options_raise_config_error(
    llm: str | None, model: str | None, message: str
) -> None:
    with pytest.raises(ConfigError, match=re.escape(message)) as caught:
        choose_llm(load_settings({}), llm=llm, model=model)
    assert caught.value.exit_code == 3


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


def test_engine_options_carry_service_urls_and_user_ids(tmp_path: Path) -> None:
    from hulansiao.core import options as opt
    from hulansiao.service.config import engine_options

    settings = load_settings(
        {
            "XDG_DATA_HOME": str(tmp_path),
            "COFACTS_APP_ID": "app-123",
            "HULANSIAO_FACTCHECK_SITES": " MyGoPen,tfc  mygopen ",
            "HULANSIAO_MBFC_CSV": str(tmp_path / "mbfc.csv"),
            "HULANSIAO_CONTACT_EMAIL": "someone@example.org",
        }
    )
    assert settings.factcheck_sites == ("mygopen", "tfc")
    values = engine_options(settings)
    assert opt.service_url(values, "crossref") == "https://api.crossref.org"
    assert values[opt.COFACTS_APP_ID] == "app-123"
    assert values[opt.FACTCHECK_SITES] == "mygopen,tfc"
    assert values[opt.MBFC_CSV] == str(tmp_path / "mbfc.csv")
    assert values[opt.CONTACT_EMAIL] == "someone@example.org"
    assert values[opt.USER_AGENT] == settings.user_agent


def test_browser_profile_is_a_path_with_the_home_expanded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert load_settings({"XDG_DATA_HOME": str(tmp_path)}).browser_profile is None
    settings = load_settings(
        {"XDG_DATA_HOME": str(tmp_path), "HULANSIAO_BROWSER_PROFILE": " ~/chromium "}
    )
    assert settings.browser_profile == tmp_path / "chromium"


def test_offline_engine_options_have_no_service_urls(tmp_path: Path) -> None:
    from hulansiao.core import options as opt
    from hulansiao.service.config import SERVICE_URLS, engine_options

    settings = load_settings({"XDG_DATA_HOME": str(tmp_path), "HULANSIAO_OFFLINE": "1"})
    values = engine_options(settings)
    assert all(opt.service_url(values, name) is None for name in SERVICE_URLS)
    assert opt.COFACTS_APP_ID not in values
    assert opt.FACTCHECK_SITES not in values


def test_default_env_file_is_per_user_not_cwd(tmp_path: Path) -> None:
    from hulansiao.service.config import default_env_file

    assert default_env_file({"XDG_CONFIG_HOME": str(tmp_path)}) == tmp_path / "hulansiao" / ".env"
    assert default_env_file({}).parts[-3:] == (".config", "hulansiao", ".env")


@pytest.mark.parametrize(
    ("value", "expected"),
    [("", 600.0), ("30", 30.0), ("2.5", 2.5), ("0", None), ("none", None), ("OFF", None)],
)
def test_audit_timeout_values(value: str, expected: float | None) -> None:
    assert load_settings({"HULANSIAO_AUDIT_TIMEOUT": value}).audit_timeout_s == expected


@pytest.mark.parametrize("value", ["soon", "-5", "inf", "nan"])
def test_audit_timeout_rejects_nonsense(value: str) -> None:
    with pytest.raises(ConfigError, match="HULANSIAO_AUDIT_TIMEOUT must be a number of seconds"):
        load_settings({"HULANSIAO_AUDIT_TIMEOUT": value})
