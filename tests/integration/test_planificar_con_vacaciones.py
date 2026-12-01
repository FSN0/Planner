"""Planificar un rango con vacaciones en medio: se asignan los demás días y se
saltan solo los de ausencia (antes se bloqueaba todo el rango)."""
from datetime import date, timedelta

from sqlalchemy import text

from app.models import Asignacion, AusenciaPlanificada, Obra


def _lunes_proximo():
    d = date.today() + timedelta(days=14)
    while d.weekday() != 0:
        d += timedelta(days=1)
    return d


def test_rango_con_vacaciones_asigna_el_resto(
    authenticated_client, tenant_soltec, session, user_operario, user_jefe
):
    session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
    lunes = _lunes_proximo()
    dias = [lunes + timedelta(days=i) for i in range(5)]
    obra = Obra(codigo='VAC1', nombre='Obra vacaciones', fecha_inicio=date(2024, 1, 1),
                estado='En Curso', jefe_obra_id=user_jefe.id)
    session.add(obra)
    session.add(AusenciaPlanificada(
        user_id=user_operario.id, fecha_inicio=dias[1], fecha_fin=dias[2],
        tipo='Vacaciones', estado='aprobada',
    ))
    session.commit()
    obra_id, worker_id = obra.id, user_operario.id

    r = authenticated_client.post('/api/v6/assign', json={
        'worker_id': worker_id,
        'target_obra_id': obra_id,
        'selected_dates': [d.isoformat() for d in dias],
        'overwrite_mode': 'check',
    })
    data = r.get_json()
    assert r.status_code == 200, data
    assert data.get('success') is True, data
    assert 'ausencia' in (data.get('message') or ''), data

    session.expire_all()
    session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
    fechas = sorted(a.fecha for a in session.query(Asignacion).filter_by(
        user_id=worker_id, obra_id=obra_id).all())
    assert fechas == [dias[0], dias[3], dias[4]]


def test_rango_todo_vacaciones_sigue_avisando(
    authenticated_client, tenant_soltec, session, user_operario, user_jefe
):
    session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
    lunes = _lunes_proximo()
    obra = Obra(codigo='VAC2', nombre='Obra vacaciones 2', fecha_inicio=date(2024, 1, 1),
                estado='En Curso', jefe_obra_id=user_jefe.id)
    session.add(obra)
    session.add(AusenciaPlanificada(
        user_id=user_operario.id, fecha_inicio=lunes, fecha_fin=lunes + timedelta(days=1),
        tipo='Vacaciones', estado='aprobada',
    ))
    session.commit()

    r = authenticated_client.post('/api/v6/assign', json={
        'worker_id': user_operario.id,
        'target_obra_id': obra.id,
        'selected_dates': [lunes.isoformat(), (lunes + timedelta(days=1)).isoformat()],
        'overwrite_mode': 'check',
    })
    data = r.get_json()
    assert data.get('success') is False
    assert data.get('conflict_type') == 'leave'
