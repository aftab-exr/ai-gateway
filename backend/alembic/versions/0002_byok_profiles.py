"""Add isolated BYOK profiles and encrypted provider credentials."""

import sqlalchemy as sa

from alembic import op

revision = "0002_byok_profiles"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "byok_profiles",
        sa.Column(
            "key_id",
            sa.Uuid(),
            sa.ForeignKey("gateway_keys.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("pricing_policy", sa.String(24), nullable=False, server_default="verified_free"),
    )
    op.create_table(
        "provider_credentials",
        sa.Column(
            "key_id",
            sa.Uuid(),
            sa.ForeignKey("byok_profiles.key_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("provider", sa.String(64), primary_key=True),
        sa.Column("ciphertext", sa.Text(), nullable=False),
    )


def downgrade() -> None:
    # Intentionally refuse a downgrade that could turn isolated keys into shared keys.
    raise RuntimeError("Revoke all BYOK keys and back up credentials before downgrading.")
