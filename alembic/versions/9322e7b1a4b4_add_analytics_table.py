"""add analytics table

Revision ID: 9322e7b1a4b4
Revises: d4e73ebc6430
Create Date: 2026-09-12 09:19:29.889429

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '9322e7b1a4b4'
down_revision: Union[str, Sequence[str], None] = 'd4e73ebc6430'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('url_analytics',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('url_id', sa.Integer(), nullable=False),
    sa.Column('visitor_ip', sa.String(), nullable=True),
    sa.Column('user_agent_info', sa.String(), nullable=True),
    sa.Column('visited_at', sa.TIMESTAMP(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.ForeignKeyConstraint(['url_id'], ['urls.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_url_analytics_url_id'), 'url_analytics', ['url_id'], unique=False)
    op.drop_column('urls', 'ip_address')
    op.drop_column('urls', 'user_agent_info')
    op.drop_column('urls', 'access_at')
    op.drop_column('urls', 'count')


def downgrade() -> None:
    """Downgrade schema."""
    op.add_column('urls', sa.Column('count', sa.INTEGER(), autoincrement=False, nullable=True))
    op.add_column('urls', sa.Column('access_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=True))
    op.add_column('urls', sa.Column('user_agent_info', sa.VARCHAR(), autoincrement=False, nullable=True))
    op.add_column('urls', sa.Column('ip_address', sa.VARCHAR(), autoincrement=False, nullable=True))
    op.drop_index(op.f('ix_url_analytics_url_id'), table_name='url_analytics')
    op.drop_table('url_analytics')
