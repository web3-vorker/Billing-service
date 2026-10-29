import pytest

from app.redis import events
from app.redis.events import OnboardingEventPublisher


class FakeRedis:
    def __init__(self) -> None:
        self.stream: str | None = None
        self.fields: dict[str, str] | None = None

    async def xadd(self, stream: str, fields: dict[str, str]) -> str:
        self.stream = stream
        self.fields = fields
        return "1-0"


@pytest.mark.asyncio
async def test_outbox_payload_is_published_as_flat_stream_fields() -> None:
    redis = FakeRedis()
    publisher = OnboardingEventPublisher(redis)  # type: ignore[arg-type]
    payload = {
        "event": "subscription.renewed",
        "event_id": "00000000-0000-0000-0000-000000000001",
        "type": "renewal",
        "owner_tg_id": "123",
        "payment_id": "payment-1",
        "subscription_id": "subscription-1",
    }

    await publisher.publish(payload)

    assert redis.stream == "payment_events"
    assert redis.fields == payload


@pytest.mark.asyncio
async def test_onboarding_completion_payload_is_published_without_reformatting() -> None:
    redis = FakeRedis()
    publisher = OnboardingEventPublisher(redis)  # type: ignore[arg-type]
    payload = {
        "event": "onboarding.completed",
        "event_id": "00000000-0000-0000-0000-000000000002",
        "type": "initial",
        "onboarding_id": "onboarding-1",
        "owner_tg_id": "123",
        "payment_id": "payment-1",
    }

    await publisher.publish(payload)

    assert redis.fields == payload


@pytest.mark.asyncio
async def test_publisher_creates_a_fresh_client_for_each_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ManagedRedis(FakeRedis):
        def __init__(self) -> None:
            super().__init__()
            self.closed = False

        async def aclose(self) -> None:
            self.closed = True

    clients = [ManagedRedis(), ManagedRedis()]
    created_clients: list[ManagedRedis] = []

    def create_client() -> ManagedRedis:
        client = clients[len(created_clients)]
        created_clients.append(client)
        return client

    monkeypatch.setattr(events, "create_redis_client", create_client)
    publisher = OnboardingEventPublisher()

    async with publisher:
        await publisher.publish({"event": "onboarding.completed"})
    async with publisher:
        await publisher.publish({"event": "subscription.renewed"})

    assert created_clients == clients
    assert all(client.closed for client in clients)
    assert clients[0].fields == {"event": "onboarding.completed"}
    assert clients[1].fields == {"event": "subscription.renewed"}
