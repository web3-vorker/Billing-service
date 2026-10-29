from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import AsyncMock
from datetime import time

import pytest
from sqlalchemy import Index
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy import create_engine, inspect, text

from app.clients.payment.yookassa import normalize_yookassa_status
from app.clients.payment.yookassa import YooKassaClient
from app.models.base import Base
from app.models.onboarding_sessions import OnboardingSession
from app.models.payments import Payment
from app.repositories.payment import PaymentRepository
from app.schemas.payment import CancelResponse, ChargeResponse, PaymentCreate
from app.services.payment import PaymentService
from migrations.add_renewal_support import upgrade as upgrade_renewal_support
from migrations.upgrade_payment_attempts import upgrade as upgrade_payment_attempts


class FakeRepository:
    def __init__(self, payment: SimpleNamespace) -> None:
        self.payment = payment
        self.session = SimpleNamespace(commit=AsyncMock())
        self.reserve_attempt = AsyncMock(return_value=payment)
        self.update_provider_payment = AsyncMock()
        self.mark_paid = AsyncMock()


@pytest.mark.asyncio
async def test_payment_creation_passes_currency_and_returns_confirmation_url() -> None:
    attempt_id = uuid4()
    onboarding_id = uuid4()
    payment = SimpleNamespace(
        id=attempt_id,
        onboarding_id=onboarding_id,
        provider="yookassa",
        provider_payment_id=None,
        confirmation_url=None,
        amount=Decimal("1499.00"),
        currency="RUB",
        payment_type="initial",
        status="processing",
    )
    repository = FakeRepository(payment)
    client = SimpleNamespace(
        charge=AsyncMock(
            return_value=ChargeResponse(
                provider_payment_id="provider-payment-1",
                status="pending",
                confirmation_url="https://yookassa.example/pay",
            )
        )
    )
    service = PaymentService(repository, client)  # type: ignore[arg-type]

    response = await service.pay_subscription(
        onboarding_id=str(onboarding_id),
        amount=Decimal("1499.00"),
        return_url="https://example.com/return",
    )

    assert response.status == "pending"
    assert response.provider_payment_id == "provider-payment-1"
    assert response.confirmation_url == "https://yookassa.example/pay"
    kwargs = client.charge.await_args.kwargs
    assert kwargs["currency"] == "RUB"
    assert kwargs["idempotency_key"] == str(attempt_id)
    assert kwargs["metadata"]["payment_attempt_id"] == str(attempt_id)
    repository.update_provider_payment.assert_awaited_once_with(
        payment_id=attempt_id,
        provider_payment_id="provider-payment-1",
        confirmation_url="https://yookassa.example/pay",
        status="pending",
    )


@pytest.mark.asyncio
async def test_retry_after_provider_timeout_reuses_same_idempotency_key() -> None:
    attempt_id = uuid4()
    onboarding_id = uuid4()
    payment = SimpleNamespace(
        id=attempt_id,
        onboarding_id=onboarding_id,
        provider="yookassa",
        provider_payment_id=None,
        confirmation_url=None,
        amount=Decimal("1499"),
        currency="RUB",
        payment_type="initial",
        status="processing",
    )
    repository = FakeRepository(payment)
    client = SimpleNamespace(
        charge=AsyncMock(
            side_effect=[
                TimeoutError("provider timed out"),
                ChargeResponse(
                    provider_payment_id="provider-payment-1",
                    status="pending",
                    confirmation_url="https://yookassa.example/pay",
                ),
            ]
        )
    )
    service = PaymentService(repository, client)  # type: ignore[arg-type]
    args = {
        "onboarding_id": str(onboarding_id),
        "amount": Decimal("1499"),
        "return_url": "https://example.com/return",
    }

    with pytest.raises(TimeoutError):
        await service.pay_subscription(**args)
    response = await service.pay_subscription(**args)

    assert response.confirmation_url == "https://yookassa.example/pay"
    calls = client.charge.await_args_list
    assert calls[0].kwargs["idempotency_key"] == calls[1].kwargs["idempotency_key"]
    assert calls[0].kwargs["idempotency_key"] == str(attempt_id)


@pytest.mark.asyncio
async def test_cancel_pending_payment_uses_stable_key_and_persists_canceled_status() -> None:
    payment_id = uuid4()
    onboarding_id = uuid4()
    payment = SimpleNamespace(
        id=payment_id,
        onboarding_id=onboarding_id,
        provider_payment_id="provider-payment-1",
        status="pending",
    )
    repository = SimpleNamespace(
        session=SimpleNamespace(commit=AsyncMock()),
        get_by_provider_payment_id=AsyncMock(return_value=payment),
        mark_canceled=AsyncMock(side_effect=lambda _id: setattr(payment, "status", "canceled")),
    )
    client = SimpleNamespace(
        cancel=AsyncMock(
            return_value=CancelResponse(
                provider_payment_id="provider-payment-1",
                status="canceled",
                cancelled=True,
            )
        )
    )
    service = PaymentService(repository, client)  # type: ignore[arg-type]

    result = await service.payment_canceled(
        "provider-payment-1",
        onboarding_id,
    )

    assert result is payment
    assert payment.status == "canceled"
    client.cancel.assert_awaited_once_with(
        "provider-payment-1",
        idempotency_key=f"cancel-{payment_id}",
    )
    repository.session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancel_paid_payment_does_not_call_provider() -> None:
    payment = SimpleNamespace(
        id=uuid4(),
        onboarding_id=uuid4(),
        provider_payment_id="provider-payment-paid",
        status="paid",
    )
    repository = SimpleNamespace(
        get_by_provider_payment_id=AsyncMock(return_value=payment),
        session=SimpleNamespace(commit=AsyncMock()),
        mark_canceled=AsyncMock(),
    )
    client = SimpleNamespace(cancel=AsyncMock())
    service = PaymentService(repository, client)  # type: ignore[arg-type]

    result = await service.payment_canceled(
        payment.provider_payment_id,
        payment.onboarding_id,
    )

    assert result is payment
    client.cancel.assert_not_awaited()
    repository.mark_canceled.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancel_pending_payment_keeps_attempt_active() -> None:
    payment = SimpleNamespace(
        id=uuid4(),
        onboarding_id=uuid4(),
        provider_payment_id="provider-payment-pending",
        status="processing",
    )
    repository = SimpleNamespace(
        get_by_provider_payment_id=AsyncMock(return_value=payment),
        session=SimpleNamespace(commit=AsyncMock()),
        mark_canceled=AsyncMock(),
    )
    client = SimpleNamespace(
        cancel=AsyncMock(
            return_value=CancelResponse(
                provider_payment_id="provider-payment-pending",
                status="pending",
                cancelled=False,
            )
        )
    )
    service = PaymentService(repository, client)  # type: ignore[arg-type]

    result = await service.payment_canceled(
        payment.provider_payment_id,
        payment.onboarding_id,
    )

    assert result is payment
    assert payment.status == "pending"
    client.cancel.assert_awaited_once_with(
        "provider-payment-pending",
        idempotency_key=f"cancel-{payment.id}",
    )
    repository.mark_canceled.assert_not_awaited()
    repository.session.commit.assert_awaited_once()


def test_provider_statuses_map_to_internal_payment_states() -> None:
    assert normalize_yookassa_status("succeeded", paid=True) == "paid"
    assert normalize_yookassa_status("canceled") == "canceled"
    assert normalize_yookassa_status("waiting_for_capture") == "pending"


@pytest.mark.asyncio
async def test_yookassa_client_returns_confirmation_url_and_normalized_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider_payment = SimpleNamespace(
        id="provider-payment-1",
        status="waiting_for_capture",
        paid=False,
        confirmation=SimpleNamespace(
            confirmation_url="https://yookassa.example/pay"
        ),
    )
    monkeypatch.setattr(
        "app.clients.payment.yookassa.Payment.create",
        lambda **_kwargs: provider_payment,
    )
    client = object.__new__(YooKassaClient)

    response = await client.charge(
        amount=Decimal("1499.00"),
        currency="RUB",
        idempotency_key=str(uuid4()),
        return_url="https://example.com/return",
    )

    assert response.status == "pending"
    assert response.confirmation_url == "https://yookassa.example/pay"


@pytest.mark.asyncio
async def test_yookassa_cancel_forwards_provider_id_and_idempotency_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider_payment = SimpleNamespace(
        id="provider-payment-1",
        status="waiting_for_capture",
        paid=False,
    )
    canceled_payment = SimpleNamespace(
        id="provider-payment-1",
        status="canceled",
        paid=False,
    )
    calls = []
    monkeypatch.setattr(
        "app.clients.payment.yookassa.Payment.find_one",
        lambda payment_id: provider_payment,
    )
    monkeypatch.setattr(
        "app.clients.payment.yookassa.Payment.cancel",
        lambda payment_id, idempotency_key: (
            calls.append((payment_id, idempotency_key)) or canceled_payment
        ),
    )
    client = object.__new__(YooKassaClient)

    response = await client.cancel(
        "provider-payment-1",
        idempotency_key="cancel-payment-attempt-1",
    )

    assert calls == [("provider-payment-1", "cancel-payment-attempt-1")]
    assert response.provider_payment_id == "provider-payment-1"
    assert response.status == "canceled"
    assert response.cancelled is True


@pytest.mark.asyncio
async def test_yookassa_does_not_cancel_a_pending_payment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider_payment = SimpleNamespace(
        id="provider-payment-pending",
        status="pending",
        paid=False,
    )
    monkeypatch.setattr(
        "app.clients.payment.yookassa.Payment.find_one",
        lambda _payment_id: provider_payment,
    )

    def unexpected_cancel(*_args, **_kwargs):
        pytest.fail("Pending payments must not be sent to YooKassa cancel")

    monkeypatch.setattr(
        "app.clients.payment.yookassa.Payment.cancel",
        unexpected_cancel,
    )
    client = object.__new__(YooKassaClient)

    response = await client.cancel(
        "provider-payment-pending",
        idempotency_key="cancel-pending-attempt",
    )

    assert response.provider_payment_id == "provider-payment-pending"
    assert response.status == "pending"
    assert response.cancelled is False


def test_payment_model_allows_history_but_only_one_active_attempt() -> None:
    active_index = next(
        index
        for index in Payment.__table__.indexes
        if index.name == "uq_payments_one_active_per_onboarding"
    )
    renewal_index = next(
        index
        for index in Payment.__table__.indexes
        if index.name == "uq_payments_one_active_renewal_per_subscription"
    )

    assert isinstance(active_index, Index)
    assert active_index.unique
    assert str(active_index.dialect_options["postgresql"]["where"]) == (
        "status IN ('pending', 'processing')"
    )
    assert renewal_index.unique
    assert str(renewal_index.dialect_options["postgresql"]["where"]) == (
        "payment_type = 'renewal' AND status IN ('pending', 'processing')"
    )
    assert Payment.__table__.c.provider_payment_id.unique
    assert not any(
        constraint.name == "uq_payment_onboarding_id"
        for constraint in Payment.__table__.constraints
    )


def test_sqlite_migration_replaces_full_unique_with_active_attempt_index() -> None:
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE onboarding_sessions (id CHAR(32) PRIMARY KEY)"))
        connection.execute(
            text(
                """
                CREATE TABLE payments (
                    id CHAR(32) PRIMARY KEY,
                    onboarding_id CHAR(32) NOT NULL,
                    provider VARCHAR NOT NULL,
                    provider_payment_id VARCHAR UNIQUE,
                    amount NUMERIC NOT NULL,
                    currency VARCHAR NOT NULL,
                    status VARCHAR NOT NULL,
                    created_at TIMESTAMP NOT NULL,
                    paid_at TIMESTAMP,
                    attempts INTEGER NOT NULL,
                    error_message VARCHAR,
                    CONSTRAINT uq_payment_onboarding_id UNIQUE (onboarding_id),
                    FOREIGN KEY(onboarding_id) REFERENCES onboarding_sessions(id)
                )
                """
            )
        )
        upgrade_payment_attempts(connection)

        inspector = inspect(connection)
        columns = {column["name"] for column in inspector.get_columns("payments")}
        indexes = {index["name"] for index in inspector.get_indexes("payments")}
        unique_constraints = {
            constraint["name"]
            for constraint in inspector.get_unique_constraints("payments")
        }

    assert "confirmation_url" in columns
    assert "updated_at" in columns
    assert "uq_payment_onboarding_id" not in unique_constraints
    assert "uq_payments_one_active_per_onboarding" in indexes
    engine.dispose()


def test_renewal_migration_creates_event_table_and_active_payment_index() -> None:
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        Base.metadata.create_all(connection)
        connection.exec_driver_sql(
            "DROP INDEX uq_payments_one_active_renewal_per_subscription"
        )
        connection.exec_driver_sql("DROP TABLE subscription_events")

        upgrade_renewal_support(connection)
        upgrade_renewal_support(connection)

        inspector = inspect(connection)
        indexes = {index["name"] for index in inspector.get_indexes("payments")}
        tables = set(inspector.get_table_names())

    assert "subscription_events" in tables
    assert "uq_payments_one_active_renewal_per_subscription" in indexes
    engine.dispose()


def test_renewal_migration_upgrades_legacy_payment_table() -> None:
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE users (id CHAR(32) PRIMARY KEY)")
        connection.exec_driver_sql(
            "CREATE TABLE business_accounts (id CHAR(32) PRIMARY KEY)"
        )
        connection.exec_driver_sql(
            "CREATE TABLE subscriptions (id CHAR(32) PRIMARY KEY)"
        )
        connection.exec_driver_sql(
            "CREATE TABLE onboarding_sessions (id CHAR(32) PRIMARY KEY)"
        )
        connection.exec_driver_sql(
            """
            CREATE TABLE payments (
                id CHAR(32) PRIMARY KEY,
                onboarding_id CHAR(32) NOT NULL,
                provider VARCHAR NOT NULL,
                provider_payment_id VARCHAR UNIQUE,
                amount NUMERIC NOT NULL,
                currency VARCHAR NOT NULL,
                status VARCHAR NOT NULL,
                created_at TIMESTAMP NOT NULL,
                paid_at TIMESTAMP,
                attempts INTEGER NOT NULL,
                error_message VARCHAR,
                CONSTRAINT uq_payment_onboarding_id UNIQUE (onboarding_id),
                FOREIGN KEY(onboarding_id) REFERENCES onboarding_sessions(id)
            )
            """
        )

        upgrade_renewal_support(connection)
        upgrade_renewal_support(connection)

        inspector = inspect(connection)
        columns = {
            column["name"]: column
            for column in inspector.get_columns("payments")
        }
        indexes = {index["name"] for index in inspector.get_indexes("payments")}

    assert columns["onboarding_id"]["nullable"] is True
    assert {
        "user_id",
        "business_account_id",
        "subscription_id",
        "idempotency_key",
        "payment_type",
        "confirmation_url",
        "updated_at",
    } <= columns.keys()
    assert "uq_payments_idempotency_key" in indexes
    assert "uq_payments_one_active_renewal_per_subscription" in indexes
    assert {
        "ix_payments_user_id",
        "ix_payments_business_account_id",
        "ix_payments_subscription_id",
        "ix_payments_onboarding_id",
    } <= indexes
    engine.dispose()


@pytest.mark.asyncio
async def test_webhook_verification_compares_status_amount_and_currency() -> None:
    payment = SimpleNamespace(
        provider_payment_id="provider-payment-1",
        status="processing",
        amount=Decimal("1499.00"),
        currency="RUB",
    )
    repository = SimpleNamespace(
        get_by_provider_payment_id=AsyncMock(return_value=payment)
    )
    client = SimpleNamespace(
        get_payment_status=AsyncMock(
            return_value=SimpleNamespace(
                provider_payment_id="provider-payment-1",
                status="paid",
                amount=1499.0,
                currency="RUB",
            )
        )
    )
    service = PaymentService(repository, client)  # type: ignore[arg-type]
    webhook = SimpleNamespace(
        id="provider-payment-1",
        status="succeeded",
        paid=True,
        amount=SimpleNamespace(value="1499.00", currency="RUB"),
    )

    assert await service.verify_payment_data(webhook) is True

    webhook.amount.value = "1498.00"
    assert await service.verify_payment_data(webhook) is False


@pytest.mark.asyncio
async def test_database_allows_payment_history_and_rejects_two_active_attempts() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    sessions = async_sessionmaker(engine, expire_on_commit=False)
    onboarding_id = uuid4()
    async with sessions() as session:
        session.add(
            OnboardingSession(
                id=onboarding_id,
                owner_tg_id=123,
                business_name="Test business",
                working_hours_start=time(9),
                working_hours_end=time(18),
                plan="Pro",
                status="WAITING_PAYMENT",
            )
        )
        session.add_all(
            [
                Payment(
                    onboarding_id=onboarding_id,
                    provider="yookassa",
                    provider_payment_id="canceled-1",
                    amount=Decimal("1499"),
                    currency="RUB",
                    status="canceled",
                ),
                Payment(
                    onboarding_id=onboarding_id,
                    provider="yookassa",
                    provider_payment_id="canceled-2",
                    amount=Decimal("1499"),
                    currency="RUB",
                    status="canceled",
                ),
                Payment(
                    onboarding_id=onboarding_id,
                    provider="yookassa",
                    provider_payment_id="active-1",
                    amount=Decimal("1499"),
                    currency="RUB",
                    status="pending",
                ),
            ]
        )
        await session.commit()

        session.add(
            Payment(
                onboarding_id=onboarding_id,
                provider="yookassa",
                provider_payment_id="active-2",
                amount=Decimal("1499"),
                currency="RUB",
                status="processing",
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()

        await session.rollback()
        repository = PaymentRepository(session)
        await repository.mark_canceled("active-1")
        await session.commit()
        first_attempt = await repository.reserve_attempt(
            PaymentCreate(
                onboarding_id=onboarding_id,
                amount=Decimal("1499"),
                status="processing",
            )
        )
        assert first_attempt.provider_payment_id is None
        await session.commit()
        duplicate_request = await repository.reserve_attempt(
            PaymentCreate(
                onboarding_id=onboarding_id,
                amount=Decimal("1499"),
                status="processing",
            )
        )
        assert duplicate_request.id == first_attempt.id
        await session.rollback()

    await engine.dispose()
