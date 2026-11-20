# app/ddl.py
#
# DDL que no se puede expresar con SQLAlchemy y que debe aplicarse igual en
# producción (vía migración) que en los tests. Vive aquí, y no duplicado en
# cada sitio, para que no puedan divergir: la protección que se prueba es
# literalmente la misma que se despliega.
#
# Si alguna vez hay que cambiar estas reglas, se añade una migración nueva que
# las vuelva a aplicar; no basta con editar este fichero.

# El disparador rechaza cualquier UPDATE, DELETE o TRUNCATE sobre el libro de
# fichajes, incluso desde una consola SQL. Un superusuario de PostgreSQL podría
# desactivarlo, pero como cada fila va encadenada por hash con la anterior, la
# manipulación seguiría saliendo en `flask fichajes verificar`.
FICHAJES_FUNCION_BLOQUEO = """
CREATE OR REPLACE FUNCTION {schema}.fichajes_eventos_solo_insercion()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION
        'El libro de fichajes es inalterable: no se admite % sobre %.',
        TG_OP, TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation',
              HINT = 'Para corregir un fichaje, registre un evento de anulación.';
END;
$$ LANGUAGE plpgsql;
"""

FICHAJES_TRIGGER_FILAS = """
DROP TRIGGER IF EXISTS trg_fichajes_eventos_no_update
    ON {schema}.fichajes_eventos;
CREATE TRIGGER trg_fichajes_eventos_no_update
    BEFORE UPDATE OR DELETE ON {schema}.fichajes_eventos
    FOR EACH ROW
    EXECUTE FUNCTION {schema}.fichajes_eventos_solo_insercion();
"""

FICHAJES_TRIGGER_TRUNCATE = """
DROP TRIGGER IF EXISTS trg_fichajes_eventos_no_truncate
    ON {schema}.fichajes_eventos;
CREATE TRIGGER trg_fichajes_eventos_no_truncate
    BEFORE TRUNCATE ON {schema}.fichajes_eventos
    FOR EACH STATEMENT
    EXECUTE FUNCTION {schema}.fichajes_eventos_solo_insercion();
"""

FICHAJES_SENTENCIAS_PROTECCION = (
    FICHAJES_FUNCION_BLOQUEO,
    FICHAJES_TRIGGER_FILAS,
    FICHAJES_TRIGGER_TRUNCATE,
)

FICHAJES_SENTENCIAS_RETIRADA = (
    "DROP TRIGGER IF EXISTS trg_fichajes_eventos_no_truncate "
    "ON {schema}.fichajes_eventos;",
    "DROP TRIGGER IF EXISTS trg_fichajes_eventos_no_update "
    "ON {schema}.fichajes_eventos;",
    "DROP FUNCTION IF EXISTS {schema}.fichajes_eventos_solo_insercion();",
)


def proteger_libro_fichajes(ejecutar, schema):
    """Aplica la protección de inmutabilidad sobre el esquema indicado."""
    for sentencia in FICHAJES_SENTENCIAS_PROTECCION:
        ejecutar(sentencia.format(schema=schema))


def desproteger_libro_fichajes(ejecutar, schema):
    """Retira la protección. Solo para downgrade de migración y limpieza de tests."""
    for sentencia in FICHAJES_SENTENCIAS_RETIRADA:
        ejecutar(sentencia.format(schema=schema))


# Índices que SQLAlchemy no declara en los modelos (parciales, o añadidos solo
# en migraciones). El alta de tenants hace create_all + stamp head, así que sin
# esto los tenants nuevos nacían sin ellos (nov-2026: 6 tenants sin la unicidad
# de vehículos, 15 sin los índices de system_logs). Todos idempotentes.
# (tabla, sentencia)
INDICES_TENANT = (
    ('asignaciones_vehiculo',
     "CREATE UNIQUE INDEX IF NOT EXISTS uq_vehiculo_fecha_efectiva "
     "ON {schema}.asignaciones_vehiculo (vehiculo_id, fecha) WHERE estado = 'efectiva'"),
    ('asignaciones_vehiculo',
     "CREATE UNIQUE INDEX IF NOT EXISTS uq_user_vehiculo_fecha_efectiva "
     "ON {schema}.asignaciones_vehiculo (user_id, fecha) WHERE estado = 'efectiva'"),
    ('etiquetas',
     "CREATE INDEX IF NOT EXISTS ix_etiquetas_tipo_nombre ON {schema}.etiquetas (tipo, nombre)"),
    ('inercia_cortes',
     "CREATE INDEX IF NOT EXISTS ix_inercia_cortes_fecha ON {schema}.inercia_cortes (fecha)"),
    ('inercia_cortes',
     "CREATE INDEX IF NOT EXISTS ix_inercia_cortes_user_id ON {schema}.inercia_cortes (user_id)"),
    ('system_logs',
     'CREATE INDEX IF NOT EXISTS ix_system_logs_timestamp ON {schema}.system_logs ("timestamp")'),
    ('system_logs',
     'CREATE INDEX IF NOT EXISTS ix_system_logs_category_timestamp '
     'ON {schema}.system_logs (category, "timestamp")'),
    # Rendimiento: tablas grandes que solo tenían la PK.
    ('registros_fichajes',
     "CREATE INDEX IF NOT EXISTS ix_registros_fichajes_user_fecha "
     "ON {schema}.registros_fichajes (user_id, fecha)"),
    ('registros_fichajes',
     "CREATE INDEX IF NOT EXISTS ix_registros_fichajes_fecha ON {schema}.registros_fichajes (fecha)"),
    ('asignaciones',
     "CREATE INDEX IF NOT EXISTS ix_asignaciones_user_fecha ON {schema}.asignaciones (user_id, fecha)"),
    ('asignaciones',
     "CREATE INDEX IF NOT EXISTS ix_asignaciones_fecha ON {schema}.asignaciones (fecha)"),
    ('sync_logs',
     "CREATE INDEX IF NOT EXISTS ix_sync_logs_fecha ON {schema}.sync_logs (fecha)"),
)


def asegurar_indices_tenant(ejecutar, tabla_existe, schema):
    """Crea los índices de INDICES_TENANT que falten en el esquema.

    `ejecutar(sql)` lanza la sentencia; `tabla_existe(nombre)` evita fallar en
    esquemas que no tienen la tabla (p. ej. public).
    """
    for tabla, sentencia in INDICES_TENANT:
        if tabla_existe(tabla):
            ejecutar(sentencia.format(schema=schema))
