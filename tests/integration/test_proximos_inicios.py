"""Próximos inicios de obra: Inicio (bloque arriba) y planificador (fila tramada).

Obras pre-contratadas / contratadas en Odoo que aún no han empezado:
  - en Inicio salen ordenadas por fecha de inicio;
  - en el planificador su fila sale tramada hasta el día de inicio.
"""
from datetime import timedelta

from sqlalchemy import text

from app.models import Asignacion, Obra
from app.utils.timezone_utils import today_local


def _obras(session, tenant, user_jefe, user_operario):
    session.execute(text(f"SET search_path TO {tenant.schema_name}"))
    hoy = today_local()
    tarde = Obra(codigo='PI-3', nombre='Obra que empieza tarde', estado='Contratada',
                 fecha_inicio=hoy + timedelta(days=20), jefe_obra_id=user_jefe.id)
    pronto = Obra(codigo='PI-1', nombre='Obra que empieza pronto', estado='Pre-contratada',
                  fecha_inicio=hoy + timedelta(days=3))
    vencida = Obra(codigo='PI-0', nombre='Obra con fecha pasada', estado='Contratada',
                   fecha_inicio=hoy - timedelta(days=40))
    sin_fecha = Obra(codigo='PI-9', nombre='Obra sin fecha', estado='Contratada')
    en_curso = Obra(codigo='PI-X', nombre='Obra ya en marcha', estado='En Curso',
                    fecha_inicio=hoy + timedelta(days=5))
    session.add_all([tarde, pronto, vencida, sin_fecha, en_curso])
    session.commit()
    session.add(Asignacion(obra_id=tarde.id, user_id=user_operario.id,
                           fecha=hoy + timedelta(days=21)))
    session.commit()
    return {'tarde': tarde, 'pronto': pronto, 'vencida': vencida,
            'sin_fecha': sin_fecha, 'en_curso': en_curso, 'hoy': hoy}


def test_servicio_agrupa_y_ordena(app, session, tenant_soltec, user_admin, user_jefe, user_operario):
    o = _obras(session, tenant_soltec, user_jefe, user_operario)
    from flask import g
    from app.services.proximos_inicios_service import proximos_inicios_obra

    with app.test_request_context():
        g.current_tenant = tenant_soltec
        session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
        pi = proximos_inicios_obra(user_admin)

    assert [i['obra'].codigo for i in pi['proximas']] == ['PI-1', 'PI-3']
    assert pi['proximas'][0]['dias'] == 3
    assert pi['proximas'][0]['es_pre'] is True
    assert pi['proximas'][1]['planificados'] == 1
    assert [i['obra'].codigo for i in pi['vencidas']] == ['PI-0']
    assert [i['obra'].codigo for i in pi['sin_fecha']] == ['PI-9']
    # Una obra ya en curso no es un «próximo inicio»
    todas = pi['proximas'] + pi['vencidas'] + pi['sin_fecha']
    assert o['en_curso'].id not in {i['obra'].id for i in todas}


def test_inicio_muestra_bloque(authenticated_client, session, tenant_soltec, user_jefe, user_operario):
    _obras(session, tenant_soltec, user_jefe, user_operario)
    session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
    r = authenticated_client.get('/admin/panel')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'Próximos inicios de obra' in html
    # Orden por fecha: la que empieza pronto va antes
    assert html.index('Obra que empieza pronto') < html.index('Obra que empieza tarde')
    assert 'Obra ya en marcha' not in html.split('id="proximosInicios"')[1].split('</section>')[0]


def test_planificador_trama_hasta_inicio(authenticated_client, session, tenant_soltec, user_jefe, user_operario):
    o = _obras(session, tenant_soltec, user_jefe, user_operario)
    session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
    hoy = o['hoy']
    qs = f"start={hoy.isoformat()}&end={(hoy + timedelta(days=30)).isoformat()}"

    res = authenticated_client.get('/admin/api/planificador/resources?' + qs).get_json()
    por_id = {r['id']: r for r in res}
    assert por_id[str(o['pronto'].id)]['previa_inicio'] is True
    assert por_id[str(o['en_curso'].id)]['previa_inicio'] is False

    evs = authenticated_client.get('/admin/api/planificador/events?' + qs).get_json()
    tramas = {e['resourceId']: e for e in evs if e.get('className') == 'obra-previa-inicio'}
    assert tramas[str(o['pronto'].id)]['end'] == o['pronto'].fecha_inicio.isoformat()
    assert str(o['en_curso'].id) not in tramas
