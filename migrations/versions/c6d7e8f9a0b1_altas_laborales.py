"""altas laborales (aviso a Laboral) + destinatario externo en la cola de correos

Revision ID: c6d7e8f9a0b1
Revises: b5c6d7e8f9a0
Create Date: 2026-12-09
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect, text


revision = 'c6d7e8f9a0b1'
down_revision = 'b5c6d7e8f9a0'
branch_labels = None
depends_on = None


def _schema(bind):
    return bind.execute(text('SELECT current_schema()')).scalar()


def upgrade():
    bind = op.get_bind()
    schema = _schema(bind)
    insp = inspect(bind)
    tables = insp.get_table_names(schema=schema)
    if 'users' not in tables or 'obras' not in tables:
        return

    if 'altas_laborales' not in tables:
        op.create_table(
            'altas_laborales',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('obra_id', sa.Integer(), sa.ForeignKey('obras.id', ondelete='CASCADE'), nullable=False),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            sa.Column('company_id', sa.Integer(), sa.ForeignKey('companies.id', ondelete='SET NULL'), nullable=True),
            sa.Column('solicitud_id', sa.Integer(), sa.ForeignKey('solicitudes.id', ondelete='SET NULL'), nullable=True),
            sa.Column('origen', sa.String(20), nullable=False, server_default='solicitud'),
            sa.Column('fecha_inicio', sa.Date(), nullable=False),
            sa.Column('fecha_fin', sa.Date(), nullable=False),
            sa.Column('estado', sa.String(20), nullable=False, server_default='PENDIENTE'),
            sa.Column('enviada_por_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
            sa.Column('enviada_at', sa.DateTime(), nullable=True),
            sa.Column('avisada_at', sa.DateTime(), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
            schema=schema,
        )
        for col in ('obra_id', 'user_id', 'solicitud_id', 'estado', 'avisada_at'):
            op.create_index(f'ix_altas_laborales_{col}', 'altas_laborales', [col], schema=schema)

    if 'email_notif_queue' in tables:
        cols = {c['name'] for c in insp.get_columns('email_notif_queue', schema=schema)}
        if 'recipient_email' not in cols:
            op.add_column('email_notif_queue', sa.Column('recipient_email', sa.String(254), nullable=True), schema=schema)
        op.alter_column('email_notif_queue', 'recipient_user_id', nullable=True, schema=schema)


def downgrade():
    bind = op.get_bind()
    schema = _schema(bind)
    tables = inspect(bind).get_table_names(schema=schema)
    if 'altas_laborales' in tables:
        op.drop_table('altas_laborales', schema=schema)
    if 'email_notif_queue' in tables:
        cols = {c['name'] for c in inspect(bind).get_columns('email_notif_queue', schema=schema)}
        if 'recipient_email' in cols:
            op.drop_column('email_notif_queue', 'recipient_email', schema=schema)
