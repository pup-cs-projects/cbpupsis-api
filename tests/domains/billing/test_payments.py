"""US-FIN-002 acceptance coverage without a live database or gateway."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from ipaddress import ip_address
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from cbpupsis_api_student.domains.payments.exports import _format_paid_at, receipt_pdf
from cbpupsis_api_student.main import app as student_app
from cbpupsis_core.config import settings
from cbpupsis_database.base import Base
from cbpupsis_database.models.academics import AcademicTerm
from cbpupsis_database.models.audit import AuditEntry
from cbpupsis_database.models.billing import (
    Payment,
    PaymentWebhookEvent,
    StudentBillingAccount,
)
from cbpupsis_database.models.curriculum import Program
from cbpupsis_database.models.users import StudentProfile, User
from cbpupsis_shared.domains.auth.exceptions import ResourceNotFoundError
from cbpupsis_shared.domains.billing import account as account_service
from cbpupsis_shared.domains.billing import service
from cbpupsis_shared.domains.billing.constants import (
    PAYMENT_FAILED,
    PAYMENT_PAID,
    PAYMENT_PENDING,
)
from cbpupsis_shared.domains.billing.exceptions import (
    AmountExceedsBalanceError,
    IdempotencyKeyRequiredError,
    PaymentInProgressError,
)
from cbpupsis_shared.domains.billing.provider import (
    GatewayCreateResult,
    GatewayRejected,
    GatewayState,
    GatewayStatusResult,
    GatewayTimedOut,
)
from cbpupsis_shared.domains.billing.schemas import XenditWebhook


class FakeGateway:
    def __init__(self) -> None:
        self.create_calls = 0
        self.status_calls = 0
        self.create_error: Exception | None = None
        self.status = GatewayStatusResult(GatewayState.PENDING)
        self.entered: asyncio.Event | None = None
        self.release: asyncio.Event | None = None
        self.last_create_kwargs: dict | None = None

    async def create_session(self, **kwargs) -> GatewayCreateResult:
        self.create_calls += 1
        self.last_create_kwargs = kwargs
        if self.entered is not None:
            self.entered.set()
        if self.release is not None:
            await self.release.wait()
        if self.create_error is not None:
            raise self.create_error
        return GatewayCreateResult(
            session_id=f"session-{self.create_calls}",
            checkout_url=f"https://checkout.example/{self.create_calls}",
        )

    async def get_status(self, **_kwargs) -> GatewayStatusResult:
        self.status_calls += 1
        return self.status


async def _billing_account(
    db: AsyncSession, *, gross: Decimal = Decimal("1000.00")
) -> tuple[User, StudentBillingAccount]:
    user = User(
        id=uuid.uuid4(),
        email=f"{uuid.uuid4()}@example.com",
        password_hash="!fixture",
        full_name="Payment Student",
    )
    now = datetime.now(UTC)
    year = 2000 + uuid.uuid4().int % 5000
    term = AcademicTerm(
        id=uuid.uuid4(),
        academic_year=f"{year}-{year + 1}",
        semester="FIRST",
        term_type="REGULAR",
        start_date=date(2026, 1, 1),
        end_date=date(2026, 5, 1),
        regular_enrollment_start=now,
        regular_enrollment_end=now,
        add_drop_deadline=now,
        grade_submission_deadline=now,
    )
    account = StudentBillingAccount(
        id=uuid.uuid4(),
        student_id=user.id,
        academic_term_id=term.id,
        gross_amount=gross,
        fhe_subsidy_amount=Decimal("0.00"),
        amount_paid=Decimal("0.00"),
        due_date=date(2026, 6, 1),
    )
    db.add_all([user, term, account])
    await db.commit()
    await db.refresh(account)
    return user, account


async def _create(db, user, gateway, *, key="key-1", amount="100.00"):
    return await service.create_payment(
        db,
        student_id=user.id,
        customer_email=user.email,
        idempotency_key=key,
        amount=Decimal(amount),
        client_ip="198.51.100.4",
        request_id="request-1",
        gateway=gateway,
    )


@pytest.mark.asyncio
async def test_ac_fin_002_1_creates_one_hosted_checkout(db):
    user, _account = await _billing_account(db)
    gateway = FakeGateway()

    result = await _create(db, user, gateway)

    assert result.status_code == 201
    assert result.body["state"] == PAYMENT_PENDING
    assert result.body["checkoutUrl"].startswith("https://checkout.example/")
    assert gateway.create_calls == 1
    assert gateway.last_create_kwargs is not None
    stored = await db.scalar(select(Payment))
    customer = gateway.last_create_kwargs["customer"]
    assert customer.reference_id == stored.id.hex
    assert customer.email == user.email
    assert customer.given_names == "Payment"
    assert customer.surname == "Student"
    assert stored.idempotency_key == "key-1"
    assert stored.amount == Decimal("100.00")


@pytest.mark.asyncio
async def test_ac_fin_002_1_requires_nonempty_idempotency_key(db):
    user, _account = await _billing_account(db)
    with pytest.raises(IdempotencyKeyRequiredError) as failure:
        await _create(db, user, FakeGateway(), key="  ")
    assert failure.value.code == "IDEMPOTENCY_KEY_REQUIRED"


@pytest.mark.asyncio
async def test_ac_fin_002_2_replays_finished_key_byte_for_byte(db):
    user, _account = await _billing_account(db)
    gateway = FakeGateway()
    first = await _create(db, user, gateway)
    second = await _create(db, user, gateway)
    assert second == first
    assert gateway.create_calls == 1


@pytest.mark.asyncio
async def test_ac_fin_002_3_and_4_concurrent_key_is_in_progress_exactly_once():
    database = Path.cwd() / f".test-payments-{uuid.uuid4().hex}.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{database}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with sessions() as setup:
        user, _account = await _billing_account(setup, gross=Decimal("1000.00"))

    gateway = FakeGateway()
    for index in range(100):
        gateway.entered = asyncio.Event()
        gateway.release = asyncio.Event()
        async with sessions() as first_db, sessions() as rival_db:
            first = asyncio.create_task(
                _create(first_db, user, gateway, key=f"race-{index}", amount="1.00")
            )
            await asyncio.wait_for(gateway.entered.wait(), timeout=2)
            with pytest.raises(PaymentInProgressError):
                await _create(
                    rival_db, user, gateway, key=f"race-{index}", amount="1.00"
                )
            await rival_db.rollback()
            gateway.release.set()
            assert (await first).status_code == 201

    async with sessions() as verify:
        count = await verify.scalar(select(func.count()).select_from(Payment))
    assert count == 100
    assert gateway.create_calls == 100
    await engine.dispose()
    database.unlink()


@pytest.mark.asyncio
async def test_ac_fin_002_refuses_amount_above_unreserved_balance(db):
    user, _account = await _billing_account(db, gross=Decimal("50.00"))
    with pytest.raises(AmountExceedsBalanceError) as failure:
        await _create(db, user, FakeGateway(), amount="50.01")
    assert failure.value.code == "AMOUNT_EXCEEDS_BALANCE"


@pytest.mark.asyncio
async def test_ac_fin_002_10_gateway_rejection_is_stable_and_replay_safe(db):
    user, _account = await _billing_account(db)
    gateway = FakeGateway()
    gateway.create_error = GatewayRejected("CHANNEL_UNAVAILABLE")
    first = await _create(db, user, gateway)
    second = await _create(db, user, gateway)
    assert first == second
    assert first.status_code == 502
    assert first.body["code"] == "PAYMENT_GATEWAY_ERROR"
    assert first.body["reason"] == "CHANNEL_UNAVAILABLE"
    assert gateway.create_calls == 1


@pytest.mark.asyncio
async def test_ac_fin_002_timeout_stays_pending_and_replays_504(db):
    user, _account = await _billing_account(db)
    gateway = FakeGateway()
    gateway.create_error = GatewayTimedOut()
    first = await _create(db, user, gateway)
    second = await _create(db, user, gateway)
    stored = await db.scalar(select(Payment))
    assert first == second
    assert first.status_code == 504
    assert first.body["code"] == "PAYMENT_GATEWAY_TIMEOUT"
    assert stored.payment_status == PAYMENT_PENDING
    assert gateway.create_calls == 1


def test_ac_fin_002_5_rejects_bad_token_and_stale_webhook(monkeypatch):
    monkeypatch.setattr(
        settings, "xendit_webhook_verification_token", SecretStr("known-token")
    )
    assert service.valid_webhook_token("bad-token") is False
    assert service.valid_webhook_token("known-token") is True
    stale = datetime.now(UTC) - timedelta(
        seconds=settings.xendit_webhook_tolerance_seconds + 1
    )
    assert service.webhook_timestamp_is_fresh(stale) is False


@pytest.mark.asyncio
async def test_ac_fin_002_6_and_9_duplicate_webhook_settles_and_audits_once(db):
    user, account = await _billing_account(db)
    result = await _create(db, user, FakeGateway())
    payment_id = uuid.UUID(result.body["paymentId"])
    payment = await db.get(Payment, payment_id)
    webhook = XenditWebhook.model_validate(
        {
            "event": "payment_session.completed",
            "created": datetime.now(UTC),
            "data": {
                "reference_id": payment.merchant_reference,
                "payment_session_id": payment.gateway_session_id,
                "payment_id": "xendit-payment-1",
            },
        }
    )

    assert await service.process_xendit_webhook(
        db, webhook_id="webhook-1", webhook=webhook
    )
    assert not await service.process_xendit_webhook(
        db, webhook_id="webhook-1", webhook=webhook
    )
    await db.refresh(account)
    await db.refresh(payment)
    assert account.amount_paid == Decimal("100.00")
    assert payment.payment_status == PAYMENT_PAID
    assert await db.scalar(select(func.count()).select_from(PaymentWebhookEvent)) == 1
    audit = await db.scalar(select(AuditEntry))
    assert audit.payload["gatewayReference"] == "xendit-payment-1"
    assert audit.payload["amount"] == "100.00"
    assert audit.payload["actor"] == "xendit_webhook"
    assert audit.payload["timestamp"].endswith("+08:00")
    assert audit.payload["clientIp"] == "198.51.100.4"


@pytest.mark.asyncio
async def test_ac_fin_002_7_reconciliation_run_key_cannot_settle_twice(db, monkeypatch):
    monkeypatch.setattr(settings, "payment_reconciliation_pending_seconds", 30)
    user, account = await _billing_account(db)
    create_gateway = FakeGateway()
    create_gateway.create_error = GatewayTimedOut()
    await _create(db, user, create_gateway)
    payment = await db.scalar(select(Payment))
    payment.created_at = datetime.now(UTC) - timedelta(minutes=5)
    await db.commit()
    gateway = FakeGateway()
    gateway.status = GatewayStatusResult(
        GatewayState.PAID, gateway_reference="reconciled-payment-1"
    )

    first = await service.reconcile_payments(
        db, run_key="eventbridge-1", gateway=gateway
    )
    second = await service.reconcile_payments(
        db, run_key="eventbridge-1", gateway=gateway
    )
    await db.refresh(account)
    assert first == second
    assert first.settled == 1
    assert account.amount_paid == Decimal("100.00")
    assert gateway.status_calls == 1


@pytest.mark.asyncio
async def test_ac_fin_002_receipt_is_pdf_and_foreign_ids_are_hidden(db):
    user, _account = await _billing_account(db)
    other = User(
        id=uuid.uuid4(),
        email=f"{uuid.uuid4()}@example.com",
        password_hash="!fixture",
    )
    db.add(other)
    await db.commit()
    result = await _create(db, user, FakeGateway())
    payment_id = uuid.UUID(result.body["paymentId"])
    await service.settle_payment(
        db,
        payment_id=payment_id,
        gateway_reference="paid-1",
        source="reconciliation",
    )
    payment = await service.get_receipt_payment(
        db, student_id=user.id, payment_id=payment_id
    )
    assert receipt_pdf(payment).startswith(b"%PDF-")
    with pytest.raises(ResourceNotFoundError):
        await service.read_payment(db, student_id=other.id, payment_id=payment_id)
    forbidden = {"card", "pan", "cvv", "expiry"}
    assert not any(
        word in column.name.lower()
        for column in Payment.__table__.columns
        for word in forbidden
    )


def test_ac_fin_002_openapi_documents_routes_header_and_six_codes():
    paths = student_app.openapi()["paths"]
    create = paths["/api/v1/student/payments"]["post"]
    header = next(
        parameter
        for parameter in create["parameters"]
        if parameter["name"] == "Idempotency-Key"
    )
    assert header["required"] is True
    assert create["responses"]["201"]["content"]["application/json"]["schema"]
    documented = {
        create["responses"][status]["description"]
        for status in ("400", "409", "422", "502", "504")
    }
    documented.add(
        paths["/api/v1/public/payments/webhooks/xendit"]["post"]["responses"]["401"][
            "description"
        ]
    )
    assert documented == {
        "IDEMPOTENCY_KEY_REQUIRED",
        "PAYMENT_IN_PROGRESS",
        "AMOUNT_EXCEEDS_BALANCE",
        "PAYMENT_GATEWAY_ERROR",
        "PAYMENT_GATEWAY_TIMEOUT",
        "WEBHOOK_SIGNATURE_INVALID",
    }
    assert "security" not in paths["/api/v1/public/payments/webhooks/xendit"]["post"]


@pytest.mark.asyncio
async def test_ac_fin_002_settle_stringifies_ipaddress_client_ip(db):
    user, account = await _billing_account(db)
    payment = Payment(
        billing_account_id=account.id,
        student_id=user.id,
        idempotency_key="ip-obj-1",
        merchant_reference="cbp-ip-obj-1",
        amount=Decimal("25.00"),
        payment_status=PAYMENT_PENDING,
    )
    db.add(payment)
    await db.flush()
    payment_proxy = SimpleNamespace(
        id=payment.id,
        billing_account_id=payment.billing_account_id,
        student_id=payment.student_id,
        amount=payment.amount,
        payment_status=payment.payment_status,
        gateway_reference="py-ip-1",
        receipt_number=None,
        paid_at=None,
        initiated_ip=ip_address("198.51.100.4"),
    )
    assert await service._settle_locked(db, payment_proxy, source="xendit_webhook")
    await db.commit()
    audit = await db.scalar(select(AuditEntry))
    assert audit.payload["clientIp"] == "198.51.100.4"


@pytest.mark.asyncio
async def test_ac_fin_002_payment_history_handles_pending_without_gateway_ref(db):
    user, _account = await _billing_account(db)
    program = Program(
        code="FIN107",
        name="Pending History Program",
        department="Computer Science",
        total_units_required=Decimal("140"),
    )
    db.add(program)
    await db.flush()
    db.add(
        StudentProfile(
            user_id=user.id,
            student_number="2026-00107-PG-0",
            program_id=program.id,
            year_level=1,
        )
    )
    await db.commit()

    created = await _create(db, user, FakeGateway())
    payment_id = uuid.UUID(created.body["paymentId"])
    history = await account_service.read_payments(db, user.id)
    assert len(history) == 1
    assert history[0].status == PAYMENT_PENDING
    assert history[0].reference == f"cbp-{payment_id.hex}"


def test_ac_fin_002_receipt_paid_at_formats_in_readable_utc8():
    paid_utc = datetime(2026, 11, 18, 12, 51, 43, tzinfo=UTC)
    assert _format_paid_at(paid_utc) == "November 18, 2026 at 8:51 PM (UTC+8)"
    assert _format_paid_at(None) == "Pending"


@pytest.mark.asyncio
async def test_ac_fin_002_2_http_replay_is_byte_identical_after_jsonb_reordering(
    db, monkeypatch
):
    import httpx
    from sqlalchemy import update

    from cbpupsis_api_student.domains.student_auth.dependencies import (
        require_student_session,
    )
    from cbpupsis_database.session import get_db
    from cbpupsis_shared.domains.auth.dependencies import CurrentUser, get_current_user
    from cbpupsis_shared.domains.billing import client as billing_client
    from cbpupsis_shared.domains.iam import service as iam_service

    async def reorder_like_jsonb(idempotency_key: str) -> list[str]:
        stored = await db.scalar(
            select(Payment).where(Payment.idempotency_key == idempotency_key)
        )
        assert stored is not None and stored.response_body is not None
        reordered = dict(
            sorted(
                stored.response_body.items(),
                key=lambda item: (len(item[0]), item[0]),
            )
        )
        # Explicit UPDATE + expire_all: Python dict equality ignores key order,
        # so ORM attribute assignment alone would be skipped as unchanged.
        await db.execute(
            update(Payment)
            .where(Payment.id == stored.id)
            .values(response_body=reordered)
        )
        await db.commit()
        db.expire(stored)
        reloaded = await db.scalar(
            select(Payment).where(Payment.idempotency_key == idempotency_key)
        )
        assert reloaded is not None and reloaded.response_body is not None
        return list(reloaded.response_body.keys())

    user, _account = await _billing_account(db, gross=Decimal("1000.00"))
    gateway = FakeGateway()
    monkeypatch.setattr(billing_client, "XenditGateway", lambda: gateway)

    async def allow_payments(*_args, **_kwargs):
        return {"CreatePayment", "ReadPayment"}

    monkeypatch.setattr(iam_service, "get_effective_permissions", allow_payments)

    async def override_db():
        yield db

    overrides = student_app.dependency_overrides
    previous = dict(overrides)
    overrides[get_db] = override_db
    principal = CurrentUser(id=user.id, email=user.email, role="student")
    overrides[get_current_user] = lambda: principal
    overrides[require_student_session] = lambda: principal

    try:
        transport = httpx.ASGITransport(app=student_app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            # AC-FIN-002.2: 201 replay remains byte-for-byte identical even when
            # PostgreSQL JSONB returns stored keys sorted by (len(key), key).
            first_201 = await client.post(
                "/api/v1/student/payments",
                headers={"Idempotency-Key": "jsonb-201", "X-Request-ID": "req-201-a"},
                json={"amount": "100.00"},
            )
            assert first_201.status_code == 201
            assert await reorder_like_jsonb("jsonb-201") == [
                "state",
                "paymentId",
                "checkoutUrl",
            ]

            replay_201 = await client.post(
                "/api/v1/student/payments",
                headers={"Idempotency-Key": "jsonb-201", "X-Request-ID": "req-201-b"},
                json={"amount": "100.00"},
            )
            assert replay_201.status_code == 201
            assert replay_201.content == first_201.content
            assert replay_201.headers["X-Request-ID"] == "req-201-b"

            # AC-FIN-002.10: 502 replay preserves original request_id in body and
            # remains byte-for-byte identical after PostgreSQL JSONB reordering.
            gateway.create_error = GatewayRejected("Xendit payments are not configured")
            first_502 = await client.post(
                "/api/v1/student/payments",
                headers={"Idempotency-Key": "jsonb-502", "X-Request-ID": "req-502-a"},
                json={"amount": "100.00"},
            )
            assert first_502.status_code == 502
            assert await reorder_like_jsonb("jsonb-502") == [
                "code",
                "detail",
                "reason",
                "status",
                "message",
                "request_id",
            ]

            replay_502 = await client.post(
                "/api/v1/student/payments",
                headers={"Idempotency-Key": "jsonb-502", "X-Request-ID": "req-502-b"},
                json={"amount": "100.00"},
            )
            assert replay_502.status_code == 502
            assert replay_502.content == first_502.content
            assert replay_502.json()["request_id"] == "req-502-a"
            assert replay_502.headers["X-Request-ID"] == "req-502-b"

            # 504 timeout replay also stays byte-for-byte identical
            # and retains the original request_id in the body.
            gateway.create_error = GatewayTimedOut()
            first_504 = await client.post(
                "/api/v1/student/payments",
                headers={"Idempotency-Key": "jsonb-504", "X-Request-ID": "req-504-a"},
                json={"amount": "100.00"},
            )
            assert first_504.status_code == 504
            assert await reorder_like_jsonb("jsonb-504") == [
                "code",
                "detail",
                "status",
                "message",
                "request_id",
            ]

            replay_504 = await client.post(
                "/api/v1/student/payments",
                headers={"Idempotency-Key": "jsonb-504", "X-Request-ID": "req-504-b"},
                json={"amount": "100.00"},
            )
            assert replay_504.status_code == 504
            assert replay_504.content == first_504.content
            assert replay_504.json()["request_id"] == "req-504-a"
            assert replay_504.headers["X-Request-ID"] == "req-504-b"
            assert gateway.create_calls == 3
    finally:
        overrides.clear()
        overrides.update(previous)


@contextlib.asynccontextmanager
async def _student_http(db, user, monkeypatch, gateway):
    """Drive the student app over HTTP with a fake gateway and one session."""
    from cbpupsis_api_student.domains.student_auth.dependencies import (
        require_student_session,
    )
    from cbpupsis_database.session import get_db
    from cbpupsis_shared.domains.auth.dependencies import CurrentUser, get_current_user
    from cbpupsis_shared.domains.billing import client as billing_client
    from cbpupsis_shared.domains.iam import service as iam_service

    monkeypatch.setattr(billing_client, "XenditGateway", lambda: gateway)
    monkeypatch.setattr(
        settings, "xendit_webhook_verification_token", SecretStr("known-token")
    )

    async def allow_payments(*_args, **_kwargs):
        return {"CreatePayment", "ReadPayment"}

    monkeypatch.setattr(iam_service, "get_effective_permissions", allow_payments)

    async def override_db():
        yield db

    overrides = student_app.dependency_overrides
    previous = dict(overrides)
    overrides[get_db] = override_db
    principal = CurrentUser(id=user.id, email=user.email, role="student")
    overrides[get_current_user] = lambda: principal
    overrides[require_student_session] = lambda: principal
    try:
        transport = httpx.ASGITransport(app=student_app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            yield client
    finally:
        overrides.clear()
        overrides.update(previous)


def _webhook_body(payment: Payment, *, created: datetime | None = None) -> dict:
    return {
        "event": "payment_session.completed",
        "created": (created or datetime.now(UTC)).isoformat(),
        "data": {
            "reference_id": payment.merchant_reference,
            "payment_session_id": payment.gateway_session_id,
            "payment_id": "xendit-payment-http-1",
        },
    }


WEBHOOK_PATH = "/api/v1/public/payments/webhooks/xendit"


@pytest.mark.asyncio
async def test_ac_fin_002_5_http_bad_or_stale_webhook_is_401_and_changes_nothing(
    db, monkeypatch, caplog
):
    user, account = await _billing_account(db)
    result = await _create(db, user, FakeGateway())
    payment = await db.get(Payment, uuid.UUID(result.body["paymentId"]))

    caplog.set_level(logging.WARNING)
    async with _student_http(db, user, monkeypatch, FakeGateway()) as client:
        wrong = await client.post(
            WEBHOOK_PATH,
            headers={"x-callback-token": "wrong-token"},
            json=_webhook_body(payment),
        )
        missing = await client.post(WEBHOOK_PATH, json=_webhook_body(payment))
        stale_at = datetime.now(UTC) - timedelta(
            seconds=settings.xendit_webhook_tolerance_seconds + 60
        )
        stale = await client.post(
            WEBHOOK_PATH,
            headers={"x-callback-token": "known-token"},
            json=_webhook_body(payment, created=stale_at),
        )

    for response in (wrong, missing, stale):
        assert response.status_code == 401
        assert response.json()["code"] == "WEBHOOK_SIGNATURE_INVALID"
    messages = [record.getMessage() for record in caplog.records]
    assert "payment.webhook_signature_invalid" in messages
    assert "payment.webhook_timestamp_invalid" in messages
    await db.refresh(account)
    await db.refresh(payment)
    assert account.amount_paid == Decimal("0.00")
    assert payment.payment_status == PAYMENT_PENDING
    assert await db.scalar(select(func.count()).select_from(PaymentWebhookEvent)) == 0
    assert await db.scalar(select(func.count()).select_from(AuditEntry)) == 0


@pytest.mark.asyncio
async def test_ac_fin_002_6_http_duplicate_webhook_answers_200_and_settles_once(
    db, monkeypatch, caplog
):
    user, account = await _billing_account(db)
    result = await _create(db, user, FakeGateway())
    payment = await db.get(Payment, uuid.UUID(result.body["paymentId"]))
    body = _webhook_body(payment)

    caplog.set_level(logging.INFO)
    async with _student_http(db, user, monkeypatch, FakeGateway()) as client:
        first = await client.post(
            WEBHOOK_PATH, headers={"x-callback-token": "known-token"}, json=body
        )
        second = await client.post(
            WEBHOOK_PATH, headers={"x-callback-token": "known-token"}, json=body
        )

    assert first.status_code == 200
    assert first.json() == {"received": True, "duplicate": False}
    assert second.status_code == 200
    assert second.json() == {"received": True, "duplicate": True}
    assert "payment.webhook_duplicate" in [r.getMessage() for r in caplog.records]
    await db.refresh(account)
    assert account.amount_paid == Decimal("100.00")
    assert await db.scalar(select(func.count()).select_from(AuditEntry)) == 1


@pytest.mark.asyncio
async def test_ac_fin_002_8_reconciliation_closes_failed_attempt_balance_unchanged(
    db, monkeypatch
):
    monkeypatch.setattr(settings, "payment_reconciliation_pending_seconds", 30)
    user, account = await _billing_account(db)
    create_gateway = FakeGateway()
    create_gateway.create_error = GatewayTimedOut()
    await _create(db, user, create_gateway)
    payment = await db.scalar(select(Payment))
    payment.created_at = datetime.now(UTC) - timedelta(minutes=5)
    await db.commit()
    gateway = FakeGateway()
    gateway.status = GatewayStatusResult(GatewayState.FAILED, reason="EXPIRED")

    first = await service.reconcile_payments(db, run_key="run-failed", gateway=gateway)
    second = await service.reconcile_payments(
        db, run_key="run-failed-2", gateway=gateway
    )

    await db.refresh(account)
    await db.refresh(payment)
    assert first.failed == 1
    assert second.processed == 0
    assert payment.payment_status == PAYMENT_FAILED
    assert payment.failure_reason == "EXPIRED"
    assert account.amount_paid == Decimal("0.00")
    assert await db.scalar(select(func.count()).select_from(AuditEntry)) == 0


@pytest.mark.asyncio
async def test_ac_fin_002_9_settlement_audit_records_old_and_new_balance(db):
    user, _account = await _billing_account(db, gross=Decimal("1000.00"))
    result = await _create(db, user, FakeGateway(), amount="250.00")
    payment_id = uuid.UUID(result.body["paymentId"])

    assert await service.settle_payment(
        db,
        payment_id=payment_id,
        gateway_reference="paid-audit-1",
        source="reconciliation",
    )

    audits = (await db.scalars(select(AuditEntry))).all()
    assert len(audits) == 1
    audit = audits[0]
    assert audit.prior_state == {"balance": "1000.00"}
    assert audit.new_state == {"balance": "750.00"}
    assert audit.payload["gatewayReference"] == "paid-audit-1"
    assert audit.payload["amount"] == "250.00"
    assert audit.payload["actor"] == "reconciliation"
    assert audit.payload["timestamp"].endswith("+08:00")
    assert audit.payload["clientIp"] == "198.51.100.4"
    assert audit.actor_id == user.id


@pytest.mark.asyncio
async def test_ac_fin_002_10_failed_payment_shows_reason_and_student_can_retry(
    db, monkeypatch
):
    user, account = await _billing_account(db, gross=Decimal("500.00"))
    gateway = FakeGateway()
    gateway.create_error = GatewayRejected("CHANNEL_UNAVAILABLE")

    async with _student_http(db, user, monkeypatch, gateway) as client:
        rejected = await client.post(
            "/api/v1/student/payments",
            headers={"Idempotency-Key": "fail-1"},
            json={"amount": "500.00"},
        )
        failed = await db.scalar(
            select(Payment).where(Payment.idempotency_key == "fail-1")
        )
        detail = await client.get(f"/api/v1/student/payments/{failed.id}")

        gateway.create_error = None
        retried = await client.post(
            "/api/v1/student/payments",
            headers={"Idempotency-Key": "fail-2"},
            json={"amount": "500.00"},
        )

    assert rejected.status_code == 502
    assert rejected.json()["reason"] == "CHANNEL_UNAVAILABLE"
    assert detail.status_code == 200
    assert detail.json()["state"] == PAYMENT_FAILED
    assert detail.json()["failureReason"] == "CHANNEL_UNAVAILABLE"
    assert detail.json()["amount"] == "500.00"
    await db.refresh(account)
    assert account.amount_paid == Decimal("0.00")
    assert retried.status_code == 201
    assert retried.json()["state"] == PAYMENT_PENDING
    assert gateway.create_calls == 2
