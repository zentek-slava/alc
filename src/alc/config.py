"""Runtime configuration, read from the environment (names fixed by the infra contract)."""

from __future__ import annotations

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # env_ignore_empty: alc-secrets carries every key of secrets/local.env, empty ones
    # included; an empty value means "not set" and must not override a default.
    model_config = SettingsConfigDict(
        env_file=None, extra="ignore", case_sensitive=False, env_ignore_empty=True
    )

    database_url: str = "postgresql+asyncpg://alc:alc@localhost:5432/alc"
    nats_url: str = "nats://localhost:4222"

    graph_mailbox: str = ""
    graph_tenant_id: str = ""
    graph_client_id: str = ""
    graph_client_secret: SecretStr = SecretStr("")
    poll_interval_seconds: int = 60
    poll_lookback_days: int = 3

    openai_api_key: SecretStr = SecretStr("")
    openai_org: str = ""
    openai_project: str = ""
    openai_base_url: str = ""
    openai_model: str = "gpt-5.4"
    # Knowledge Entry retrieval: embedding model (its width is pinned to 1536) and the
    # cosine similarity an entry needs to be included in a prompt.
    openai_embedding_model: str = "text-embedding-3-small"
    knowledge_min_similarity: float = 0.3
    # Overrides or additions to alc.llm_prices.DEFAULT_PRICES (USD per 1M tokens), JSON.
    llm_prices_json: str = ""
    # Output cap per chat call by purpose (alc.llm_usage.MAX_COMPLETION_TOKENS), JSON,
    # e.g. {"extraction": 6000}.
    llm_max_completion_tokens_json: str = ""
    # LLM calls per Inbound Mail before it is left Unclassified for good.
    classify_max_attempts: int = 5

    # Inbound Mails older than this are deleted by the scheduler (checklist A3).
    retention_days: int = 90
    # A Conversation is deleted this long after it started, even if mail keeps arriving.
    conversation_max_age_days: int = 180

    # Order history ("Snowflake" component) and the Location directory (ADR-0005).
    snowflake_api_url: str = ""
    snowflake_api_key: SecretStr = SecretStr("")
    directory_refresh_max_calls: int = 300
    directory_refresh_delay_seconds: float = 0.5
    directory_refresh_every_hours: float = 6.0
    directory_refresh_retries: int = 2

    # Zentek Connect, read-only lookups (ADR-0004).
    zentek_connect_api_url: str = ""
    zentek_connect_api_username: str = ""
    zentek_connect_api_password: SecretStr = SecretStr("")
    zentek_connect_timeout_seconds: float = 30.0  # its lookups are slow at times

    # Agent Replies through SendGrid, redirected to the allowlist (ADR-0004).
    sendgrid_api_key: SecretStr = SecretStr("")
    mail_from: str = ""
    mail_allowlist: str = ""

    # The Order Draft loop: processing attempts per Inbound Mail, and how old a New
    # Order Request may be for the scheduler to still start its Conversation.
    agent_max_attempts: int = 5
    conversation_start_max_age_days: int = 7

    # Developer tools in the UI (simulate a Sender reply, skip time, send a burst of test
    # mail) and the alc.devtools command line. Off unless set.
    dev_tools_enabled: bool = False
    # The stand-in classifier's pause per burst mail, in seconds (alc.domain.burst).
    burst_stand_in_min_seconds: float = 2.0
    burst_stand_in_max_seconds: float = 4.0
    # The Workers' floor and ceiling as the chart configures KEDA, shown on the
    # Architecture page (None: not known, e.g. outside the cluster).
    worker_min_replicas: int | None = None
    worker_max_replicas: int | None = None

    # Bearer token of the internal API for the improvement skill (/api/knowledge). The
    # API is switched off (404) while it is empty or shorter than 32 characters.
    skill_api_token: SecretStr = SecretStr("")
    # Timers (alc.timers): a reminder after REMINDER_AFTER_DAYS of waiting for the
    # Sender, Stalled after STALL_AFTER_DAYS; the scheduler's pass every few minutes.
    reminder_after_days: float = 3
    stall_after_days: float = 7
    timer_every_minutes: float = 5

    # A Salesforce Case for every Stalled Order Draft (ADR-0004). Only sent while the
    # switch is on, and only to a sandbox (`*.sandbox.my.salesforce.com`) unless
    # SALESFORCE_ALLOW_NON_SANDBOX is set; otherwise recorded as Stubbed.
    salesforce_case_enabled: bool = False
    salesforce_url: str = ""
    salesforce_client_id: str = ""
    salesforce_client_secret: SecretStr = SecretStr("")
    salesforce_case_record_type_id: str = ""
    salesforce_case_owner_id: str = ""
    salesforce_allow_non_sandbox: bool = False

    session_secret: SecretStr = SecretStr("")
    session_cookie_secure: bool = False
    admin_username: str = ""
    admin_password: SecretStr = SecretStr("")

    k8s_namespace: str = ""
    # Touched by the main loop of poller, worker and scheduler; read by the liveness probe.
    liveness_file: str = "/tmp/alc-alive"  # noqa: S108 - an emptyDir in the pod

    @property
    def graph_configured(self) -> bool:
        return all(
            [
                self.graph_mailbox,
                self.graph_tenant_id,
                self.graph_client_id,
                self.graph_client_secret.get_secret_value(),
            ]
        )

    @property
    def openai_configured(self) -> bool:
        return bool(self.openai_api_key.get_secret_value())

    @property
    def order_history_configured(self) -> bool:
        return bool(self.snowflake_api_url and self.snowflake_api_key.get_secret_value())


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
