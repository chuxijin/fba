"""Add mydrive_sync_dir_state and last_full_scan_at for directory pruning.

Revision ID: f8a9b0c1d2e3
Revises: e7f8a9b0c1d2
"""

import sqlalchemy as sa

from alembic import op

revision = 'f8a9b0c1d2e3'
down_revision = 'e7f8a9b0c1d2'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        'mydrive_sync_config',
        sa.Column('last_full_scan_at', sa.DateTime(timezone=True), nullable=True, comment='最近全树核对时间'),
    )
    op.create_table(
        'mydrive_sync_dir_state',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False, comment='主键 ID'),
        sa.Column('config_id', sa.BigInteger(), nullable=False, comment='同步配置 ID'),
        sa.Column('source_dir_id', sa.String(length=128), nullable=False, comment='源目录 ID'),
        sa.Column('source_dir_path', sa.String(length=1024), nullable=False, comment='源目录路径'),
        sa.Column('last_update_at', sa.BigInteger(), nullable=True, comment='源目录子树更新毫秒时间戳'),
        sa.Column('updated_at_ms', sa.BigInteger(), nullable=True, comment='源目录更新毫秒时间戳'),
        sa.Column('include_items', sa.Integer(), nullable=True, comment='直接子项数量'),
        sa.Column('rule_signature', sa.String(length=64), nullable=False, server_default='', comment='规则集签名'),
        sa.Column('synced_at', sa.DateTime(timezone=True), nullable=False, comment='最近核对时间'),
        sa.Column('created_time', sa.DateTime(timezone=True), nullable=False, comment='创建时间'),
        sa.Column('updated_time', sa.DateTime(timezone=True), nullable=True, comment='更新时间'),
        sa.Column('deleted', sa.BigInteger(), nullable=False, server_default='0', comment='是否已删除（0：否；id：是）'),
        sa.Column('deleted_time', sa.DateTime(timezone=True), nullable=True, comment='删除时间'),
        sa.ForeignKeyConstraint(['config_id'], ['mydrive_sync_config.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('config_id', 'source_dir_id', name='uq_mydrive_sync_dir_state_config_dir'),
        comment='文件同步目录指纹表',
    )
    op.create_index('idx_mydrive_sync_dir_state_config', 'mydrive_sync_dir_state', ['config_id'], unique=False)
    op.create_index('ix_mydrive_sync_dir_state_id', 'mydrive_sync_dir_state', ['id'], unique=True)


def downgrade() -> None:
    op.drop_index('ix_mydrive_sync_dir_state_id', table_name='mydrive_sync_dir_state')
    op.drop_index('idx_mydrive_sync_dir_state_config', table_name='mydrive_sync_dir_state')
    op.drop_table('mydrive_sync_dir_state')
    op.drop_column('mydrive_sync_config', 'last_full_scan_at')
