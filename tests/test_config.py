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
