"""
v2.0 — Mover trabajadores entre obras sin pop-ups falsos ni pérdidas.

- Tablero: mover de obra A a obra B no debe avisar de «conflicto» con la propia
  obra A, y el trabajador acaba solo en B.
- Planificador: si el destino choca con una tercera obra, se avisa ANTES de
  quitarle la obra origen (antes se quedaba sin ninguna al cancelar).
- Operarios con ausencia aprobada no salen como «libres».
"""
from datetime import date, timedelta

from sqlalchemy import text

from app.models import Asignacion, AusenciaPlanificada, Obra


def _proximo_laborable():
    d = date.today() + timedelta(days=7)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def _obra(session, codigo, nombre, jefe_id):
    o = Obra(codigo=codigo, nombre=nombre, fecha_inicio=date(2024, 1, 1),
             estado='En Curso', jefe_obra_id=jefe_id)
    session.add(o)
    session.flush()
    return o


def _obras_de(session, worker_id, dia):
    return sorted(
        a.obra_id for a in session.query(Asignacion).filter_by(user_id=worker_id, fecha=dia).all()
    )


def test_tablero_mover_entre_obras_sin_conflicto_falso(
    authenticated_client, tenant_soltec, session, user_operario, user_jefe
):
    session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
    dia = _proximo_laborable()
    a = _obra(session, 'MOVA', 'Obra A', user_jefe.id)
    b = _obra(session, 'MOVB', 'Obra B', user_jefe.id)
    session.add(Asignacion(obra_id=a.id, user_id=user_operario.id, fecha=dia))
    session.commit()

    r = authenticated_client.post('/api/v6/assign', json={
        'worker_id': user_operario.id,
        'target_obra_id': b.id,
        'source_obra_id': a.id,
        'selected_dates': [dia.isoformat()],
        'overwrite_mode': 'check',
    })
    data = r.get_json()
    assert r.status_code == 200, data
    assert data.get('success') is True, data
    assert not data.get('conflict')

    session.expire_all()
    session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
    assert _obras_de(session, user_operario.id, dia) == [b.id]


def test_planificador_traslado_con_conflicto_no_vacia_origen(
    authenticated_client, tenant_soltec, session, user_operario, user_jefe
):
    session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
    dia = _proximo_laborable()
    a = _obra(session, 'TRA', 'Origen', user_jefe.id)
    b = _obra(session, 'TRB', 'Destino', user_jefe.id)
    c = _obra(session, 'TRC', 'Tercera', user_jefe.id)
    session.add(Asignacion(obra_id=a.id, user_id=user_operario.id, fecha=dia))
    session.add(Asignacion(obra_id=c.id, user_id=user_operario.id, fecha=dia))
    session.commit()

    r = authenticated_client.post('/api/v6/planificador/action', json={
        'worker_id': user_operario.id,
        'target_obra_id': b.id,
        'old_obra_id': a.id,
        'start_date': dia.isoformat(),
        'end_date': dia.isoformat(),
        'overwrite_mode': 'check',
    })
    data = r.get_json()
    assert data.get('conflict') is True, data
    # El conflicto es con la tercera obra, nunca con la propia origen.
    assert 'Tercera' in str(data.get('conflict_details'))
    assert 'Origen' not in str(data.get('conflict_details'))

    session.expire_all()
    session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
    assert _obras_de(session, user_operario.id, dia) == sorted([a.id, c.id])


def test_free_workers_excluye_ausentes(
    authenticated_client, tenant_soltec, session, user_operario
):
    session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
    dia = _proximo_laborable()
    session.add(AusenciaPlanificada(
        user_id=user_operario.id, fecha_inicio=dia, fecha_fin=dia,
        tipo='Vacaciones', estado='aprobada',
    ))
    session.commit()

    r = authenticated_client.get(f'/api/v6/free_workers?date={dia.isoformat()}')
    data = r.get_json()
    assert data['success'] is True
    assert user_operario.id not in [w['id'] for w in data['workers']]
