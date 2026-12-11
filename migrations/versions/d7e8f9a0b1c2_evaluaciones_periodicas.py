"""Módulo Evaluaciones: periodos de evaluación obligatoria para jefes de obra.

Revision ID: d7e8f9a0b1c2
Revises: c6d7e8f9a0b1
Create Date: 2026-12-11
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect, text


revision = 'd7e8f9a0b1c2'
down_revision = 'c6d7e8f9a0b1'
branch_labels = None
depends_on = None


def _schema(bind):
    return bind.execute(text('SELECT current_schema()')).scalar()


def upgrade():
    bind = op.get_bind()
    schema = _schema(bind)
    insp = inspect(bind)
    tables = insp.get_table_names(schema=schema)
    if 'users' not in tables or 'ratings' not in tables:
        return

    if 'evaluacion_periodos' not in tables:
        op.create_table(
            'evaluacion_periodos',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('nombre', sa.String(120), nullable=False),
            sa.Column('fecha_apertura', sa.Date(), nullable=False),
            sa.Column('fecha_programada', sa.Date(), nullable=True),
            sa.Column('ventana_desde', sa.Date(), nullable=False),
            sa.Column('ventana_hasta', sa.Date(), nullable=False),
            sa.Column('min_dias', sa.Integer(), nullable=False),
            sa.Column('plazo_dias', sa.Integer(), nullable=False),
            sa.Column('motivo_obligatorio', sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column('origen', sa.String(10), nullable=False, server_default='manual'),
            sa.Column('created_by_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            schema=schema,
        )
        op.create_index('ix_evaluacion_periodos_fecha_programada', 'evaluacion_periodos',
                        ['fecha_programada'], schema=schema)

    if 'evaluacion_jefes' not in tables:
        op.create_table(
            'evaluacion_jefes',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('periodo_id', sa.Integer(),
                      sa.ForeignKey('evaluacion_periodos.id', ondelete='CASCADE'), nullable=False),
            sa.Column('jefe_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            sa.Column('fecha_limite', sa.Date(), nullable=False),
            sa.Column('reaperturas', sa.Integer(), nullable=False, server_default='0'),
            sa.Column('reabierto_por_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
            sa.Column('reabierto_at', sa.DateTime(), nullable=True),
            sa.UniqueConstraint('periodo_id', 'jefe_id', name='uq_evaluacion_jefe'),
            schema=schema,
        )
        for col in ('periodo_id', 'jefe_id'):
            op.create_index(f'ix_evaluacion_jefes_{col}', 'evaluacion_jefes', [col], schema=schema)

    if 'evaluacion_tareas' not in tables:
        op.create_table(
            'evaluacion_tareas',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('evaluacion_jefe_id', sa.Integer(),
                      sa.ForeignKey('evaluacion_jefes.id', ondelete='CASCADE'), nullable=False),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            sa.Column('dias', sa.Integer(), nullable=False, server_default='0'),
            sa.Column('estado', sa.String(12), nullable=False, server_default='pendiente'),
            sa.Column('rating_id', sa.Integer(), sa.ForeignKey('ratings.id', ondelete='SET NULL'), nullable=True),
            sa.Column('nota', sa.Text(), nullable=True),
            sa.Column('completada_at', sa.DateTime(), nullable=True),
            sa.UniqueConstraint('evaluacion_jefe_id', 'user_id', name='uq_evaluacion_tarea'),
            schema=schema,
        )
        for col in ('evaluacion_jefe_id', 'user_id', 'estado'):
            op.create_index(f'ix_evaluacion_tareas_{col}', 'evaluacion_tareas', [col], schema=schema)

    cols = {c['name'] for c in insp.get_columns('ratings', schema=schema)}
    if 'evaluacion_periodo_id' not in cols:
        op.add_column('ratings', sa.Column('evaluacion_periodo_id', sa.Integer(), nullable=True), schema=schema)
        op.create_foreign_key(
            'fk_ratings_evaluacion_periodo', 'ratings', 'evaluacion_periodos',
            ['evaluacion_periodo_id'], ['id'],
            source_schema=schema, referent_schema=schema, ondelete='SET NULL',
        )
        op.create_index('ix_ratings_evaluacion_periodo_id', 'ratings',
                        ['evaluacion_periodo_id'], schema=schema)


def downgrade():
    bind = op.get_bind()
    schema = _schema(bind)
    insp = inspect(bind)
    tables = insp.get_table_names(schema=schema)
    if 'ratings' in tables:
        cols = {c['name'] for c in insp.get_columns('ratings', schema=schema)}
        if 'evaluacion_periodo_id' in cols:
            op.drop_index('ix_ratings_evaluacion_periodo_id', table_name='ratings', schema=schema)
            op.drop_constraint('fk_ratings_evaluacion_periodo', 'ratings', type_='foreignkey', schema=schema)
            op.drop_column('ratings', 'evaluacion_periodo_id', schema=schema)
    for t in ('evaluacion_tareas', 'evaluacion_jefes', 'evaluacion_periodos'):
        if t in tables:
            op.drop_table(t, schema=schema)
