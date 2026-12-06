"""新基线：仅管 session / session_message（用户表随身份域迁至用户中心）。

剥离后 `chatte.user` 表由用户中心接管，本仓不再纳管——版本链自 0001 重新起算，
且**不再有任何版本引用 user 表**。checkpointer 三表由 AIOMySQLSaver 自管。
"""

from alembic import op
import sqlalchemy as sa

revision = "0001_baseline_session"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "session",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("session_id", sa.String(64), nullable=False),
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("create_time", sa.DateTime, nullable=False),
        sa.Column("last_active_time", sa.DateTime, nullable=False),
        sa.Column("close_time", sa.DateTime, nullable=True),
        sa.UniqueConstraint("session_id", name="uq_session_session_id"),
    )
    op.create_table(
        "session_message",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("session_id", sa.String(64), nullable=False),
        sa.Column("type", sa.Integer),
        sa.Column("content", sa.Text),
        sa.Column("create_time", sa.DateTime, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("session_message")
    op.drop_table("session")
