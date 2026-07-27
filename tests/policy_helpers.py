from __future__ import annotations

from datetime import timedelta

from hermano_agents import FakeClock, PolicyRegistry, SQLiteRoomEventLog


def configured_policy(
    event_log: SQLiteRoomEventLog,
    clock: FakeClock,
    *,
    participant_ids: tuple[str, ...] = (
        "hermano-a",
        "hermano-b",
        "hermano-c",
    ),
    room_id: str = "room-alpha",
    policy_version: str = "policy-v1",
    consent_version: str = "consent-v1",
) -> PolicyRegistry:
    registry = PolicyRegistry(event_log, clock)
    for hermano_id in participant_ids:
        registry.grant_consent(
            room_id,
            hermano_id=hermano_id,
            consent_version=consent_version,
            purposes=("simulation",),
            data_categories=("fictional_persona",),
            audiences=("test_sandbox",),
            idempotency_key=f"policy:consent:{hermano_id}:{consent_version}",
        )
    registry.authorize_source(
        room_id,
        authorization_id="auth-public",
        policy_version=policy_version,
        purposes=("scout_ingestion",),
        sensitivities=("public",),
        expires_at=clock.now() + timedelta(days=30),
        idempotency_key=f"policy:source:auth-public:{policy_version}",
    )
    return registry
