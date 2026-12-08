"""add start_urls.requires_rendering

The crawler sets it once a board's listing needed a browser, so later crawls
render that listing from the first request.

Revision ID: b7c1d4e92a10
Revises: aac15df28b2f
Create Date: 2026-12-08 10:00:00.000000

"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7c1d4e92a10"
down_revision: Union[str, None] = "aac15df28b2f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "start_urls",
        sa.Column(
            "requires_rendering",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("start_urls", "requires_rendering")
