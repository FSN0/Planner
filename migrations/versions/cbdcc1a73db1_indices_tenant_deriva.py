"""índices que faltaban en parte de los tenants + índices de rendimiento

Los tenants dados de alta con create_all + stamp head no recibieron los
índices que solo existían en migraciones (unicidad parcial de vehículos,
system_logs, inercia_cortes, etiquetas). Se aplican todos de forma idempotente
desde app.ddl.INDICES_TENANT, que también usa ya el alta de tenants.

Revision ID: cbdcc1a73db1
Revises: a4b5c6d7e8f9
Create Date: 2026-11-20
"""
from alembic import op
from sqlalchemy import text


revision = 'cbdcc1a73db1'
down_revision = 'a4b5c6d7e8f9'
branch_labels = None
depends_on = None

_NUEVOS = (
    'ix_registros_fichajes_user_fecha',
    'ix_registros_fichajes_fecha',
    'ix_asignaciones_user_fecha',
    'ix_asignaciones_fecha',
    'ix_sync_logs_fecha',
)


def upgrade():
    from app.ddl import asegurar_indices_tenant

    bind = op.get_bind()
    schema = bind.execute(text('SELECT current_schema()')).scalar()
    if not schema:
        return

    def tabla_existe(nombre):
        return bind.execute(
            text('SELECT to_regclass(:n)'), {'n': f'{schema}.{nombre}'}
        ).scalar() is not None

    asegurar_indices_tenant(lambda sql: bind.execute(text(sql)), tabla_existe, schema)


def downgrade():
    # Solo se retiran los índices de rendimiento nuevos; los demás ya existían
    # en otros tenants vía migraciones anteriores.
    bind = op.get_bind()
    schema = bind.execute(text('SELECT current_schema()')).scalar()
    if not schema:
        return
    for nombre in _NUEVOS:
        bind.execute(text(f'DROP INDEX IF EXISTS {schema}.{nombre}'))
