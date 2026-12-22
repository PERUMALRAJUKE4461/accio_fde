"""Module 3 schema: tenants, brand_configs (+ seed), ndr_events, conversations, messages,
tms_writes (outbox), shipment_events (append-only trigger), customer_optouts.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The 10 brands in the pilot pack (data/pilot_pack/ndr_events.jsonl).
BRANDS = [
    "Bewakoof",
    "Bombay Shaving Co",
    "Lenskart Lite",
    "Mamaearth",
    "Plum",
    "Snitch",
    "Sugar Cosmetics",
    "The Souled Store",
    "Wakefit",
    "boAt",
]
ALL_ACTIONS = ["reattempt", "address_update", "prepaid", "rto", "opt_out"]
ALL_LANGUAGES = ["en", "hi", "hinglish", "ta"]


def _pk() -> sa.Column:
    return sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()"))


def _ts(name: str, nullable: bool = True, default: str | None = None) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=nullable, server_default=sa.text(default) if default else None
    )


def _tenant_fk() -> sa.Column:
    return sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)


def upgrade() -> None:
    op.create_table(
        "tenants",
        _pk(),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("api_key_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("api_key_enc", sa.Text, nullable=False),
        sa.Column("is_primary", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("poll_enabled", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("webhook_token", sa.String(64), nullable=False, unique=True),
        _ts("last_polled_at"),
        sa.Column("last_poll_error", sa.Text),
        _ts("created_at", nullable=False, default="now()"),
    )

    brand_configs = op.create_table(
        "brand_configs",
        _pk(),
        sa.Column("brand", sa.String(100), nullable=False, unique=True),
        sa.Column("tone", sa.String(20), nullable=False, server_default=sa.text("'friendly'")),
        sa.Column("allowed_actions", JSONB, nullable=False),
        sa.Column("languages", JSONB, nullable=False),
        sa.Column("reminder_minutes", sa.Integer, nullable=False, server_default=sa.text("30")),
        sa.Column("ops_contact", sa.Text),
        sa.Column("in_pilot", sa.Boolean, nullable=False, server_default=sa.text("true")),
    )
    # Data migration: every pilot brand gets the defaults; ops can tune per brand later.
    op.bulk_insert(
        brand_configs,
        [
            {
                "brand": b,
                "allowed_actions": ALL_ACTIONS,
                "languages": ALL_LANGUAGES,
                "ops_contact": "Dellivery NDR desk (in-app chat)",
            }
            for b in BRANDS
        ],
    )

    op.create_table(
        "ndr_events",
        _pk(),
        _tenant_fk(),
        sa.Column("tms_ndr_id", sa.String(64), nullable=False),
        sa.Column("awb", sa.String(64), nullable=False),
        sa.Column("brand", sa.String(100), nullable=False),
        sa.Column("reason_code", sa.String(64), nullable=False),
        sa.Column("courier_remark", sa.Text),
        sa.Column("attempt_no", sa.Integer),
        _ts("attempted_at"),
        sa.Column("payment_mode", sa.String(20)),
        sa.Column("cod_amount", sa.Numeric(10, 2)),
        sa.Column("city", sa.String(100)),
        sa.Column("pincode", sa.String(6)),
        sa.Column("preferred_language", sa.String(16)),
        sa.Column("customer_name_enc", sa.Text),
        sa.Column("phone_enc", sa.Text),
        sa.Column("phone_hash", sa.String(64)),
        sa.Column("address_line1_enc", sa.Text),
        sa.Column("raw_enc", sa.Text),
        sa.Column("received_via", sa.String(16), nullable=False),
        _ts("first_seen_at", nullable=False, default="now()"),
        sa.UniqueConstraint("tenant_id", "tms_ndr_id", name="uq_ndr_events_tenant_ndr"),
    )
    op.create_index("ix_ndr_events_tenant_awb", "ndr_events", ["tenant_id", "awb"])
    op.create_index("ix_ndr_events_tenant_reason", "ndr_events", ["tenant_id", "reason_code"])

    op.create_table(
        "conversations",
        _pk(),
        _tenant_fk(),
        sa.Column(
            "ndr_event_id", UUID(as_uuid=True), sa.ForeignKey("ndr_events.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("awb", sa.String(64), nullable=False),
        sa.Column("brand", sa.String(100), nullable=False),
        sa.Column("reason_code", sa.String(64), nullable=False),
        sa.Column("state", sa.String(20), nullable=False, server_default=sa.text("'NEW'")),
        sa.Column("language", sa.String(16)),
        sa.Column("script", sa.String(16)),
        sa.Column("mode", sa.String(10), nullable=False, server_default=sa.text("'agent'")),
        sa.Column("collected", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("outcome_type", sa.String(32)),
        sa.Column("outcome_json", JSONB),
        sa.Column("off_topic_count", sa.Integer, nullable=False, server_default=sa.text("0")),
        _ts("reminder_sent_at"),
        _ts("last_customer_msg_at"),
        _ts("last_agent_msg_at"),
        sa.Column("opted_out", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("abuse_flag", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("chat_token", sa.String(64), nullable=False, unique=True),
        _ts("started_at"),
        _ts("first_contact_at"),
        _ts("resolved_at"),
        _ts("closed_at"),
        _ts("created_at", nullable=False, default="now()"),
        _ts("updated_at", nullable=False, default="now()"),
    )
    # One OPEN conversation per NDR, enforced by the DB: two workers can't both start a chat.
    op.create_index(
        "uq_conversations_open_per_ndr",
        "conversations",
        ["ndr_event_id"],
        unique=True,
        postgresql_where=sa.text("closed_at IS NULL"),
    )
    op.create_index("ix_conversations_tenant_state", "conversations", ["tenant_id", "state"])
    op.create_index("ix_conversations_state_last_agent", "conversations", ["state", "last_agent_msg_at"])

    op.create_table(
        "messages",
        _pk(),
        sa.Column(
            "conversation_id", UUID(as_uuid=True), sa.ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("direction", sa.String(4), nullable=False),
        sa.Column("sender", sa.String(10), nullable=False),
        sa.Column("text_enc", sa.Text, nullable=False),
        sa.Column("text_masked", sa.Text),
        sa.Column("lang", sa.String(16)),
        sa.Column("llm_calls", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("llm_tokens_in", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("llm_tokens_out", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("llm_cost_inr", sa.Numeric(10, 4), nullable=False, server_default=sa.text("0")),
        _ts("created_at", nullable=False, default="now()"),
    )
    op.create_index("ix_messages_conversation_created", "messages", ["conversation_id", "created_at"])

    op.create_table(
        "tms_writes",
        _pk(),
        _tenant_fk(),
        sa.Column("conversation_id", UUID(as_uuid=True), sa.ForeignKey("conversations.id", ondelete="SET NULL")),
        sa.Column("awb", sa.String(64), nullable=False),
        sa.Column("action", sa.String(20), nullable=False),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("payload_enc", sa.Text),
        sa.Column("idempotency_key", sa.String(64), nullable=False, unique=True),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("ambiguous", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("last_error", sa.Text),
        sa.Column("response_json", JSONB),
        _ts("next_attempt_at"),
        _ts("created_at", nullable=False, default="now()"),
        _ts("done_at"),
    )
    op.create_index("ix_tms_writes_status_next", "tms_writes", ["status", "next_attempt_at"])

    op.create_table(
        "shipment_events",
        _pk(),
        _tenant_fk(),
        sa.Column("awb", sa.String(64), nullable=False),
        sa.Column("conversation_id", UUID(as_uuid=True), sa.ForeignKey("conversations.id", ondelete="SET NULL")),
        sa.Column("type", sa.String(40), nullable=False),
        sa.Column("actor", sa.String(10), nullable=False),
        sa.Column("data", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        _ts("created_at", nullable=False, default="clock_timestamp()"),
    )
    op.create_index("ix_shipment_events_tenant_awb_created", "shipment_events", ["tenant_id", "awb", "created_at"])
    # Append-only audit trail: when Ritu asks "why did this shipment get rescheduled wrongly?",
    # the answer must come from a log nobody (including our own bugs) could have edited.
    # (TRUNCATE is not covered: tests use it; in prod the app role could be denied TRUNCATE.)
    op.execute("""
        CREATE FUNCTION shipment_events_append_only() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'shipment_events is append-only';
        END;
        $$ LANGUAGE plpgsql;
    """)
    op.execute("""
        CREATE TRIGGER shipment_events_no_update_delete
        BEFORE UPDATE OR DELETE ON shipment_events
        FOR EACH ROW EXECUTE FUNCTION shipment_events_append_only();
    """)

    op.create_table(
        "customer_optouts",
        _pk(),
        _tenant_fk(),
        sa.Column("phone_hash", sa.String(64), nullable=False),
        sa.Column("awb", sa.String(64)),
        _ts("created_at", nullable=False, default="now()"),
        sa.UniqueConstraint("tenant_id", "phone_hash", name="uq_customer_optouts_tenant_phone"),
    )


def downgrade() -> None:
    op.drop_table("customer_optouts")
    op.execute("DROP TRIGGER IF EXISTS shipment_events_no_update_delete ON shipment_events")
    op.execute("DROP FUNCTION IF EXISTS shipment_events_append_only()")
    op.drop_table("shipment_events")
    op.drop_table("tms_writes")
    op.drop_table("messages")
    op.drop_table("conversations")
    op.drop_table("ndr_events")
    op.drop_table("brand_configs")
    op.drop_table("tenants")
