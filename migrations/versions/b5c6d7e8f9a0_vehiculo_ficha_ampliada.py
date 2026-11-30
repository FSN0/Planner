"""vehiculos: ficha ampliada (plazas, ITV, seguro, revisión…) y obra del viaje

Solo columnas nuevas y opcionales: no cambia nada de lo existente.

Revision ID: b5c6d7e8f9a0
Revises: cbdcc1a73db1
Create Date: 2026-11-30
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect, text


revision = 'b5c6d7e8f9a0'
down_revision = 'cbdcc1a73db1'
branch_labels = None
depends_on = None


VEHICULO_COLS = (
    ('plazas', sa.Integer()),
    ('tipo', sa.String(40)),
    ('combustible', sa.String(30)),
    ('itv_hasta', sa.Date()),
    ('seguro_hasta', sa.Date()),
    ('proxima_revision', sa.Date()),
    ('ubicacion_habitual', sa.String(120)),
    ('notas', sa.Text()),
)

ODOMETRO_COLS = (
    ('obra_origen_id', sa.Integer()),
    ('obra_destino_id', sa.Integer()),
    ('nota_viaje', sa.Text()),
)


def _current_schema(bind):
    return bind.execute(text('SELECT current_schema()')).scalar()


def _table_exists(bind, table_name, schema):
    return table_name in inspect(bind).get_table_names(schema=schema)


def _column_exists(bind, table_name, column_name, schema):
    columnas = {c['name'] for c in inspect(bind).get_columns(table_name, schema=schema)}
    return column_name in columnas


def _add(bind, schema, table, cols):
    if not _table_exists(bind, table, schema):
        return
    for name, type_ in cols:
        if not _column_exists(bind, table, name, schema):
            op.add_column(table, sa.Column(name, type_, nullable=True), schema=schema)


def _drop(bind, schema, table, cols):
    if not _table_exists(bind, table, schema):
        return
    for name, _ in reversed(cols):
        if _column_exists(bind, table, name, schema):
            op.drop_column(table, name, schema=schema)


def upgrade():
    bind = op.get_bind()
    schema = _current_schema(bind)
    if not schema:
        return
    _add(bind, schema, 'vehiculos', VEHICULO_COLS)
    _add(bind, schema, 'registros_odometro', ODOMETRO_COLS)


def downgrade():
    bind = op.get_bind()
    schema = _current_schema(bind)
    if not schema:
        return
    _drop(bind, schema, 'registros_odometro', ODOMETRO_COLS)
    _drop(bind, schema, 'vehiculos', VEHICULO_COLS)
