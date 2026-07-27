"""Durable participant-consent and source-authorization control plane."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from hermano_agents.clock import Clock, require_utc
from hermano_agents.event_log import IdempotencyConflict, SQLiteRoomEventLog


class PolicyDenied(RuntimeError):
    """A consent or source-authorization check denied processing."""


@dataclass(frozen=True)
class ParticipantConsent:
    consent_id: str
    room_id: str
    hermano_id: str
    consent_version: str
    purposes: tuple[str, ...]
    data_categories: tuple[str, ...]
    audiences: tuple[str, ...]
    granted_at: datetime
    revoked_at: datetime | None = None

    @property
    def active(self) -> bool:
        return self.revoked_at is None


@dataclass(frozen=True)
class SourceAuthorization:
    authorization_id: str
    room_id: str
    policy_version: str
    purposes: tuple[str, ...]
    sensitivities: tuple[str, ...]
    granted_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None = None

    @property
    def active(self) -> bool:
        return self.revoked_at is None


@dataclass(frozen=True)
class PersonalClaimAuthorization:
    claim_id: str
    room_id: str
    hermano_id: str
    consent_version: str
    claim_text: str
    provenance_id: str
    source_authorization_id: str
    policy_version: str
    purposes: tuple[str, ...]
    granted_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None = None

    @property
    def active(self) -> bool:
        return self.revoked_at is None


class PolicyRegistry:
    """Append-only policy records projected into current authorization state."""

    def __init__(self, event_log: SQLiteRoomEventLog, clock: Clock) -> None:
        self._event_log = event_log
        self._clock = clock

    def grant_consent(
        self,
        room_id: str,
        *,
        hermano_id: str,
        consent_version: str,
        purposes: Iterable[str],
        data_categories: Iterable[str],
        audiences: Iterable[str],
        idempotency_key: str,
    ) -> ParticipantConsent:
        payload = {
            "purposes": list(_values(purposes, "purposes")),
            "data_categories": list(_values(data_categories, "data_categories")),
            "audiences": list(_values(audiences, "audiences")),
        }
        self._append(
            room_id=room_id,
            kind="participant_consent.granted",
            subject_id=hermano_id,
            version=consent_version,
            payload=payload,
            idempotency_key=idempotency_key,
        )
        return self.consent(room_id, hermano_id, consent_version)

    def revoke_consent(
        self,
        room_id: str,
        *,
        hermano_id: str,
        consent_version: str,
        idempotency_key: str,
    ) -> ParticipantConsent:
        self.consent(room_id, hermano_id, consent_version)
        self._append(
            room_id=room_id,
            kind="participant_consent.revoked",
            subject_id=hermano_id,
            version=consent_version,
            payload={},
            idempotency_key=idempotency_key,
        )
        return self.consent(room_id, hermano_id, consent_version)

    def authorize_source(
        self,
        room_id: str,
        *,
        authorization_id: str,
        policy_version: str,
        purposes: Iterable[str],
        sensitivities: Iterable[str],
        expires_at: datetime | None,
        idempotency_key: str,
    ) -> SourceAuthorization:
        if expires_at is not None:
            require_utc(expires_at, "expires_at")
            if expires_at <= self._clock.now():
                raise ValueError("source authorization must expire in the future")
        self._append(
            room_id=room_id,
            kind="source_authorization.granted",
            subject_id=authorization_id,
            version=policy_version,
            payload={
                "purposes": list(_values(purposes, "purposes")),
                "sensitivities": list(_values(sensitivities, "sensitivities")),
                "expires_at": None if expires_at is None else expires_at.isoformat(),
            },
            idempotency_key=idempotency_key,
        )
        return self.source_authorization(room_id, authorization_id, policy_version)

    def revoke_source(
        self,
        room_id: str,
        *,
        authorization_id: str,
        policy_version: str,
        idempotency_key: str,
    ) -> SourceAuthorization:
        self.source_authorization(
            room_id,
            authorization_id,
            policy_version,
        )
        self._append(
            room_id=room_id,
            kind="source_authorization.revoked",
            subject_id=authorization_id,
            version=policy_version,
            payload={},
            idempotency_key=idempotency_key,
        )
        return self.source_authorization(room_id, authorization_id, policy_version)

    def require_consent(
        self,
        room_id: str,
        hermano_id: str,
        consent_version: str,
        *,
        purpose: str,
        data_category: str | None = None,
        audience: str | None = None,
    ) -> ParticipantConsent:
        try:
            consent = self.consent(room_id, hermano_id, consent_version)
        except KeyError as error:
            raise PolicyDenied(f"no consent for {hermano_id!r}") from error
        if not consent.active:
            raise PolicyDenied(f"consent for {hermano_id!r} is revoked")
        if purpose not in consent.purposes:
            raise PolicyDenied(f"consent for {hermano_id!r} does not allow purpose {purpose!r}")
        if data_category is not None and data_category not in consent.data_categories:
            raise PolicyDenied(
                f"consent for {hermano_id!r} does not allow data category {data_category!r}"
            )
        if audience is not None and audience not in consent.audiences:
            raise PolicyDenied(f"consent for {hermano_id!r} does not allow audience {audience!r}")
        return consent

    def require_source(
        self,
        room_id: str,
        authorization_id: str,
        policy_version: str,
        *,
        purpose: str,
        sensitivity: str,
    ) -> SourceAuthorization:
        try:
            authorization = self.source_authorization(
                room_id,
                authorization_id,
                policy_version,
            )
        except KeyError as error:
            raise PolicyDenied(f"source {authorization_id!r} is not authorized") from error
        if not authorization.active:
            raise PolicyDenied(f"source {authorization_id!r} is revoked")
        if authorization.expires_at is not None and self._clock.now() >= authorization.expires_at:
            raise PolicyDenied(f"source {authorization_id!r} authorization expired")
        if purpose not in authorization.purposes:
            raise PolicyDenied(f"source {authorization_id!r} does not allow purpose {purpose!r}")
        if sensitivity not in authorization.sensitivities:
            raise PolicyDenied(
                f"source {authorization_id!r} does not allow sensitivity {sensitivity!r}"
            )
        return authorization

    def grant_personal_claim(
        self,
        room_id: str,
        *,
        hermano_id: str,
        consent_version: str,
        claim_text: str,
        provenance_id: str,
        source_authorization_id: str,
        policy_version: str,
        purposes: Iterable[str],
        expires_at: datetime | None,
        idempotency_key: str,
    ) -> PersonalClaimAuthorization:
        if not claim_text.strip() or not provenance_id.strip():
            raise ValueError("claim_text and provenance_id must not be blank")
        if expires_at is not None:
            require_utc(expires_at, "expires_at")
            if expires_at <= self._clock.now():
                raise ValueError("personal claim authorization must expire in the future")
        claim_purposes = _values(purposes, "purposes")
        self.require_consent(
            room_id,
            hermano_id,
            consent_version,
            purpose="simulation",
            data_category="personal_claims",
        )
        self.require_source(
            room_id,
            source_authorization_id,
            policy_version,
            purpose="personal_claim_grounding",
            sensitivity="personal",
        )
        claim_id = _stable_id(
            "claim",
            room_id,
            json.dumps(
                [hermano_id, claim_text, provenance_id],
                separators=(",", ":"),
            ),
        )
        self._append(
            room_id=room_id,
            kind="personal_claim.granted",
            subject_id=hermano_id,
            version=consent_version,
            payload={
                "claim_id": claim_id,
                "claim_text": claim_text,
                "provenance_id": provenance_id,
                "source_authorization_id": source_authorization_id,
                "policy_version": policy_version,
                "purposes": list(claim_purposes),
                "expires_at": None if expires_at is None else expires_at.isoformat(),
            },
            idempotency_key=idempotency_key,
        )
        return self.personal_claim(
            room_id,
            hermano_id,
            consent_version,
            claim_text=claim_text,
            provenance_id=provenance_id,
        )

    def revoke_personal_claim(
        self,
        room_id: str,
        *,
        hermano_id: str,
        consent_version: str,
        claim_id: str,
        idempotency_key: str,
    ) -> PersonalClaimAuthorization:
        current = self._personal_claim_by_id(
            room_id,
            hermano_id,
            consent_version,
            claim_id,
        )
        self._append(
            room_id=room_id,
            kind="personal_claim.revoked",
            subject_id=hermano_id,
            version=consent_version,
            payload={"claim_id": claim_id},
            idempotency_key=idempotency_key,
        )
        return self.personal_claim(
            room_id,
            hermano_id,
            consent_version,
            claim_text=current.claim_text,
            provenance_id=current.provenance_id,
        )

    def require_personal_claim(
        self,
        room_id: str,
        hermano_id: str,
        consent_version: str,
        *,
        claim_text: str,
        provenance_id: str,
        purpose: str,
    ) -> PersonalClaimAuthorization:
        try:
            claim = self.personal_claim(
                room_id,
                hermano_id,
                consent_version,
                claim_text=claim_text,
                provenance_id=provenance_id,
            )
        except KeyError as error:
            raise PolicyDenied("personal claim is absent from the claim ledger") from error
        self.require_consent(
            room_id,
            hermano_id,
            consent_version,
            purpose="simulation",
            data_category="personal_claims",
        )
        if not claim.active:
            raise PolicyDenied("personal claim authorization is revoked")
        if claim.expires_at is not None and self._clock.now() >= claim.expires_at:
            raise PolicyDenied("personal claim authorization expired")
        if purpose not in claim.purposes:
            raise PolicyDenied(f"personal claim does not allow purpose {purpose!r}")
        self.require_source(
            room_id,
            claim.source_authorization_id,
            claim.policy_version,
            purpose="personal_claim_grounding",
            sensitivity="personal",
        )
        return claim

    def personal_claim(
        self,
        room_id: str,
        hermano_id: str,
        consent_version: str,
        *,
        claim_text: str,
        provenance_id: str,
    ) -> PersonalClaimAuthorization:
        records = self._records(room_id, hermano_id, consent_version)
        grant = next(
            (
                record
                for record in reversed(records)
                if record["kind"] == "personal_claim.granted"
                and record["payload"]["claim_text"] == claim_text
                and record["payload"]["provenance_id"] == provenance_id
            ),
            None,
        )
        if grant is None:
            raise KeyError("unknown personal claim authorization")
        payload = grant["payload"]
        revocation = next(
            (
                record
                for record in records
                if record["kind"] == "personal_claim.revoked"
                and record["payload"]["claim_id"] == payload["claim_id"]
                and record["seq"] >= grant["seq"]
            ),
            None,
        )
        return PersonalClaimAuthorization(
            claim_id=payload["claim_id"],
            room_id=room_id,
            hermano_id=hermano_id,
            consent_version=consent_version,
            claim_text=payload["claim_text"],
            provenance_id=payload["provenance_id"],
            source_authorization_id=payload["source_authorization_id"],
            policy_version=payload["policy_version"],
            purposes=tuple(payload["purposes"]),
            granted_at=grant["occurred_at"],
            expires_at=(
                None
                if payload["expires_at"] is None
                else datetime.fromisoformat(payload["expires_at"])
            ),
            revoked_at=None if revocation is None else revocation["occurred_at"],
        )

    def consent(
        self,
        room_id: str,
        hermano_id: str,
        consent_version: str,
    ) -> ParticipantConsent:
        records = self._records(room_id, hermano_id, consent_version)
        grant = next(
            (
                record
                for record in reversed(records)
                if record["kind"] == "participant_consent.granted"
            ),
            None,
        )
        if grant is None:
            raise KeyError(f"unknown consent for {hermano_id!r}")
        revocation = next(
            (
                record
                for record in records
                if record["kind"] == "participant_consent.revoked" and record["seq"] >= grant["seq"]
            ),
            None,
        )
        payload = grant["payload"]
        return ParticipantConsent(
            consent_id=grant["record_id"],
            room_id=room_id,
            hermano_id=hermano_id,
            consent_version=consent_version,
            purposes=tuple(payload["purposes"]),
            data_categories=tuple(payload["data_categories"]),
            audiences=tuple(payload["audiences"]),
            granted_at=grant["occurred_at"],
            revoked_at=None if revocation is None else revocation["occurred_at"],
        )

    def source_authorization(
        self,
        room_id: str,
        authorization_id: str,
        policy_version: str,
    ) -> SourceAuthorization:
        records = self._records(room_id, authorization_id, policy_version)
        grant = next(
            (
                record
                for record in reversed(records)
                if record["kind"] == "source_authorization.granted"
            ),
            None,
        )
        if grant is None:
            raise KeyError(f"unknown source authorization {authorization_id!r}")
        revocation = next(
            (
                record
                for record in records
                if record["kind"] == "source_authorization.revoked"
                and record["seq"] >= grant["seq"]
            ),
            None,
        )
        payload = grant["payload"]
        return SourceAuthorization(
            authorization_id=authorization_id,
            room_id=room_id,
            policy_version=policy_version,
            purposes=tuple(payload["purposes"]),
            sensitivities=tuple(payload["sensitivities"]),
            granted_at=grant["occurred_at"],
            expires_at=(
                None
                if payload["expires_at"] is None
                else datetime.fromisoformat(payload["expires_at"])
            ),
            revoked_at=None if revocation is None else revocation["occurred_at"],
        )

    def _append(
        self,
        *,
        room_id: str,
        kind: str,
        subject_id: str,
        version: str,
        payload: dict[str, object],
        idempotency_key: str,
    ) -> None:
        for name, value in {
            "room_id": room_id,
            "subject_id": subject_id,
            "version": version,
            "idempotency_key": idempotency_key,
        }.items():
            if not value.strip():
                raise ValueError(f"{name} must not be blank")
        payload_json = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
        )
        connection = self._event_log._connection
        connection.execute("BEGIN IMMEDIATE")
        try:
            prior = connection.execute(
                """
                SELECT * FROM policy_records
                WHERE room_id = ? AND idempotency_key = ?
                """,
                (room_id, idempotency_key),
            ).fetchone()
            if prior is not None:
                if any(
                    (
                        prior["kind"] != kind,
                        prior["subject_id"] != subject_id,
                        prior["version"] != version,
                        prior["payload_json"] != payload_json,
                    )
                ):
                    raise IdempotencyConflict(
                        f"policy idempotency key {idempotency_key!r} was reused"
                    )
                connection.execute("COMMIT")
                return
            now = self._clock.now()
            record_id = _stable_id("policy", room_id, idempotency_key)
            row = connection.execute(
                """
                SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq
                FROM policy_records
                WHERE room_id = ?
                """,
                (room_id,),
            ).fetchone()
            seq = int(row["next_seq"])
            connection.execute(
                """
                INSERT INTO policy_records (
                    record_id, room_id, seq, kind, subject_id, version, occurred_at,
                    payload_json, idempotency_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record_id,
                    room_id,
                    seq,
                    kind,
                    subject_id,
                    version,
                    now.isoformat(),
                    payload_json,
                    idempotency_key,
                ),
            )
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise

    def _records(
        self,
        room_id: str,
        subject_id: str,
        version: str,
    ) -> tuple[dict[str, object], ...]:
        rows = self._event_log._connection.execute(
            """
            SELECT * FROM policy_records
            WHERE room_id = ? AND subject_id = ? AND version = ?
            ORDER BY seq
            """,
            (room_id, subject_id, version),
        ).fetchall()
        return tuple(
            {
                "record_id": row["record_id"],
                "seq": row["seq"],
                "kind": row["kind"],
                "occurred_at": datetime.fromisoformat(row["occurred_at"]),
                "payload": json.loads(row["payload_json"]),
            }
            for row in rows
        )

    def _personal_claim_by_id(
        self,
        room_id: str,
        hermano_id: str,
        consent_version: str,
        claim_id: str,
    ) -> PersonalClaimAuthorization:
        records = self._records(room_id, hermano_id, consent_version)
        grant = next(
            (
                record
                for record in reversed(records)
                if record["kind"] == "personal_claim.granted"
                and record["payload"]["claim_id"] == claim_id
            ),
            None,
        )
        if grant is None:
            raise KeyError(f"unknown personal claim {claim_id!r}")
        return self.personal_claim(
            room_id,
            hermano_id,
            consent_version,
            claim_text=grant["payload"]["claim_text"],
            provenance_id=grant["payload"]["provenance_id"],
        )


def _values(values: Iterable[str], field_name: str) -> tuple[str, ...]:
    result = tuple(values)
    if not result or any(not value.strip() for value in result):
        raise ValueError(f"{field_name} must contain non-blank values")
    if len(set(result)) != len(result):
        raise ValueError(f"{field_name} must be unique")
    return result


def _stable_id(prefix: str, namespace: str, key: str) -> str:
    digest = hashlib.sha256(
        json.dumps([namespace, key], separators=(",", ":")).encode()
    ).hexdigest()[:24]
    return f"{prefix}_{digest}"
