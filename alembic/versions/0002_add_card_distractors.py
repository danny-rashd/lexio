"""add card distractors

Revision ID: 0002_add_card_distractors
Revises: 0001_init
Create Date: 2026-08-10 10:56:47.377036

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0002_add_card_distractors'
down_revision: Union[str, None] = '0001_init'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('cards', sa.Column('distractors', sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column('cards', 'distractors')
