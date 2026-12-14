"""Contratación: exportar documentación (ZIP) y botón de Odoo (solo maqueta)."""
import io
import zipfile
from datetime import date

import pytest
from sqlalchemy import text

from app.models import DocumentoAporte, DocumentoTipo, User


def _sp(session, tenant):
    session.execute(text(f"SET search_path TO {tenant.schema_name}"))


def _login(tenant_client):
    return tenant_client.post('/auth/login', data={'email': 'admin@test.com', 'password': 'admin123'})


@pytest.fixture
def con_odoo(session, tenant_soltec):
    tenant_soltec.modulos_activos = {**(tenant_soltec.modulos_activos or {}), 'odoo': True}
    session.commit()
    return tenant_soltec


@pytest.fixture
def sin_llamadas_a_odoo(monkeypatch):
    def _prohibido():
        raise AssertionError('La maqueta no debe conectar con Odoo')
    monkeypatch.setattr('app.sync.dispatcher.get_sync_adapter', _prohibido)


@pytest.fixture
def contratado(session, tenant_soltec, company_internal, user_admin):
    _sp(session, tenant_soltec)
    u = User(
        email='ana.nueva@gmail.com', password_hash='x', role='operario',
        name='Ana María', lastname='García López', dni='12345678Z',
        telefono='600111222', company_id=company_internal.id, active=True,
        email_verified=True, hiring_state=None, fecha_inicio=date(2026, 12, 1),
    )
    session.add(u)
    session.commit()
    return u


# ------------------------------------------------------- Odoo (solo maqueta)

def test_boton_odoo_es_maqueta(tenant_client, session, con_odoo, contratado, sin_llamadas_a_odoo):
    _login(tenant_client)
    html = tenant_client.get(f'/admin/contratacion/{contratado.id}').get_data(as_text=True)
    assert 'Crear contacto en Odoo' in html
    assert 'Todavía no está activo' in html
    assert 'GARCÍA LÓPEZ ANA MARÍA' in html


def test_boton_odoo_solo_con_alta_cerrada(tenant_client, session, con_odoo, contratado, sin_llamadas_a_odoo):
    _sp(session, con_odoo)
    u = session.get(User, contratado.id)
    u.hiring_state = 'fase2'
    session.commit()
    _login(tenant_client)
    html = tenant_client.get(f'/admin/contratacion/{contratado.id}').get_data(as_text=True)
    assert 'Crear contacto en Odoo' not in html
    assert 'Exportar documentación' in html


def test_boton_odoo_no_sale_si_ya_esta_enlazado(tenant_client, session, con_odoo, contratado, sin_llamadas_a_odoo):
    _sp(session, con_odoo)
    u = session.get(User, contratado.id)
    u.external_ids = {'odoo': '392', 'odoo_model': 'hr.employee'}
    session.commit()
    _login(tenant_client)
    html = tenant_client.get(f'/admin/contratacion/{contratado.id}').get_data(as_text=True)
    assert 'Crear contacto en Odoo' not in html and 'En Odoo' in html


def test_sin_modulo_odoo_no_hay_boton(tenant_client, session, tenant_soltec, contratado):
    _login(tenant_client)
    html = tenant_client.get(f'/admin/contratacion/{contratado.id}').get_data(as_text=True)
    assert 'Crear contacto en Odoo' not in html


# ---------------------------------------------------------------------- ZIP

def test_exportar_zip(tenant_client, session, tenant_soltec, contratado, tmp_path, monkeypatch):
    monkeypatch.setattr('app.services.documentacion_service._directorio', lambda: str(tmp_path))
    _sp(session, tenant_soltec)
    dni = DocumentoTipo(codigo='t_dni', nombre='DNI/NIE por delante y por detrás', ambito='empleado',
                        audiencia='interno', fase_contratacion=1, orden=1,
                        slots_json='[{"codigo":"anverso","nombre":"Por delante"},{"codigo":"reverso","nombre":"Por detrás"}]')
    prl = DocumentoTipo(codigo='t_prl', nombre='Curso PRL 20h', ambito='empleado',
                        audiencia='interno', fase_contratacion=1, orden=2)
    session.add_all([dni, prl])
    session.flush()
    for nombre, tipo, slot, estado in (
        ('a.jpg', dni, 'anverso', 'validado'),
        ('b.PNG', dni, 'reverso', 'subido'),
        ('c.pdf', prl, None, 'rechazado'),
    ):
        (tmp_path / nombre).write_bytes(b'contenido ' + nombre.encode())
        session.add(DocumentoAporte(tipo_id=tipo.id, user_id=contratado.id, archivo_path=nombre,
                                    nombre_original=f'IMG_{nombre}', estado=estado, slot=slot, vigente=True))
    session.add(DocumentoAporte(tipo_id=prl.id, user_id=contratado.id, archivo_path='viejo.pdf',
                                estado='validado', vigente=False))
    session.commit()

    _login(tenant_client)
    r = tenant_client.get(f'/admin/contratacion/{contratado.id}/exportar')
    assert r.status_code == 200 and r.mimetype == 'application/zip'
    assert 'attachment' in r.headers['Content-Disposition']
    zf = zipfile.ZipFile(io.BytesIO(r.data))
    names = set(zf.namelist())
    carpeta = 'García López, Ana María - Documentación (12345678Z)'
    ficheros = {n.split('/', 1)[1] for n in names}
    assert all(n.startswith(carpeta + '/') for n in names), names
    assert any(f.endswith('DNI-NIE por delante y por detrás - Por delante.jpg') for f in ficheros), ficheros
    assert any(f.endswith('DNI-NIE por delante y por detrás - Por detrás.png') for f in ficheros), ficheros
    assert any(f.endswith('Curso PRL 20h (RECHAZADO).pdf') for f in ficheros), ficheros
    assert '00 - Índice.txt' in ficheros
    assert len(ficheros) == 4  # 3 vigentes + índice; el no vigente no entra
    assert not any('IMG_' in f for f in ficheros)
    indice = zf.read(f'{carpeta}/00 - Índice.txt').decode('utf-8')
    assert 'Por validar' in indice and 'Rechazado' in indice


def test_exportar_sin_documentos(tenant_client, session, tenant_soltec, contratado, tmp_path, monkeypatch):
    monkeypatch.setattr('app.services.documentacion_service._directorio', lambda: str(tmp_path))
    _login(tenant_client)
    r = tenant_client.get(f'/admin/contratacion/{contratado.id}/exportar')
    assert r.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(r.data)).namelist()
    assert len(names) == 1 and names[0].endswith('00 - Índice.txt')
