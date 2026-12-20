"""Personal data at rest: key rotation, legacy rows, and re-encryption (#152)."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import uuid
from datetime import date

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_core.config import settings
from cbpupsis_database import pii
from cbpupsis_database.base import Base
from cbpupsis_database.models.users import EmergencyContact, User, UserProfile
from cbpupsis_shared.domains.users import client as users_client
from cbpupsis_shared.domains.users import repository, service
from scripts import pii_keys

OLD_JWT_SECRET = "the-jwt-secret-the-first-release-ran-with-0123"
KEY_A = "00112233445566778899aabbccddeeff0123456789abcdeffedcba9876543210"
KEY_B = "ffeeddccbbaa99887766554433221100f0e1d2c3b4a5968778695a4b3c2d1e0f"
PHONE = "+639171234567"


def use_keys(monkeypatch, key_id: str, key: str, **previous: str) -> None:
    monkeypatch.setattr(settings, "pii_encryption_key_id", key_id)
    monkeypatch.setattr(settings, "pii_encryption_key", SecretStr(key))
    monkeypatch.setattr(
        settings,
        "pii_encryption_previous_keys",
        SecretStr(json.dumps(previous)) if previous else None,
    )


def legacy_envelope(plaintext: str, secret: str = OLD_JWT_SECRET) -> str:
    """Encrypt exactly as the first release did, copied from its source."""
    key = hashlib.sha256(f"cbpupsis:pii-at-rest:v1:{secret}".encode()).digest()
    nonce = secrets.token_bytes(12)
    sealed = AESGCM(key).encrypt(nonce, plaintext.encode(), b"cbpupsis-pii-v1")
    return f"enc:v1:{base64.urlsafe_b64encode(nonce + sealed).decode()}"


class TestEnvelope:
    def test_old_value_still_opens_after_the_key_changes(self, monkeypatch) -> None:
        use_keys(monkeypatch, "a", KEY_A)
        stored = pii.encrypt_pii(PHONE)
        assert stored.startswith("enc:v2:a:")
        assert PHONE not in stored

        use_keys(monkeypatch, "b", KEY_B, a=KEY_A)
        assert pii.decrypt_pii(stored) == PHONE
        assert pii.encrypt_pii(PHONE).startswith("enc:v2:b:")

    def test_first_release_value_opens_with_the_derived_v1_key(
        self, monkeypatch, tmp_path
    ) -> None:
        """The operator script's output is the key those rows need."""
        path = tmp_path / "v1.key"
        assert pii_keys.write_v1_key(f"{OLD_JWT_SECRET}\n", path) == 0
        use_keys(monkeypatch, "k2", KEY_A, v1=path.read_text())
        assert pii.decrypt_pii(legacy_envelope("Ñandú St, Manila")) == (
            "Ñandú St, Manila"
        )

    def test_jwt_secret_does_not_matter(self, monkeypatch) -> None:
        stored = pii.encrypt_pii(PHONE)
        monkeypatch.setattr(settings, "jwt_secret", SecretStr("z" * 48))
        assert pii.decrypt_pii(stored) == PHONE

    def test_plain_text_passes_through(self) -> None:
        for value in ("123 Anonas St", "2003-05-14", "", "enc: not an envelope"):
            assert pii.decrypt_pii(value) == value

    def test_missing_key_raises_and_names_the_key_id_only(self, monkeypatch) -> None:
        use_keys(monkeypatch, "k2", KEY_A)
        with pytest.raises(pii.PiiKeyMissingError, match="'v1'") as caught:
            pii.decrypt_pii(legacy_envelope(PHONE))
        assert PHONE not in str(caught.value)

    @pytest.mark.parametrize(
        "stored",
        ["enc:v3:k2:abcd", "enc:v2:", "enc:v2:k2", "enc:v2:k2:AAAA", "enc:v2:k2:%%%"],
    )
    def test_unreadable_envelopes_raise_and_are_never_returned(
        self, stored: str
    ) -> None:
        with pytest.raises(pii.PiiDecryptionError):
            pii.decrypt_pii(stored)

    def test_wrong_key_under_the_same_id_raises(self, monkeypatch) -> None:
        use_keys(monkeypatch, "k2", KEY_A)
        stored = pii.encrypt_pii(PHONE)
        use_keys(monkeypatch, "k2", KEY_B)
        with pytest.raises(pii.PiiDecryptionError, match="k2"):
            pii.decrypt_pii(stored)

    def test_relabelled_key_id_is_refused(self, monkeypatch) -> None:
        """The key id is authenticated, not only a lookup hint."""
        use_keys(monkeypatch, "a", KEY_A, b=KEY_A)
        stored = pii.encrypt_pii(PHONE)
        with pytest.raises(pii.PiiDecryptionError):
            pii.decrypt_pii(stored.replace("enc:v2:a:", "enc:v2:b:"))


@pytest.fixture
async def people(db: AsyncSession, monkeypatch) -> dict[str, uuid.UUID]:
    """One student per kind of stored row: plain, legacy, k2, mixed, and empty."""
    use_keys(monkeypatch, "k2", KEY_A, v1=pii_keys.derive_v1(OLD_JWT_SECRET))
    rows: dict[str, dict[str, str | None]] = {
        "plain": {
            "birthdate": "2003-05-14",
            "phone_number": PHONE,
            "home_address": "1 Plain St",
        },
        "legacy": {
            "birthdate": legacy_envelope("2003-05-14"),
            "phone_number": legacy_envelope(PHONE),
            "home_address": legacy_envelope("2 Legacy St"),
        },
        "current": {
            "birthdate": pii.encrypt_pii("2003-05-14"),
            "phone_number": pii.encrypt_pii(PHONE),
            "home_address": pii.encrypt_pii("3 Current St"),
        },
        "mixed": {
            "birthdate": pii.encrypt_pii("2003-05-14"),
            "phone_number": PHONE,
            "home_address": legacy_envelope("4 Mixed St"),
        },
        "empty": {"birthdate": None, "phone_number": None, "home_address": None},
    }
    ids: dict[str, uuid.UUID] = {}
    for name, stored in rows.items():
        user = User(email=f"{name}@example.com", password_hash="x")
        db.add(user)
        await db.flush()
        db.add(UserProfile(user_id=user.id, first_name=name, last_name="Test"))
        contact = EmergencyContact(
            user_id=user.id,
            contact_name="Contact",
            relationship="Mother",
            phone_number=PHONE,
        )
        db.add(contact)
        await db.flush()
        await db.execute(
            text(
                "UPDATE user_profiles SET birthdate = :birthdate, "
                "phone_number = :phone_number, home_address = :home_address "
                "WHERE user_id = :id"
            ),
            {**stored, "id": user.id.hex},
        )
        if stored["phone_number"] is not None:
            await db.execute(
                text("UPDATE emergency_contacts SET phone_number = :p WHERE id = :id"),
                {"p": stored["phone_number"], "id": contact.id.hex},
            )
        ids[name] = user.id
    await db.commit()
    db.expunge_all()
    return ids


async def _stored(db: AsyncSession) -> list[str]:
    values: list[str] = []
    for query in (
        "SELECT birthdate, personal_email, phone_number, home_address, "
        "current_address FROM user_profiles",
        "SELECT phone_number, email, address FROM emergency_contacts",
    ):
        for row in (await db.execute(text(query))).all():
            values.extend(value for value in row if value is not None)
    return values


async def _read(db: AsyncSession) -> dict[str, tuple[object, ...]]:
    db.expunge_all()
    rows = await db.execute(
        select(UserProfile, EmergencyContact).join(
            EmergencyContact, EmergencyContact.user_id == UserProfile.user_id
        )
    )
    return {
        profile.first_name: (
            profile.birthdate,
            profile.phone_number,
            profile.home_address,
            contact.phone_number,
        )
        for profile, contact in rows.all()
    }


EXPECTED = {
    "plain": (date(2003, 5, 14), PHONE, "1 Plain St", PHONE),
    "legacy": (date(2003, 5, 14), PHONE, "2 Legacy St", PHONE),
    "current": (date(2003, 5, 14), PHONE, "3 Current St", PHONE),
    "mixed": (date(2003, 5, 14), PHONE, "4 Mixed St", PHONE),
    "empty": (None, None, None, PHONE),
}


class TestReencrypt:
    def test_every_encrypted_column_is_covered(self) -> None:
        """A new encrypted column in another table must join the job."""
        encrypted = {
            table.name
            for table in Base.metadata.tables.values()
            for column in table.columns
            if isinstance(column.type, pii.EncryptedString | pii.EncryptedDate)
        }
        assert encrypted == {table.name for table, _ in repository.ENCRYPTED_TABLES}

    async def test_converts_plain_and_legacy_rows_and_is_idempotent(
        self, db: AsyncSession, people, monkeypatch, caplog
    ) -> None:
        monkeypatch.setattr(service, "PII_BATCH_SIZE", 2)
        assert await _read(db) == EXPECTED

        with caplog.at_level(logging.INFO):
            changed = await users_client.reencrypt_pii(db)
        # Profiles plain, legacy, and mixed, and the contacts of the same three.
        assert changed == 6
        assert PHONE not in caplog.text

        stored = await _stored(db)
        assert len(stored) == 17
        assert all(value.startswith("enc:v2:k2:") for value in stored)
        assert await _read(db) == EXPECTED

        assert await users_client.reencrypt_pii(db) == 0
        assert await _stored(db) == stored

        # With every row converted, the old key can go.
        use_keys(monkeypatch, "k2", KEY_A)
        assert await _read(db) == EXPECTED

    async def test_rotates_to_a_second_new_key(
        self, db: AsyncSession, people, monkeypatch
    ) -> None:
        await users_client.reencrypt_pii(db)
        use_keys(monkeypatch, "k3", KEY_B, k2=KEY_A)
        assert await _read(db) == EXPECTED
        assert await users_client.reencrypt_pii(db) == 9
        assert await users_client.count_pii_by_key(db) == ({"k3": 17}, 0)
        use_keys(monkeypatch, "k3", KEY_B)
        assert await _read(db) == EXPECTED

    async def test_an_underscore_in_the_key_id_is_not_a_wildcard(
        self, db: AsyncSession, people, monkeypatch
    ) -> None:
        """Rows under ``k-1`` are stale when the current id is ``k_1``."""
        v1 = pii_keys.derive_v1(OLD_JWT_SECRET)
        use_keys(monkeypatch, "k-1", KEY_A, k2=KEY_A, v1=v1)
        await users_client.reencrypt_pii(db)
        use_keys(monkeypatch, "k_1", KEY_B, **{"k-1": KEY_A})
        await users_client.reencrypt_pii(db)
        assert await users_client.count_pii_by_key(db) == ({"k_1": 17}, 0)

    async def test_unreadable_rows_are_left_alone_and_the_rest_converted(
        self, db: AsyncSession, people, monkeypatch
    ) -> None:
        before = [v for v in await _stored(db) if v.startswith("enc:v1:")]
        use_keys(monkeypatch, "k2", KEY_A)
        with pytest.raises(pii.PiiDecryptionError, match="v1") as caught:
            await users_client.reencrypt_pii(db)
        assert "5 stored" in str(caught.value)

        after = await _stored(db)
        assert [v for v in after if v.startswith("enc:v1:")] == before
        assert all(v.startswith("enc:") for v in after)

        # Adding the key later finishes the job with nothing lost.
        use_keys(monkeypatch, "k2", KEY_A, v1=pii_keys.derive_v1(OLD_JWT_SECRET))
        await users_client.reencrypt_pii(db)
        assert await _read(db) == EXPECTED

    async def test_a_value_changed_meanwhile_is_not_overwritten(
        self, db: AsyncSession, people, monkeypatch
    ) -> None:
        original = repository.replace_encrypted_values
        newer = "+639990001111"

        async def edit_first(db, table, key, row_id, **values):
            if table.name == "user_profiles" and row_id == people["legacy"]:
                await db.execute(
                    text(
                        "UPDATE user_profiles SET phone_number = :p WHERE user_id = :i"
                    ),
                    {"p": pii.encrypt_pii(newer), "i": row_id.hex},
                )
            return await original(db, table, key, row_id, **values)

        monkeypatch.setattr(repository, "replace_encrypted_values", edit_first)
        assert await users_client.reencrypt_pii(db) == 5
        assert (await _read(db))["legacy"][1] == newer

        monkeypatch.setattr(repository, "replace_encrypted_values", original)
        assert await users_client.reencrypt_pii(db) == 1
        assert (await _read(db))["legacy"] == (
            date(2003, 5, 14),
            newer,
            "2 Legacy St",
            PHONE,
        )

    async def test_count_reports_each_key_and_what_cannot_be_read(
        self, db: AsyncSession, people, monkeypatch
    ) -> None:
        counts, unreadable = await users_client.count_pii_by_key(db)
        assert unreadable == 0
        assert counts == {"plain": 6, "v1": 5, "k2": 6}
        use_keys(monkeypatch, "k2", KEY_B)
        _, unreadable = await users_client.count_pii_by_key(db)
        assert unreadable == 11
