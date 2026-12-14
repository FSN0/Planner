"""Firma de contratos (trabajador con SMS, empresa con garabato o certificado)

Revision ID: e8f9a0b1c2d3
Revises: d7e8f9a0b1c2
Create Date: 2026-12-14
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect, text

revision = 'e8f9a0b1c2d3'
down_revision = 'd7e8f9a0b1c2'
branch_labels = None
depends_on = None

TABLA = 'contrato_firmas'


def _tablas():
    bind = op.get_bind()
    schema = bind.execute(text('SELECT current_schema()')).scalar()
    return set(inspect(bind).get_table_names(schema=schema))


def upgrade():
    tablas = _tablas()
    if TABLA in tablas or 'users' not in tablas:
        return
    # El esquema public no tiene documentación: ahí la FK no se puede crear.
    fk_aporte = (
        [sa.ForeignKey('documento_aportes.id', ondelete='SET NULL')]
        if 'documento_aportes' in tablas else []
    )
    op.create_table(
        TABLA,
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('estado', sa.String(24), nullable=False, server_default='pendiente_trabajador'),
        sa.Column('original_path', sa.String(300), nullable=False),
        sa.Column('original_nombre', sa.String(255)),
        sa.Column('original_sha256', sa.String(64), nullable=False),
        sa.Column('subido_por_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL')),
        sa.Column('created_at', sa.DateTime()),
        sa.Column('otp_hash', sa.String(128)),
        sa.Column('otp_expira', sa.DateTime()),
        sa.Column('otp_intentos', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('otp_envios', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('otp_enviado_at', sa.DateTime()),
        sa.Column('otp_telefono', sa.String(32)),
        sa.Column('otp_sms_id', sa.String(80)),
        sa.Column('trab_firma_path', sa.String(300)),
        sa.Column('trab_firmado_at', sa.DateTime()),
        sa.Column('trab_ip', sa.String(64)),
        sa.Column('trab_user_agent', sa.String(400)),
        sa.Column('trab_nombre', sa.String(200)),
        sa.Column('trab_dni', sa.String(40)),
        sa.Column('emp_metodo', sa.String(16)),
        sa.Column('emp_firmante_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL')),
        sa.Column('emp_firmante_nombre', sa.String(200)),
        sa.Column('emp_firma_path', sa.String(300)),
        sa.Column('emp_firmado_at', sa.DateTime()),
        sa.Column('emp_ip', sa.String(64)),
        sa.Column('emp_user_agent', sa.String(400)),
        sa.Column('emp_cert_subject', sa.String(400)),
        sa.Column('emp_cert_issuer', sa.String(400)),
        sa.Column('emp_cert_serial', sa.String(80)),
        sa.Column('presign_path', sa.String(300)),
        sa.Column('presign_sha256', sa.String(64)),
        sa.Column('final_path', sa.String(300)),
        sa.Column('final_sha256', sa.String(64)),
        sa.Column('aporte_id', sa.Integer(), *fk_aporte),
        sa.Column('anulado_por_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL')),
        sa.Column('anulado_at', sa.DateTime()),
        sa.Column('anulado_motivo', sa.Text()),
    )
    op.create_index('ix_contrato_firmas_user_id', TABLA, ['user_id'])
    op.create_index('ix_contrato_firmas_estado', TABLA, ['estado'])


def downgrade():
    if TABLA not in _tablas():
        return
    op.drop_index('ix_contrato_firmas_estado', table_name=TABLA)
    op.drop_index('ix_contrato_firmas_user_id', table_name=TABLA)
    op.drop_table(TABLA)
