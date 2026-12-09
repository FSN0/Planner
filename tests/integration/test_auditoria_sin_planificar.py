"""Auditoría de fichajes → «Sin planificar».

Personal de la empresa principal del cuadrante sin planificación en el día
(subcontratas fuera), con última / próxima asignación, si fichó igualmente y
si está de vacaciones o baja.
"""
from datetime import datetime, timedelta

from sqlalchemy import text
from werkzeug.security import generate_password_hash

from app.models import Asignacion, AusenciaPlanificada, Obra, RegistroFichaje, User
from app.utils.timezone_utils import today_local


def _sp(session, tenant):
    session.execute(text(f"SET search_path TO {tenant.schema_name}"))


def _miercoles_pasado():
    d = today_local() - timedelta(days=14)
    while d.weekday() != 2:
        d -= timedelta(days=1)
    return d


def _op(session, n, company, dni):
    u = User(email=f'op{n}@test.com', password_hash=generate_password_hash('x'), role='operario',
             name=f'Op{n}', lastname='Test', dni=dni, company_id=company.id, active=True)
    session.add(u)
    return u


def _escenario(session, tenant, user_operario, company_internal, company_subcontrata):
    _sp(session, tenant)
    dia = _miercoles_pasado()
    a = Obra(codigo='SP-A', nombre='Obra A', estado='En Curso')
    b = Obra(codigo='SP-B', nombre='Obra B', estado='En Curso')
    session.add_all([a, b])
    planificado = _op(session, 2, company_internal, '70000002B')
    sub = _op(session, 3, company_subcontrata, '70000003C')
    ficho = _op(session, 4, company_internal, '70000004D')
    vacas = _op(session, 5, company_internal, '70000005E')
    session.commit()
    session.add_all([
        # user_operario: libre ese día; estuvo en A 3 días antes, vuelve a B 2 días después
        Asignacion(obra_id=a.id, user_id=user_operario.id, fecha=dia - timedelta(days=3)),
        Asignacion(obra_id=b.id, user_id=user_operario.id, fecha=dia + timedelta(days=2)),
        Asignacion(obra_id=a.id, user_id=planificado.id, fecha=dia),
        RegistroFichaje(user_id=ficho.id, fecha=dia, obra_real_id=b.id,
                        check_in=datetime.combine(dia, datetime.min.time()) + timedelta(hours=7),
                        estado='Paracaidista'),
        AusenciaPlanificada(user_id=vacas.id, fecha_inicio=dia - timedelta(days=1),
                            fecha_fin=dia + timedelta(days=4), tipo='Vacaciones'),
    ])
    session.commit()
    return dia, a, b, {'planificado': planificado, 'sub': sub, 'ficho': ficho, 'vacas': vacas}


def test_servicio(app, session, tenant_soltec, user_admin, user_operario, company_internal, company_subcontrata):
    from flask import g
    from app.services.auditoria_sin_planificar_service import sin_planificar_dia

    dia, a, b, u = _escenario(session, tenant_soltec, user_operario, company_internal, company_subcontrata)
    with app.test_request_context():
        g.current_tenant = tenant_soltec
        _sp(session, tenant_soltec)
        data = sin_planificar_dia(user_admin, dia=dia)

    por_id = {p['user_id']: p for p in data['personas']}
    assert u['planificado'].id not in por_id      # tiene plan
    assert u['sub'].id not in por_id              # subcontrata
    assert por_id[u['ficho'].id]['estado'] == 'ficho'
    assert por_id[u['ficho'].id]['fichaje']['obra_id'] == b.id
    assert por_id[u['vacas'].id]['estado'] == 'ausente'
    assert por_id[u['vacas'].id]['ausencia']['tipo'] == 'Vacaciones'
    p = por_id[user_operario.id]
    assert p['estado'] == 'disponible'
    assert p['ultima']['obra_id'] == a.id and p['ultima']['hace'] == 3
    assert p['proxima']['obra_id'] == b.id and p['proxima']['en'] == 2
    # Orden: primero quien fichó sin plan, las ausencias al final
    assert data['personas'][0]['user_id'] == u['ficho'].id
    assert data['personas'][-1]['user_id'] == u['vacas'].id
    assert data['totales']['ficho'] == 1 and data['totales']['ausente'] == 1


def test_endpoint_y_pestana(authenticated_client, session, tenant_soltec, user_operario, company_internal, company_subcontrata):
    from tests.integration.test_auditoria_cola_cumplimiento import _activar_auditoria
    dia, _a, _b, _u = _escenario(session, tenant_soltec, user_operario, company_internal, company_subcontrata)
    _activar_auditoria(session, tenant_soltec)
    _sp(session, tenant_soltec)
    r = authenticated_client.get(f'/sync/auditoria/sin_planificar?fecha={dia.isoformat()}')
    data = r.get_json()
    assert r.status_code == 200 and data['success']
    assert data['hoy'] == dia.isoformat() and data['es_hoy'] is False
    assert any(p['nombre'] == 'Juan Operario' for p in data['personas'])
    html = authenticated_client.get('/sync/auditoria?tab=sin_planificar').get_data(as_text=True)
    assert 'data-tab="sin_planificar"' in html and 'data-panel="sin_planificar"' in html
