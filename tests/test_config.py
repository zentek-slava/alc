from alc.config import Settings
from alc.db.session import make_engine


def test_empty_env_value_does_not_override_the_default(monkeypatch):
    # alc-secrets carries every key of secrets/local.env, empty ones included
    monkeypatch.setenv("OPENAI_MODEL", "")
    monkeypatch.setenv("POLL_INTERVAL_SECONDS", "")
    settings = Settings()
    assert settings.openai_model == "gpt-5.4"
    assert settings.poll_interval_seconds == 60


def test_non_empty_env_value_still_wins(monkeypatch):
    monkeypatch.setenv("OPENAI_MODEL", "gpt-test-model")
    assert Settings().openai_model == "gpt-test-model"


def test_recovery_and_retention_defaults():
    settings = Settings()
    assert settings.classify_max_attempts == 5
    assert settings.retention_days == 90


def test_engine_hides_sql_parameters_in_errors():
    """Checklist A7: a failing statement must not put mail content into an exception text."""
    engine = make_engine("postgresql+asyncpg://alc:alc@127.0.0.1:1/alc")
    assert engine.sync_engine.hide_parameters is True


def test_directory_and_dev_tool_defaults(monkeypatch):
    for key in ("DEV_TOOLS_ENABLED", "DIRECTORY_REFRESH_MAX_CALLS"):
        monkeypatch.delenv(key, raising=False)
    settings = Settings()
    assert settings.directory_refresh_max_calls == 300
    assert settings.directory_refresh_delay_seconds == 0.5
    assert settings.directory_refresh_every_hours == 6.0
    assert settings.dev_tools_enabled is False  # only the local Helm values switch it on


def test_zentek_connect_lookups_wait_30_seconds_by_default():
    assert Settings().zentek_connect_timeout_seconds == 30.0


async def test_zentek_connect_reader_uses_the_configured_timeout():
    from alc.adapters.zentek_connect import ZentekConnectReader

    reader = ZentekConnectReader(base_url="https://x.example", username="u", password="p")
    assert reader._http.timeout.read == 30.0
    await reader.aclose()
    reader = ZentekConnectReader(
        base_url="https://x.example", username="u", password="p", timeout_seconds=12.5
    )
    assert reader._http.timeout.read == 12.5
    await reader.aclose()
