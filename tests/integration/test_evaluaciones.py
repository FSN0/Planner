"""Módulo Evaluaciones: periodos de evaluación obligatoria para jefes de obra.

- Candidatos: operarios con >= N días FICHADOS en obras del jefe (por jefe y
  operario, sumando todas sus obras).
- Cada evaluación es una valoración normal (Rating) y cuenta para la reputación.
- Al acabar el plazo se cierra; solo un admin lo reabre.
- Apertura automática en las fechas configuradas, una sola vez.
"""
from datetime import date, datetime, timedelta

import pytest
from flask import g
from sqlalchemy import text
from werkzeug.security import generate_password_hash

from app.models import (
    EvaluacionJefe,
    EvaluacionPeriodo,
    EvaluacionTarea,
    Obra,
    Rating,
    RegistroFichaje,
    User,
)


def _sp(session, tenant):
    session.execute(text(f"SET search_path TO {tenant.schema_name}"))


def _user(session, n, role='operario', **kw):
    u = User(
        email=f'u{n}@test.com', password_hash=generate_password_hash('x'),
        role=role, name=f'Op{n}', lastname='Test', dni=f'9{n:07d}Z',
        active=True, email_verified=True, **kw,
    )
    session.add(u)
    session.flush()
    return u


def _fichar(session, user, obra, desde, dias, con_entrada=True):
    for i in range(dias):
        f = desde + timedelta(days=i)
        session.add(RegistroFichaje(
            user_id=user.id, fecha=f, obra_real_id=obra.id, estado='Correcto',
            check_in=datetime.combine(f, datetime.min.time()) + timedelta(hours=8) if con_entrada else None,
        ))


@pytest.fixture
def escenario(app, session, tenant_soltec, user_jefe, user_admin, company_internal):
    """Jefe con dos obras; varios operarios con distintos días fichados."""
    _sp(session, tenant_soltec)
    o1 = Obra(codigo='EV-1', nombre='Obra uno', estado='En Curso', jefe_obra_id=user_jefe.id)
    o2 = Obra(codigo='EV-2', nombre='Obra dos', estado='En Curso', jefe_obra_id=user_jefe.id)
    otro_jefe = _user(session, 50, role='jefe_obra')
    o3 = Obra(codigo='EV-3', nombre='Obra tres', estado='En Curso', jefe_obra_id=otro_jefe.id)
    session.add_all([o1, o2, o3])
    session.flush()

    base = date(2026, 1, 5)
    mucho = _user(session, 1)      # 20 días en o1 → entra
    repartido = _user(session, 2)  # 8 en o1 + 8 en o2 = 16 → entra (suma por jefe)
    poco = _user(session, 3)       # 10 días → no entra
    sin_entrada = _user(session, 4)  # 20 registros sin check_in → no entra
    de_los_dos = _user(session, 5)   # 15 con cada jefe → entra en los dos
    borrado = _user(session, 6, is_deleted=True)  # 30 días pero borrado → no
    _fichar(session, mucho, o1, base, 20)
    _fichar(session, repartido, o1, base, 8)
    _fichar(session, repartido, o2, base + timedelta(days=8), 8)
    _fichar(session, poco, o1, base, 10)
    _fichar(session, sin_entrada, o1, base, 20, con_entrada=False)
    _fichar(session, de_los_dos, o1, base, 15)
    _fichar(session, de_los_dos, o3, base + timedelta(days=20), 15)
    _fichar(session, borrado, o1, base, 30)
    # El propio jefe fichando en su obra no se evalúa a sí mismo
    _fichar(session, user_jefe, o1, base, 30)
    # Fuera de la ventana no cuenta
    _fichar(session, poco, o1, date(2025, 6, 1), 30)
    session.commit()

    ctx = app.test_request_context()
    ctx.push()
    g.current_tenant = tenant_soltec
    _sp(session, tenant_soltec)
    yield {
        'jefe': user_jefe, 'admin': user_admin, 'otro_jefe': otro_jefe,
        'mucho': mucho, 'repartido': repartido, 'poco': poco,
        'sin_entrada': sin_entrada, 'de_los_dos': de_los_dos, 'borrado': borrado,
        'desde': date(2026, 1, 1), 'hasta': date(2026, 6, 30),
    }
    ctx.pop()


def _cfg(**kw):
    from app.services.evaluaciones_service import save_config
    base = {'auto': False, 'veces': 2, 'primera_fecha': '01-15', 'min_dias': 15,
            'plazo_dias': 15, 'motivo_obligatorio': True}
    base.update(kw)
    return save_config(base)


def test_candidatos_por_jefe_y_operario(escenario):
    from app.services.evaluaciones_service import calcular_candidatos
    e = escenario
    c = calcular_candidatos(e['desde'], e['hasta'], 15)
    jefe = {u: d for u, d in c[e['jefe'].id]}
    assert jefe == {e['mucho'].id: 20, e['repartido'].id: 16, e['de_los_dos'].id: 15}
    assert {u for u, _ in c[e['otro_jefe'].id]} == {e['de_los_dos'].id}


def test_abrir_evaluar_y_reputacion(escenario, session):
    from app.services.evaluaciones_service import abrir_periodo, evaluar, resumen_jefe
    e = escenario
    _cfg()
    p = abrir_periodo(apertura=date.today(), ventana_desde=e['desde'], ventana_hasta=e['hasta'])
    session.commit()

    ej = EvaluacionJefe.query.filter_by(periodo_id=p.id, jefe_id=e['jefe'].id).one()
    assert ej.fecha_limite == date.today() + timedelta(days=14)
    assert ej.tareas.count() == 3

    r = resumen_jefe(e['jefe'])
    assert r.visible and r.abierto and r.pendientes == 3

    tarea = ej.tareas.filter_by(user_id=e['mucho'].id).one()
    with pytest.raises(ValueError):  # motivo obligatorio
        evaluar(tarea.id, e['jefe'], {'actitud': 4, 'conocimiento': 3})
    with pytest.raises(ValueError):  # las dos notas
        evaluar(tarea.id, e['jefe'], {'actitud': 4, 'reason': 'ok'})
    evaluar(tarea.id, e['jefe'], {'actitud': 4, 'conocimiento': 3, 'reason': 'Cumple'})
    session.commit()

    rating = Rating.query.filter_by(user_id=e['mucho'].id).one()
    assert rating.evaluacion_periodo_id == p.id
    assert rating.created_by_id == e['jefe'].id
    assert rating.score == 3.5 and rating.is_active
    session.refresh(e['mucho'])
    assert e['mucho'].reputation_count == 1
    assert e['mucho'].reputation_score == 3.5

    # Corregir mientras está abierto: misma valoración, no una nueva
    evaluar(tarea.id, e['jefe'], {'actitud': 5, 'conocimiento': 5, 'reason': 'Mejor'})
    session.commit()
    assert Rating.query.filter_by(user_id=e['mucho'].id).count() == 1
    assert resumen_jefe(e['jefe']).pendientes == 2

    # Otro jefe no puede tocar la tarea
    with pytest.raises(LookupError):
        evaluar(tarea.id, e['otro_jefe'], {'actitud': 1, 'conocimiento': 1, 'reason': 'x'})


def test_motivo_opcional_si_la_empresa_lo_quiere(escenario, session):
    from app.services.evaluaciones_service import abrir_periodo, evaluar
    e = escenario
    _cfg(motivo_obligatorio=False)
    p = abrir_periodo(ventana_desde=e['desde'], ventana_hasta=e['hasta'])
    session.commit()
    t = (EvaluacionTarea.query.join(EvaluacionJefe)
         .filter(EvaluacionJefe.periodo_id == p.id, EvaluacionJefe.jefe_id == e['jefe'].id).first())
    evaluar(t.id, e['jefe'], {'actitud': 2, 'conocimiento': 2})
    session.commit()
    assert t.estado == 'hecha'


def test_plazo_cerrado_y_reapertura(escenario, session):
    from app.services.evaluaciones_service import (
        abrir_periodo, evaluar, reabrir_plazo, resumen_jefe,
    )
    e = escenario
    _cfg(plazo_dias=7)
    p = abrir_periodo(apertura=date.today() - timedelta(days=10),
                      ventana_desde=e['desde'], ventana_hasta=e['hasta'])
    session.commit()
    ej = EvaluacionJefe.query.filter_by(periodo_id=p.id, jefe_id=e['jefe'].id).one()
    t = ej.tareas.first()

    r = resumen_jefe(e['jefe'])
    assert r.visible and not r.abierto and r.cerrado_con_pendientes

    with pytest.raises(PermissionError):
        evaluar(t.id, e['jefe'], {'actitud': 3, 'conocimiento': 3, 'reason': 'x'})

    reabrir_plazo(ej.id, e['admin'])
    session.commit()
    assert ej.fecha_limite == date.today() + timedelta(days=6)
    assert ej.reaperturas == 1
    evaluar(t.id, e['jefe'], {'actitud': 3, 'conocimiento': 3, 'reason': 'x'})
    session.commit()
    assert resumen_jefe(e['jefe']).abierto


def test_no_procede_y_deshacer(escenario, session):
    from app.services.evaluaciones_service import (
        abrir_periodo, deshacer_no_procede, evaluar, marcar_no_procede,
    )
    e = escenario
    _cfg()
    p = abrir_periodo(ventana_desde=e['desde'], ventana_hasta=e['hasta'])
    session.commit()
    ej = EvaluacionJefe.query.filter_by(periodo_id=p.id, jefe_id=e['jefe'].id).one()
    t = ej.tareas.filter_by(user_id=e['repartido'].id).one()
    evaluar(t.id, e['jefe'], {'actitud': 1, 'conocimiento': 1, 'reason': 'x'})
    session.commit()
    marcar_no_procede(t.id, e['jefe'], 'Apenas coincidimos')
    session.commit()
    assert t.estado == 'no_procede' and t.rating_id is None
    # La valoración que había hecho deja de contar
    assert Rating.query.filter_by(user_id=e['repartido'].id).count() == 0
    deshacer_no_procede(t.id, e['jefe'])
    session.commit()
    assert t.estado == 'pendiente'


def test_fechas_y_apertura_automatica(escenario, session):
    from app.services.evaluaciones_service import (
        apertura_automatica_pendiente, fechas_programadas, tick_apertura_automatica,
    )
    cfg = _cfg(veces=2, primera_fecha='01-15', auto=False)
    assert fechas_programadas(2027, cfg) == [date(2027, 1, 15), date(2027, 7, 15)]
    assert fechas_programadas(2027, dict(cfg, veces=4)) == [
        date(2027, 1, 15), date(2027, 4, 15), date(2027, 7, 15), date(2027, 10, 15)]

    # Apagado: no abre nada
    assert tick_apertura_automatica(date(2027, 7, 15)) is None

    _cfg(veces=2, primera_fecha='01-15', auto=True)
    assert apertura_automatica_pendiente(date(2027, 7, 14)) is None
    p = tick_apertura_automatica(date(2027, 7, 16))  # margen de días
    session.commit()
    assert p is not None and p.fecha_programada == date(2027, 7, 15) and p.origen == 'auto'
    # Ventana por defecto: los 6 meses anteriores (no había periodo previo)
    assert p.ventana_hasta == date(2027, 7, 15)
    # Una sola vez
    assert tick_apertura_automatica(date(2027, 7, 17)) is None
    # Muy pasado el día programado no abre de golpe
    assert apertura_automatica_pendiente(date(2027, 1, 30)) is None


def _login(tenant_client, email, password):
    return tenant_client.post('/auth/login', data={'email': email, 'password': password})


def test_pantallas_jefe_y_admin(app, tenant_client, session, tenant_soltec, user_jefe,
                                user_admin, company_internal):
    _sp(session, tenant_soltec)
    obra = Obra(codigo='EV-9', nombre='Obra web', estado='En Curso', jefe_obra_id=user_jefe.id)
    session.add(obra)
    session.flush()
    op = _user(session, 7)
    _fichar(session, op, obra, date.today() - timedelta(days=40), 20)
    session.commit()

    with app.test_request_context():
        g.current_tenant = tenant_soltec
        _sp(session, tenant_soltec)
        from app.services.evaluaciones_service import abrir_periodo
        _cfg()
        abrir_periodo()
        session.commit()

    _login(tenant_client, 'jefe@test.com', 'jefe123')
    r = tenant_client.get('/evaluaciones/')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'Op7 Test' in html and 'Toca evaluar' in html

    # En otra página: pestaña en el menú y aviso abajo
    r = tenant_client.get('/jefe/panel', follow_redirects=True)
    html = r.get_data(as_text=True)
    assert '/evaluaciones/' in html
    assert 'id="evalAviso"' in html

    _sp(session, tenant_soltec)
    t = EvaluacionTarea.query.filter_by(user_id=op.id).one()
    r = tenant_client.post(f'/evaluaciones/api/tarea/{t.id}/evaluar',
                           json={'actitud': 4, 'conocimiento': 4, 'reason': 'Bien'})
    assert r.status_code == 200 and r.get_json()['success']

    # El jefe no entra en la gestión
    # (el manejador de 403 de la app redirige fuera)
    r = tenant_client.get('/evaluaciones/gestion')
    assert r.status_code in (302, 403) and 'evaluaciones/gestion' not in (r.headers.get('Location') or '')
    tenant_client.get('/auth/logout')

    _login(tenant_client, 'admin@test.com', 'admin123')
    r = tenant_client.get('/evaluaciones/gestion')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'Carlos Jefe' in html
    r = tenant_client.post('/evaluaciones/gestion/config', data={
        'veces': '1', 'primera_fecha': '03-01', 'min_dias': '10', 'plazo_dias': '7',
    })
    assert r.status_code == 302
    with app.test_request_context():
        g.current_tenant = tenant_soltec
        _sp(session, tenant_soltec)
        from app.services.evaluaciones_service import get_config
        cfg = get_config()
    assert cfg['veces'] == 1 and cfg['min_dias'] == 10 and cfg['plazo_dias'] == 7
    assert cfg['auto'] is False and cfg['motivo_obligatorio'] is False


def test_modulo_apagado(tenant_client, session, tenant_soltec, user_admin):
    tenant_soltec.modulos_activos = dict(tenant_soltec.modulos_activos or {}, evaluaciones=False)
    session.commit()
    _login(tenant_client, 'admin@test.com', 'admin123')
    assert tenant_client.get('/evaluaciones/gestion').status_code == 404
