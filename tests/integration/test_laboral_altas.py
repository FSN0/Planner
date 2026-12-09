"""Solicitudes → Laboral: altas en obra con documentación por enviar.

- Asignación ligada a una solicitud → alta pendiente (una por persona/obra/solicitud).
- Asignación directa (sin solicitud) → también, salvo que se apague en Ajustes.
- Fechas pasadas → nada. Quitar gente → nada (solo altas).
- Pestaña visible según el permiso solicitudes_laboral; Personal y Vehículos
  según los suyos.
- Correo: evento laboral_alta (rol Laboral + «Otros correos»).
"""
from datetime import timedelta

from sqlalchemy import text
from werkzeug.security import generate_password_hash

from app.models import AltaLaboral, Asignacion, EmailNotifQueue, Obra, RolePermission, Solicitud, User
from app.utils.timezone_utils import today_local


def _sp(session, tenant):
    session.execute(text(f"SET search_path TO {tenant.schema_name}"))


def _base(session, tenant, user_jefe):
    _sp(session, tenant)
    hoy = today_local()
    obra = Obra(codigo='LAB-1', nombre='Obra Laboral', estado='En Curso', jefe_obra_id=user_jefe.id)
    session.add(obra)
    session.commit()
    sol = Solicitud(tipo='GENERICA', obra_id=obra.id, requested_by_id=user_jefe.id,
                    fecha_inicio=hoy, fecha_fin=hoy + timedelta(days=5), cantidad_solicitada=1)
    session.add(sol)
    session.commit()
    return obra, sol, hoy


def _altas(session, tenant):
    _sp(session, tenant)
    return AltaLaboral.query.order_by(AltaLaboral.id).all()


def test_asignacion_de_solicitud_crea_un_alta(app, session, tenant_soltec, user_jefe, user_operario):
    obra, sol, hoy = _base(session, tenant_soltec, user_jefe)
    for d in range(3):
        session.add(Asignacion(obra_id=obra.id, user_id=user_operario.id,
                               fecha=hoy + timedelta(days=d), solicitud_id=sol.id))
    session.commit()
    # Otro día de la misma solicitud más tarde: amplía, no duplica
    session.add(Asignacion(obra_id=obra.id, user_id=user_operario.id,
                           fecha=hoy + timedelta(days=4), solicitud_id=sol.id))
    session.commit()

    altas = _altas(session, tenant_soltec)
    assert len(altas) == 1
    a = altas[0]
    assert (a.obra_id, a.user_id, a.solicitud_id) == (obra.id, user_operario.id, sol.id)
    assert a.origen == 'solicitud' and a.estado == 'PENDIENTE'
    assert a.fecha_inicio == hoy and a.fecha_fin == hoy + timedelta(days=4)


def test_ligar_asignacion_existente_a_solicitud_crea_alta(app, session, tenant_soltec, user_jefe, user_operario):
    obra, sol, hoy = _base(session, tenant_soltec, user_jefe)
    asg = Asignacion(obra_id=obra.id, user_id=user_operario.id, fecha=hoy + timedelta(days=1))
    session.add(asg)
    session.commit()
    altas = _altas(session, tenant_soltec)
    assert len(altas) == 1 and altas[0].origen == 'directa'  # suelta: también avisa
    asg.solicitud_id = sol.id
    session.commit()
    altas = _altas(session, tenant_soltec)
    # Al ligarla a la solicitud se reaprovecha la misma línea, sin duplicar.
    assert len(altas) == 1
    assert altas[0].origen == 'solicitud' and altas[0].solicitud_id == sol.id


def test_directas_por_defecto_apagables_y_pasado_nunca(app, session, tenant_soltec, user_jefe, user_operario):
    from app.services.laboral_altas_service import set_altas_directas
    obra, _sol, hoy = _base(session, tenant_soltec, user_jefe)

    with app.test_request_context():
        _sp(session, tenant_soltec)
        set_altas_directas(False)
        session.commit()
    _sp(session, tenant_soltec)
    session.add(Asignacion(obra_id=obra.id, user_id=user_operario.id, fecha=hoy + timedelta(days=1)))
    session.commit()
    assert _altas(session, tenant_soltec) == []  # apagado en Ajustes

    with app.test_request_context():
        _sp(session, tenant_soltec)
        set_altas_directas(True)
        session.commit()
    _sp(session, tenant_soltec)
    session.add(Asignacion(obra_id=obra.id, user_id=user_operario.id, fecha=hoy - timedelta(days=3)))
    session.commit()
    assert _altas(session, tenant_soltec) == []  # en el pasado: nada que enviar

    session.add(Asignacion(obra_id=obra.id, user_id=user_operario.id, fecha=hoy + timedelta(days=2)))
    session.commit()
    session.add(Asignacion(obra_id=obra.id, user_id=user_operario.id, fecha=hoy + timedelta(days=3)))
    session.commit()
    altas = _altas(session, tenant_soltec)
    assert len(altas) == 1 and altas[0].origen == 'directa'
    assert altas[0].fecha_fin == hoy + timedelta(days=3)


def test_quitar_gente_no_genera_nada(app, session, tenant_soltec, user_jefe, user_operario):
    obra, sol, hoy = _base(session, tenant_soltec, user_jefe)
    asg = Asignacion(obra_id=obra.id, user_id=user_operario.id, fecha=hoy, solicitud_id=sol.id)
    session.add(asg)
    session.commit()
    session.delete(asg)
    session.commit()
    assert len(_altas(session, tenant_soltec)) == 1


def test_correo_a_laboral_y_otros_correos(app, session, tenant_soltec, user_jefe, user_operario, company_internal):
    from flask import g
    from app.services.laboral_altas_service import avisar_pendientes
    from app.services.notification_dispatch_service import set_event_extra_emails, set_event_settings

    obra, sol, hoy = _base(session, tenant_soltec, user_jefe)
    lab = User(email='laboral@test.com', password_hash=generate_password_hash('x'), role='laboral',
               name='Lola', lastname='Laboral', dni='55555555E', company_id=company_internal.id, active=True)
    session.add(lab)
    session.commit()
    with app.test_request_context():
        g.current_tenant = tenant_soltec
        _sp(session, tenant_soltec)
        set_event_settings('laboral_alta', 'debounce', ['laboral'])
        set_event_extra_emails('laboral_alta', 'prl@empresa.es; mal-correo')
        session.commit()
        _sp(session, tenant_soltec)
        session.add(Asignacion(obra_id=obra.id, user_id=user_operario.id, fecha=hoy, solicitud_id=sol.id))
        session.commit()
        _sp(session, tenant_soltec)
        assert avisar_pendientes() == 1
        _sp(session, tenant_soltec)
        filas = EmailNotifQueue.query.filter_by(event_key='laboral_alta').all()
        destinos = sorted(str(f.recipient_user_id or f.recipient_email) for f in filas)
        assert destinos == sorted([str(lab.id), "prl@empresa.es"])
        linea = filas[0].payload['lines'][0]
        assert 'LAB-1' in linea['subject']
        assert 'documentación' in linea['body']
        # No se vuelve a avisar
        assert avisar_pendientes() == 0


def _login(tenant_client, email, password):
    r = tenant_client.post('/auth/login', data={'email': email, 'password': password})
    assert r.status_code in (200, 302)


def test_pestanas_segun_permisos(tenant_client, app, session, tenant_soltec, user_jefe, user_operario, company_internal):
    obra, sol, hoy = _base(session, tenant_soltec, user_jefe)
    session.add(Asignacion(obra_id=obra.id, user_id=user_operario.id, fecha=hoy, solicitud_id=sol.id))
    session.commit()
    _sp(session, tenant_soltec)
    lab = User(email='laboral2@test.com', password_hash=generate_password_hash('lab123'), role='laboral',
               name='Lola', lastname='Laboral', dni='66666666F', company_id=company_internal.id, active=True)
    session.add(lab)
    # Laboral: solo su pestaña (Personal y Vehículos quitados en Permisos)
    for m in ('solicitudes', 'solicitudes_vehiculos'):
        row = RolePermission.query.filter_by(role='laboral', module=m).first() or RolePermission(role='laboral', module=m)
        row.can_read = row.can_write = row.can_execute = False
        session.add(row)
    session.commit()

    _login(tenant_client, 'laboral2@test.com', 'lab123')
    r = tenant_client.get('/admin/solicitudes')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'Altas en obra' in html and 'Obra Laboral' in html
    assert "seccion=vehiculos" not in html and "seccion=personal" not in html
    # Pedir personal a mano lleva a su pestaña
    assert 'Altas en obra' in tenant_client.get('/admin/solicitudes?seccion=personal').get_data(as_text=True)

    _sp(session, tenant_soltec)
    alta = AltaLaboral.query.first()
    r = tenant_client.post(f'/admin/solicitudes-laboral/{alta.id}/marcar', data={'enviada': '1'})
    assert r.status_code == 302
    _sp(session, tenant_soltec)
    session.expire_all()
    alta = AltaLaboral.query.first()
    assert alta.estado == 'ENVIADA' and alta.enviada_por_id == lab.id


def test_jefe_sin_permiso_no_ve_pestana_ni_marca(tenant_client, app, session, tenant_soltec, user_jefe, user_operario):
    obra, sol, hoy = _base(session, tenant_soltec, user_jefe)
    session.add(Asignacion(obra_id=obra.id, user_id=user_operario.id, fecha=hoy, solicitud_id=sol.id))
    session.commit()
    _sp(session, tenant_soltec)
    alta_id = AltaLaboral.query.first().id
    _login(tenant_client, 'jefe@test.com', 'jefe123')
    html = tenant_client.get('/admin/solicitudes?seccion=laboral').get_data(as_text=True)
    assert 'seccion=laboral' not in html
    r = tenant_client.post(f'/admin/solicitudes-laboral/{alta_id}/marcar', data={'enviada': '1'})
    assert r.status_code in (302, 403)
    _sp(session, tenant_soltec)
    session.expire_all()
    assert AltaLaboral.query.get(alta_id).estado == 'PENDIENTE'
