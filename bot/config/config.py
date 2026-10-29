import os
from dataclasses import dataclass
from uuid import uuid4

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class BotConfig:
    telegram_bot_token: str
    onboarding_api_url: str
    billing_service_key: str
    support_url: str
    redis_url: str
    redis_stream: str
    redis_consumer_group: str
    redis_consumer_name: str
    redis_claim_idle_ms: int
    redis_block_ms: int
    fsm_state_ttl: int
    fsm_data_ttl: int
    log_level: str

    @classmethod
    def from_env(cls) -> "BotConfig":
        redis_url = os.getenv("REDIS_URL")
        if not redis_url:
            redis_url = (
                f"redis://{os.getenv('REDIS_HOST', 'localhost')}:"
                f"{os.getenv('REDIS_PORT', '6379')}/0"
            )

        return cls(
            telegram_bot_token=(
                os.getenv("TELEGRAM_BOT_TOKEN")
                or os.getenv("DEV_BOT_TOKEN", "")
            ),
            onboarding_api_url=os.getenv(
                "ONBOARDING_BASE_URL", "http://localhost:8000"
            ).rstrip("/"),
            billing_service_key=os.getenv("BILLING_SERVICE_KEY") or os.getenv("ONBOARDING_SERVICE_KEY", ""),
            support_url=os.getenv("SUPPORT", "").strip(),
            redis_url=redis_url,
            redis_stream=os.getenv("PAYMENT_EVENTS_STREAM", "payment_events"),
            redis_consumer_group=os.getenv(
                "PAYMENT_EVENTS_CONSUMER_GROUP",
                "onboarding-telegram-bot",
            ),
            redis_consumer_name=os.getenv(
                "PAYMENT_EVENTS_CONSUMER_NAME",
                f"onboarding-bot-{uuid4().hex[:12]}",
            ),
            redis_claim_idle_ms=int(
                os.getenv("PAYMENT_EVENTS_CLAIM_IDLE_MS", "60000")
            ),
            redis_block_ms=int(os.getenv("PAYMENT_EVENTS_BLOCK_MS", "5000")),
            fsm_state_ttl=int(os.getenv("BOT_FSM_STATE_TTL", "86400")),
            fsm_data_ttl=int(os.getenv("BOT_FSM_DATA_TTL", "86400")),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        )


bot_config = BotConfig.from_env()
