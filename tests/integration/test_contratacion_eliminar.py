"""Contratación: eliminar una contratación en curso con todos sus ficheros."""
from datetime import date

import pytest
from sqlalchemy import text

from app.models import ContratoFirma, DocumentoAporte, DocumentoTipo, User


def _sp(session, tenant):
    session.execute(text(f"SET search_path TO {tenant.schema_name}"))


def _login(tenant_client):
    return tenant_client.post('/auth/login', data={'email': 'admin@test.com', 'password': 'admin123'})


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    docs = tmp_path / 'docs'
    firmas = tmp_path / 'firmas'
    docs.mkdir()
    firmas.mkdir()
    monkeypatch.setattr('app.services.documentacion_service._directorio', lambda: str(docs))
    monkeypatch.setattr('app.services.firma_contrato_service._directorio', lambda: str(firmas))
    return docs, firmas


def _persona(session, tenant, company, **kw):
    _sp(session, tenant)
    datos = dict(
        email='candidata@gmail.com', password_hash='x', role='operario',
        name='Lucía', lastname='Pérez', dni='11111111H', telefono='600123456',
        numero_cuenta='ES7620770024003102575766', company_id=company.id, active=True,
        email_verified=True, hiring_state='contratacion',
    )
    datos.update(kw)
    u = User(**datos)
    session.add(u)
    session.commit()
    return u


def test_eliminar_borra_documentos_contrato_y_ficheros(tenant_client, session, tenant_soltec,
                                                       company_internal, user_admin, dirs):
    docs, firmas = dirs
    u = _persona(session, tenant_soltec, company_internal)
    tipo = DocumentoTipo(codigo='t_dni_del', nombre='DNI', ambito='empleado', audiencia='interno',
                         fase_contratacion=1, orden=1)
    session.add(tipo)
    session.flush()
    for nombre, vigente in (('a.jpg', True), ('viejo.jpg', False)):
        (docs / nombre).write_bytes(b'x')
        session.add(DocumentoAporte(tipo_id=tipo.id, user_id=u.id, archivo_path=nombre,
                                    estado='subido', vigente=vigente))
    (docs / 'de_otro.jpg').write_bytes(b'x')
    (firmas / 'contrato.pdf').write_bytes(b'%PDF')
    (firmas / 'garabato.png').write_bytes(b'png')
    session.add(ContratoFirma(user_id=u.id, estado='pendiente_empresa', original_path='contrato.pdf',
                              original_sha256='0' * 64, trab_firma_path='garabato.png'))
    session.commit()
    uid = u.id

    _login(tenant_client)
    html = tenant_client.get(f'/admin/contratacion/{uid}').get_data(as_text=True)
    assert 'Eliminar contratación' in html

    r = tenant_client.post(f'/admin/contratacion/{uid}/eliminar')
    assert r.status_code == 302 and r.headers['Location'].endswith('/admin/contratacion')

    session.expire_all()
    _sp(session, tenant_soltec)
    assert DocumentoAporte.query.filter_by(user_id=uid).count() == 0
    assert ContratoFirma.query.filter_by(user_id=uid).count() == 0
    u = session.get(User, uid)
    assert u.is_deleted and not u.active and u.hiring_state is None
    assert u.telefono is None and u.numero_cuenta is None
    assert 'candidata' not in u.email and '11111111H' not in u.dni
    assert sorted(p.name for p in docs.iterdir()) == ['de_otro.jpg']
    assert list(firmas.iterdir()) == []
    # Ya no está ni en la lista ni se puede abrir la ficha.
    lista = tenant_client.get('/admin/contratacion').get_data(as_text=True)
    assert 'Lucía Pérez eliminada' in lista  # el aviso
    assert lista.count('Lucía') == 1         # y nada más: ya no sale en la lista
    assert tenant_client.get(f'/admin/contratacion/{uid}').status_code == 404
    # El correo queda libre para volver a darla de alta.
    _sp(session, tenant_soltec)
    assert User.query.filter_by(email='candidata@gmail.com').first() is None


def test_no_se_elimina_una_contratacion_ya_cerrada(tenant_client, session, tenant_soltec,
                                                   company_internal, user_admin, dirs):
    u = _persona(session, tenant_soltec, company_internal, hiring_state=None, fecha_inicio=date(2026, 12, 1))
    uid = u.id
    _login(tenant_client)
    html = tenant_client.get(f'/admin/contratacion/{uid}').get_data(as_text=True)
    assert 'Eliminar contratación' not in html
    tenant_client.post(f'/admin/contratacion/{uid}/eliminar')
    session.expire_all()
    _sp(session, tenant_soltec)
    assert not session.get(User, uid).is_deleted


def test_eliminar_exige_permiso_de_escritura(tenant_client, session, tenant_soltec,
                                             company_internal, user_jefe, dirs):
    u = _persona(session, tenant_soltec, company_internal)
    uid = u.id
    tenant_client.post('/auth/login', data={'email': user_jefe.email, 'password': 'jefe123'})
    tenant_client.post(f'/admin/contratacion/{uid}/eliminar')
    session.expire_all()
    _sp(session, tenant_soltec)
    assert not session.get(User, uid).is_deleted
