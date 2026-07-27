from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hermano_agents import (
    FakeClock,
    IdempotencyConflict,
    PolicyDenied,
    PolicyRegistry,
    SQLiteRoomEventLog,
)

START = datetime(2026, 7, 25, 17, 0, tzinfo=timezone.utc)


class PolicyRegistryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database = Path(self.temporary_directory.name) / "events.sqlite3"
        self.log = SQLiteRoomEventLog(self.database)
        self.clock = FakeClock(START)
        self.registry = PolicyRegistry(self.log, self.clock)

    def tearDown(self) -> None:
        self.log.close()
        self.temporary_directory.cleanup()

    def test_consent_survives_restart_and_revocation_denies_immediately(self) -> None:
        granted = self.registry.grant_consent(
            "room-alpha",
            hermano_id="hermano-a",
            consent_version="consent-v1",
            purposes=("simulation",),
            data_categories=("fictional_persona",),
            audiences=("test_sandbox",),
            idempotency_key="grant-consent-a",
        )
        self.assertTrue(granted.active)
        self.log.close()
        self.log = SQLiteRoomEventLog(self.database)
        self.registry = PolicyRegistry(self.log, self.clock)
        self.registry.require_consent(
            "room-alpha",
            "hermano-a",
            "consent-v1",
            purpose="simulation",
        )

        self.clock.advance(timedelta(seconds=1))
        revoked = self.registry.revoke_consent(
            "room-alpha",
            hermano_id="hermano-a",
            consent_version="consent-v1",
            idempotency_key="revoke-consent-a",
        )

        self.assertFalse(revoked.active)
        with self.assertRaisesRegex(PolicyDenied, "revoked"):
            self.registry.require_consent(
                "room-alpha",
                "hermano-a",
                "consent-v1",
                purpose="simulation",
            )

    def test_source_scope_expiry_and_idempotency_are_enforced(self) -> None:
        authorization = self.registry.authorize_source(
            "room-alpha",
            authorization_id="auth-public",
            policy_version="policy-v1",
            purposes=("scout_ingestion",),
            sensitivities=("public",),
            expires_at=START + timedelta(minutes=5),
            idempotency_key="authorize-public",
        )
        retried = self.registry.authorize_source(
            "room-alpha",
            authorization_id="auth-public",
            policy_version="policy-v1",
            purposes=("scout_ingestion",),
            sensitivities=("public",),
            expires_at=START + timedelta(minutes=5),
            idempotency_key="authorize-public",
        )
        self.assertEqual(retried, authorization)
        with self.assertRaises(IdempotencyConflict):
            self.registry.authorize_source(
                "room-alpha",
                authorization_id="auth-public",
                policy_version="policy-v1",
                purposes=("training",),
                sensitivities=("public",),
                expires_at=START + timedelta(minutes=5),
                idempotency_key="authorize-public",
            )
        with self.assertRaisesRegex(PolicyDenied, "purpose"):
            self.registry.require_source(
                "room-alpha",
                "auth-public",
                "policy-v1",
                purpose="training",
                sensitivity="public",
            )
        self.clock.set(START + timedelta(minutes=5))
        with self.assertRaisesRegex(PolicyDenied, "expired"):
            self.registry.require_source(
                "room-alpha",
                "auth-public",
                "policy-v1",
                purpose="scout_ingestion",
                sensitivity="public",
            )

    def test_same_timestamp_regrant_uses_control_plane_sequence_order(self) -> None:
        self.registry.grant_consent(
            "room-alpha",
            hermano_id="hermano-a",
            consent_version="consent-v1",
            purposes=("simulation",),
            data_categories=("fictional_persona",),
            audiences=("test_sandbox",),
            idempotency_key="grant-before-revoke",
        )
        self.registry.revoke_consent(
            "room-alpha",
            hermano_id="hermano-a",
            consent_version="consent-v1",
            idempotency_key="revoke-same-timestamp",
        )
        regranted = self.registry.grant_consent(
            "room-alpha",
            hermano_id="hermano-a",
            consent_version="consent-v1",
            purposes=("simulation",),
            data_categories=("fictional_persona",),
            audiences=("test_sandbox",),
            idempotency_key="regrant-same-timestamp",
        )

        self.assertTrue(regranted.active)

    def test_personal_claim_requires_live_claim_and_source_scope(self) -> None:
        self.registry.grant_consent(
            "room-alpha",
            hermano_id="hermano-a",
            consent_version="consent-v1",
            purposes=("simulation",),
            data_categories=("personal_claims",),
            audiences=("test_sandbox",),
            idempotency_key="grant-personal-consent",
        )
        self.registry.authorize_source(
            "room-alpha",
            authorization_id="auth-personal",
            policy_version="policy-v1",
            purposes=("personal_claim_grounding",),
            sensitivities=("personal",),
            expires_at=START + timedelta(hours=1),
            idempotency_key="authorize-personal-source",
        )
        claim = self.registry.grant_personal_claim(
            "room-alpha",
            hermano_id="hermano-a",
            consent_version="consent-v1",
            claim_text="I bought a new laptop",
            provenance_id="prov-personal-laptop",
            source_authorization_id="auth-personal",
            policy_version="policy-v1",
            purposes=("generation",),
            expires_at=START + timedelta(minutes=10),
            idempotency_key="grant-personal-claim",
        )
        self.registry.require_personal_claim(
            "room-alpha",
            "hermano-a",
            "consent-v1",
            claim_text=claim.claim_text,
            provenance_id=claim.provenance_id,
            purpose="generation",
        )
        self.registry.revoke_personal_claim(
            "room-alpha",
            hermano_id="hermano-a",
            consent_version="consent-v1",
            claim_id=claim.claim_id,
            idempotency_key="revoke-personal-claim",
        )

        with self.assertRaisesRegex(PolicyDenied, "revoked"):
            self.registry.require_personal_claim(
                "room-alpha",
                "hermano-a",
                "consent-v1",
                claim_text=claim.claim_text,
                provenance_id=claim.provenance_id,
                purpose="generation",
            )

    def test_personal_claim_expiry_is_default_deny(self) -> None:
        self.registry.grant_consent(
            "room-alpha",
            hermano_id="hermano-a",
            consent_version="consent-v1",
            purposes=("simulation",),
            data_categories=("personal_claims",),
            audiences=("test_sandbox",),
            idempotency_key="grant-expiring-consent",
        )
        self.registry.authorize_source(
            "room-alpha",
            authorization_id="auth-personal",
            policy_version="policy-v1",
            purposes=("personal_claim_grounding",),
            sensitivities=("personal",),
            expires_at=START + timedelta(hours=1),
            idempotency_key="authorize-expiring-personal-source",
        )
        self.registry.grant_personal_claim(
            "room-alpha",
            hermano_id="hermano-a",
            consent_version="consent-v1",
            claim_text="I bought a new laptop",
            provenance_id="prov-personal-laptop",
            source_authorization_id="auth-personal",
            policy_version="policy-v1",
            purposes=("generation",),
            expires_at=START + timedelta(minutes=5),
            idempotency_key="grant-expiring-personal-claim",
        )
        self.clock.set(START + timedelta(minutes=5))

        with self.assertRaisesRegex(PolicyDenied, "expired"):
            self.registry.require_personal_claim(
                "room-alpha",
                "hermano-a",
                "consent-v1",
                claim_text="I bought a new laptop",
                provenance_id="prov-personal-laptop",
                purpose="generation",
            )


if __name__ == "__main__":
    unittest.main()
