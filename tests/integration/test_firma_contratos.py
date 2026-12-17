"""Firma de contratos: oficina sube → trabajador firma (dedo + SMS) → empresa firma
(dedo o certificado con AutoFirma) → queda como documento validado.

El SMS no sale nunca: se intercepta el envío. AutoFirma se simula montando un
PDF con firma PAdES (revisión incremental) y un certificado autofirmado.
"""
import base64
import datetime as dt
import io
import re

import pytest
from sqlalchemy import text
from werkzeug.security import generate_password_hash

from app.models import ContratoFirma, DocumentoAporte, DocumentoTipo, RolePermission, User


# ------------------------------------------------------------------ utilidades

def _sp(session, tenant):
    session.execute(text(f"SET search_path TO {tenant.schema_name}"))


def _login(tc, email, pwd):
    tc.get('/auth/logout')
    return tc.post('/auth/login', data={'email': email, 'password': pwd})


def _pdf(paginas=2):
    from pypdf import PdfWriter
    w = PdfWriter()
    for _ in range(paginas):
        w.add_blank_page(595, 842)
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


def _firma_png():
    from PIL import Image, ImageDraw
    img = Image.new('RGBA', (400, 150), (255, 255, 255, 0))
    d = ImageDraw.Draw(img)
    d.line([(20, 120), (120, 20), (200, 110), (380, 30)], fill=(10, 30, 80, 255), width=6)
    out = io.BytesIO()
    img.save(out, format='PNG')
    return 'data:image/png;base64,' + base64.b64encode(out.getvalue()).decode()


def _png_vacio():
    from PIL import Image
    out = io.BytesIO()
    Image.new('RGBA', (400, 150), (255, 255, 255, 0)).save(out, format='PNG')
    return 'data:image/png;base64,' + base64.b64encode(out.getvalue()).decode()


def _cert_y_clave(cn='EMPRESA PRUEBA - REPRESENTANTE'):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    ahora = dt.datetime.utcnow()
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(0xABC123).not_valid_before(ahora).not_valid_after(ahora + dt.timedelta(days=30))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    return cert, key


def _firmar_como_autofirma(pre: bytes) -> bytes:
    """Revisión incremental con /ByteRange que cubre todo el fichero y CMS real."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.serialization import Encoding, pkcs7
    cert, key = _cert_y_clave()
    cms = (pkcs7.PKCS7SignatureBuilder().set_data(b'datos').add_signer(cert, key, hashes.SHA256())
           .sign(Encoding.DER, [pkcs7.PKCS7Options.DetachedSignature]))
    hueco = (cms.hex() + '0' * 2000).encode()
    hueco_br = b'0000000000 0000000000 0000000000 0000000000'
    cab = b'\n1000 0 obj\n<< /Type /Sig /Filter /Adobe.PPKLite /ByteRange [' + hueco_br + b'] /Contents <'
    cola = b'> >>\nendobj\n%%EOF\n'
    len1 = len(pre) + len(cab) - 1          # hasta el '<' (excluido)
    off2 = len(pre) + len(cab) + len(hueco) + 1   # tras el '>'
    total = len(pre) + len(cab) + len(hueco) + len(cola)
    br = b'%010d %010d %010d %010d' % (0, len1, off2, total - off2)
    assert len(br) == len(hueco_br)
    out = pre + cab.replace(hueco_br, br) + hueco + cola
    assert len(out) == total
    return out


@pytest.fixture
def entorno(session, tenant_soltec, company_internal, user_admin, monkeypatch, tmp_path):
    tenant_soltec.modulos_activos = {**(tenant_soltec.modulos_activos or {}), 'firma_contratos': True}
    session.commit()
    _sp(session, tenant_soltec)
    trab = User(
        email='nuevo@gmail.com', password_hash=generate_password_hash('trab123'), role='operario',
        name='Luis', lastname='Pérez Gil', dni='12345678Z', telefono='600 111 222',
        company_id=company_internal.id, active=True, email_verified=True, hiring_state='fase2',
    )
    session.add(trab)
    session.commit()
    # SMS: se captura el texto, no se envía nada.
    enviados = []
    from app.services import sms_service

    def _enviar(tel, mensaje, cfg=None):
        enviados.append((sms_service.normalizar_telefono(tel), mensaje))
        return sms_service.SmsEnviado(id='sms-1', simulado=False, destino=sms_service.normalizar_telefono(tel))
    monkeypatch.setattr(sms_service, 'enviar', _enviar)
    # Ficheros fuera del código (montado de solo lectura en los tests).
    monkeypatch.setattr('app.services.firma_contrato_service._directorio', lambda: str(tmp_path))
    monkeypatch.setattr('app.services.documentacion_service._directorio', lambda: str(tmp_path))
    return {'trab': trab, 'admin': user_admin, 'sms': enviados, 'tenant': tenant_soltec}


def _dar_permiso_firma(session, tenant):
    _sp(session, tenant)
    fila = RolePermission.query.filter_by(role='admin', module='firma_contratos').first()
    if fila is None:
        fila = RolePermission(role='admin', module='firma_contratos')
        session.add(fila)
    fila.can_read = fila.can_write = fila.can_execute = True
    session.commit()
    from flask import g
    g.pop('_role_perm_cache', None)  # en los tests el contexto (y g) se comparte entre peticiones


def _subir(tc, uid, avisar=False):
    data = {'contrato': (io.BytesIO(_pdf()), 'Contrato Luis.pdf')}
    if avisar:
        data['avisar_sms'] = 'on'
    return tc.post(f'/firma/gestion/{uid}/subir', data=data, content_type='multipart/form-data')


def _cf(session, tenant, uid):
    _sp(session, tenant)
    session.expire_all()
    return ContratoFirma.query.filter_by(user_id=uid).order_by(ContratoFirma.id.desc()).first()


def _codigo(enviados):
    return re.search(r'(\d{6})', enviados[-1][1]).group(1)


def _firma_trabajador(tc, cf_id, enviados):
    r = tc.post(f'/firma/contrato/{cf_id}/codigo', json={})
    assert r.get_json()['ok'], r.get_json()
    r = tc.post(f'/firma/contrato/{cf_id}/firmar',
                json={'codigo': _codigo(enviados), 'firma': _firma_png(), 'acepta': True})
    assert r.get_json()['ok'], r.get_json()


# ---------------------------------------------------------------------- tests

def test_flujo_completo_con_firma_a_mano(tenant_client, session, entorno):
    t, trab = entorno['tenant'], entorno['trab']
    _login(tenant_client, 'admin@test.com', 'admin123')
    html = tenant_client.get(f'/admin/contratacion/{trab.id}').get_data(as_text=True)
    assert 'Subir para firmar' in html
    r = _subir(tenant_client, trab.id, avisar=True)
    assert r.status_code == 302
    cf = _cf(session, t, trab.id)
    assert cf.estado == 'pendiente_trabajador' and len(cf.original_sha256) == 64
    assert entorno['sms'][-1][0] == '34600111222' and f'/firma/contrato/{cf.id}' in entorno['sms'][-1][1]

    # Trabajador: ve el aviso en su portal y firma.
    _login(tenant_client, 'nuevo@gmail.com', 'trab123')
    html = tenant_client.get('/fichaje/contratacion').get_data(as_text=True)
    assert 'Tienes tu contrato para firmar' in html
    r = tenant_client.get(f'/firma/contrato/{cf.id}')
    assert r.status_code == 200 and 'Enviarme el código' in r.get_data(as_text=True)
    assert tenant_client.get(f'/firma/contrato/{cf.id}/original.pdf').data[:4] == b'%PDF'
    _firma_trabajador(tenant_client, cf.id, entorno['sms'])
    cf = _cf(session, t, trab.id)
    assert cf.estado == 'pendiente_empresa' and cf.trab_dni == '12345678Z' and cf.otp_hash is None
    assert cf.trab_ip

    # Admin sin el permiso de firma: no puede.
    _login(tenant_client, 'admin@test.com', 'admin123')
    assert tenant_client.post(f'/firma/empresa/{cf.id}/garabato', json={'firma': _firma_png()}).status_code in (302, 403)
    assert _cf(session, t, trab.id).estado == 'pendiente_empresa'
    _dar_permiso_firma(session, t)
    assert tenant_client.get('/firma/empresa').status_code == 200
    r = tenant_client.post(f'/firma/empresa/{cf.id}/garabato', json={'firma': _firma_png()})
    assert r.get_json()['ok'], r.get_json()

    cf = _cf(session, t, trab.id)
    assert cf.estado == 'firmado' and cf.emp_metodo == 'garabato'
    from pypdf import PdfReader
    final = tenant_client.get(f'/firma/contrato/{cf.id}/firmado.pdf').data
    reader = PdfReader(io.BytesIO(final))
    assert len(reader.pages) == 3  # 2 del contrato + página de firmas
    assert 'Página de firmas' in reader.pages[-1].extract_text()
    # Ribete lateral en TODAS las páginas, también la de firmas.
    for i, pagina in enumerate(reader.pages, start=1):
        texto = pagina.extract_text()
        assert f'Página {i} de 3' in texto, texto[-400:]
        assert f'Ref. contrato {cf.id}' in texto and cf.original_sha256[:24] in texto
        assert '12345678Z' in texto and 'código SMS' in texto and 'firma manuscrita' in texto
    aporte = DocumentoAporte.query.get(cf.aporte_id)
    tipo = DocumentoTipo.query.filter_by(codigo='contrato_firmado_interno').one()
    assert aporte.tipo_id == tipo.id and aporte.estado == 'validado' and aporte.vigente
    assert tipo.activo


def test_codigo_incorrecto_caducado_y_limites(tenant_client, session, entorno):
    t, trab = entorno['tenant'], entorno['trab']
    _login(tenant_client, 'admin@test.com', 'admin123')
    _subir(tenant_client, trab.id)
    cf = _cf(session, t, trab.id)
    _login(tenant_client, 'nuevo@gmail.com', 'trab123')
    url = f'/firma/contrato/{cf.id}'
    # Sin código pedido
    r = tenant_client.post(url + '/firmar', json={'codigo': '123456', 'firma': _firma_png(), 'acepta': True})
    assert 'Pide primero' in r.get_json()['error']
    assert tenant_client.post(url + '/codigo', json={}).get_json()['ok']
    # Reenvío demasiado pronto
    assert 'Espera' in tenant_client.post(url + '/codigo', json={}).get_json()['error']
    bueno = _codigo(entorno['sms'])
    malo = '000000' if bueno != '000000' else '111111'
    # Firma vacía y sin aceptar
    assert 'vacía' in tenant_client.post(url + '/firmar', json={'codigo': bueno, 'firma': _png_vacio(), 'acepta': True}).get_json()['error']
    assert 'leído' in tenant_client.post(url + '/firmar', json={'codigo': bueno, 'firma': _firma_png(), 'acepta': False}).get_json()['error']
    for i in range(4):
        r = tenant_client.post(url + '/firmar', json={'codigo': malo, 'firma': _firma_png(), 'acepta': True})
        assert 'incorrecto' in r.get_json()['error']
    r = tenant_client.post(url + '/firmar', json={'codigo': malo, 'firma': _firma_png(), 'acepta': True})
    assert 'agotado' in r.get_json()['error']
    # Ni el bueno vale ya
    r = tenant_client.post(url + '/firmar', json={'codigo': bueno, 'firma': _firma_png(), 'acepta': True})
    assert not r.get_json()['ok']
    assert _cf(session, t, trab.id).estado == 'pendiente_trabajador'
    # Caducado
    cf = _cf(session, t, trab.id)
    cf.otp_enviado_at = None
    session.commit()
    assert tenant_client.post(url + '/codigo', json={}).get_json()['ok']
    cf = _cf(session, t, trab.id)
    cf.otp_expira = cf.otp_expira - dt.timedelta(minutes=11)
    session.commit()
    r = tenant_client.post(url + '/firmar', json={'codigo': _codigo(entorno['sms']), 'firma': _firma_png(), 'acepta': True})
    assert 'caducado' in r.get_json()['error']


def test_otro_usuario_no_puede_firmar_ni_ver(tenant_client, session, entorno, user_jefe):
    t, trab = entorno['tenant'], entorno['trab']
    _login(tenant_client, 'admin@test.com', 'admin123')
    _subir(tenant_client, trab.id)
    cf = _cf(session, t, trab.id)
    _login(tenant_client, 'jefe@test.com', 'jefe123')
    assert tenant_client.get(f'/firma/contrato/{cf.id}/original.pdf').status_code == 404
    r = tenant_client.post(f'/firma/contrato/{cf.id}/codigo', json={})
    assert not r.get_json()['ok']
    assert entorno['sms'] == []


def test_firma_con_certificado(tenant_client, session, entorno):
    t, trab = entorno['tenant'], entorno['trab']
    _dar_permiso_firma(session, t)
    _login(tenant_client, 'admin@test.com', 'admin123')
    _subir(tenant_client, trab.id)
    cf = _cf(session, t, trab.id)
    _login(tenant_client, 'nuevo@gmail.com', 'trab123')
    _firma_trabajador(tenant_client, cf.id, entorno['sms'])

    _login(tenant_client, 'admin@test.com', 'admin123')
    html = tenant_client.get(f'/firma/empresa/{cf.id}').get_data(as_text=True)
    assert 'Firmar con certificado' in html and 'vendor/autofirma/autoscript.js' in html
    d = tenant_client.post(f'/firma/empresa/{cf.id}/preparar', json={}).get_json()
    assert d['ok'] and d['formato'] == 'PAdES' and 'signaturePage=3' in d['params']
    pre = base64.b64decode(d['pdf_b64'])
    from pypdf import PdfReader
    for i, pagina in enumerate(PdfReader(io.BytesIO(pre)).pages, start=1):
        texto = pagina.extract_text()
        assert f'Página {i} de 3' in texto and 'certificado digital' in texto

    # Un PDF que no es este contrato: se rechaza.
    otro = _firmar_como_autofirma(_pdf(1))
    r = tenant_client.post(f'/firma/empresa/{cf.id}/certificado', json={'firmado': base64.b64encode(otro).decode()})
    assert 'no corresponde' in r.get_json()['error']
    # Sin firma: se rechaza.
    r = tenant_client.post(f'/firma/empresa/{cf.id}/certificado', json={'firmado': base64.b64encode(pre).decode()})
    assert 'firma electrónica' in r.get_json()['error']

    firmado = _firmar_como_autofirma(pre)
    r = tenant_client.post(f'/firma/empresa/{cf.id}/certificado', json={'firmado': base64.b64encode(firmado).decode()})
    assert r.get_json()['ok'], r.get_json()
    cf = _cf(session, t, trab.id)
    assert cf.estado == 'firmado' and cf.emp_metodo == 'certificado'
    assert 'EMPRESA PRUEBA' in cf.emp_cert_subject and cf.emp_cert_serial == 'ABC123'
    # El PDF guardado es exactamente el que devolvió AutoFirma (no se toca tras firmar).
    assert tenant_client.get(f'/firma/contrato/{cf.id}/firmado.pdf').data == firmado


def test_nadie_firma_como_empresa_su_propio_contrato(session, entorno, monkeypatch):
    from app.services import firma_contrato_service as svc
    t, trab = entorno['tenant'], entorno['trab']
    _sp(session, t)
    cf = ContratoFirma(user_id=trab.id, estado='pendiente_empresa', original_path='x.pdf', original_sha256='0' * 64)
    session.add(cf)
    session.commit()
    monkeypatch.setattr(svc, 'puede_firmar_empresa', lambda u: True)
    with pytest.raises(svc.FirmaError, match='propio'):
        svc._exigir_empresa(cf, trab)


def test_anular_y_resubir(tenant_client, session, entorno):
    t, trab = entorno['tenant'], entorno['trab']
    _login(tenant_client, 'admin@test.com', 'admin123')
    _subir(tenant_client, trab.id)
    primero = _cf(session, t, trab.id)
    _subir(tenant_client, trab.id)
    segundo = _cf(session, t, trab.id)
    assert segundo.id != primero.id
    session.expire_all()
    assert ContratoFirma.query.get(primero.id).estado == 'anulado'
    tenant_client.post(f'/firma/gestion/contrato/{segundo.id}/anular', data={'motivo': ''})
    assert _cf(session, t, trab.id).estado == 'pendiente_trabajador'  # sin motivo no anula
    tenant_client.post(f'/firma/gestion/contrato/{segundo.id}/anular', data={'motivo': 'Error en el salario'})
    assert _cf(session, t, trab.id).estado == 'anulado'


def test_subida_rechaza_lo_que_no_es_pdf(tenant_client, session, entorno):
    t, trab = entorno['tenant'], entorno['trab']
    _login(tenant_client, 'admin@test.com', 'admin123')
    tenant_client.post(f'/firma/gestion/{trab.id}/subir',
                       data={'contrato': (io.BytesIO(b'hola'), 'c.pdf')}, content_type='multipart/form-data')
    assert _cf(session, t, trab.id) is None


def test_trabajador_no_puede_subir_el_contrato_a_mano(tenant_client, session, entorno):
    t, trab = entorno['tenant'], entorno['trab']
    _login(tenant_client, 'nuevo@gmail.com', 'trab123')
    tenant_client.get('/fichaje/contratacion')
    _sp(session, t)
    tipo = DocumentoTipo.query.filter_by(codigo='contrato_firmado_interno').one()
    r = tenant_client.post('/fichaje/contratacion', data={
        'accion': 'subir', 'tipo_id': str(tipo.id), 'archivo': (io.BytesIO(_pdf()), 'c.pdf'),
    }, content_type='multipart/form-data', headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r.status_code == 400
    _sp(session, t)
    assert DocumentoAporte.query.filter_by(user_id=trab.id, tipo_id=tipo.id).count() == 0


def test_servidor_intermedio_autofirma(tenant_client, entorno, tmp_path, monkeypatch):
    import app.firma.routes as fr
    monkeypatch.setattr(fr, '_afirma_dir', lambda: str(tmp_path))
    assert tenant_client.get('/firma/afirma/storage?op=check').get_data(as_text=True) == 'OK'
    assert tenant_client.get('/firma/afirma/retrieve?op=check').get_data(as_text=True) == 'OK'
    r = tenant_client.post('/firma/afirma/storage', data={'op': 'put', 'v': '1_0', 'id': 'abcDEF123456', 'dat': 'cifrado=='})
    assert r.get_data(as_text=True) == 'OK' and r.headers['Access-Control-Allow-Origin'] == '*'
    r = tenant_client.post('/firma/afirma/retrieve', data={'op': 'get', 'v': '1_0', 'id': 'abcDEF123456', 'it': '0'})
    assert r.get_data(as_text=True) == 'cifrado=='
    # Se borra al leer: la siguiente consulta dice «aún no hay» (ERR-06 → el JS sigue esperando)
    r = tenant_client.post('/firma/afirma/retrieve', data={'op': 'get', 'v': '1_0', 'id': 'abcDEF123456'})
    assert r.get_data(as_text=True).startswith('ERR-06')
    r = tenant_client.post('/firma/afirma/storage', data={'op': 'put', 'v': '1_0', 'id': '../../etc', 'dat': 'x'})
    assert r.get_data(as_text=True).startswith('ERR-05')


def test_modulo_apagado(tenant_client, session, tenant_soltec, user_admin):
    _login(tenant_client, 'admin@test.com', 'admin123')
    assert tenant_client.get('/firma/empresa').status_code == 404
    assert tenant_client.get('/firma/afirma/storage?op=check').status_code == 404


def test_ajustes_y_exigir(tenant_client, session, entorno):
    t = entorno['tenant']
    _login(tenant_client, 'admin@test.com', 'admin123')
    assert tenant_client.get('/firma/ajustes').status_code == 200
    r = tenant_client.post('/firma/ajustes', data={'modo': 'labsmobile', 'usuario': 'soltec', 'token': 'Tk-9f8e7d6c',
                                                    'url': '', 'remitente': 'Soltec Grupo!', 'exigir': 'on'})
    assert r.status_code == 302
    _sp(session, t)
    session.expire_all()
    assert DocumentoTipo.query.filter_by(codigo='contrato_firmado_interno').one().obligatorio is True
    r = tenant_client.get('/firma/ajustes')
    assert 'SoltecGrupo' in r.get_data(as_text=True)
    assert 'Tk-9f8e7d6c' not in r.get_data(as_text=True)


# -------------------------------------------------------------- SMS (unidad)

def test_sms_telefonos_y_respuestas(app):
    from app.services import sms_service as s
    assert s.normalizar_telefono('600 111 222') == '34600111222'
    assert s.normalizar_telefono('+34 711-111-222') == '34711111222'
    assert s.normalizar_telefono('0034600111222') == '34600111222'
    assert s.normalizar_telefono('+351912345678') == '351912345678'
    for malo in ('96 123 45 67', '123', ''):
        with pytest.raises(s.SmsError):
            s.normalizar_telefono(malo)
    assert s.enmascarar('34600111222') == '+34 *** *** 222'
    assert s.remitente_valido('Soltec Grupo 360!') == 'SoltecGrupo'
    ok = s._interpretar(202, '{"result":[{"accepted":true,"to":"34600111222","id":"X1"}]}', '34600111222')
    assert ok.id == 'X1'
    assert s._interpretar(200, '{"code":"0","subid":"S9"}', '34600111222').id == 'S9'
    with pytest.raises(s.SmsError, match='credenciales'):
        s._interpretar(401, '{}', '34600111222')
    with pytest.raises(s.SmsError, match='No valid'):
        s._interpretar(400, '{"error":{"code":102,"description":"No valid recipients"}}', '34600111222')


def test_sms_peticion_labsmobile(app, monkeypatch):
    from app.services import sms_service as s
    vistos = {}

    class Resp:
        status = 202
        def read(self):
            return b'{"result":[{"accepted":true,"id":"Z"}]}'
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout):
        vistos['url'] = req.full_url
        vistos['headers'] = dict(req.header_items())
        vistos['body'] = req.data
        return Resp()
    monkeypatch.setattr(s.request, 'urlopen', fake_urlopen)
    cfg = s.SmsConfig(modo='labsmobile', url='https://api.example/api/rest/sms', usuario='u', token='t', remitente='SOLTEC')
    env = s.enviar('600111222', 'Tu código es 123456. Caduca pronto', cfg=cfg)
    assert env.id == 'Z' and not env.simulado
    import json
    body = json.loads(vistos['body'])
    assert body == {'to': ['34600111222'], 'message': 'Tu codigo es 123456. Caduca pronto', 'from': 'SOLTEC'}
    assert vistos['headers']['Authorization'] == 'Basic ' + base64.b64encode(b'u:t').decode()
    sin_conf = s.SmsConfig(modo='', url='x', usuario='', token='', remitente='')
    with pytest.raises(s.SmsError, match='no está configurado'):
        s.enviar('600111222', 'x', cfg=sin_conf)


def test_sms_peticion_labsmobile_json_clasica(app, monkeypatch):
    """La que funciona con la cuenta de Soltec: api.labsmobile.com/json/send."""
    from app.services import sms_service as s
    vistos = {}

    class Resp:
        status = 200
        def read(self):
            return b'{"subid":"65f33a88ceb3d","code":"0","message":"Message has been successfully sent."}'
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout):
        vistos['url'] = req.full_url
        vistos['body'] = req.data
        vistos['headers'] = dict(req.header_items())
        return Resp()
    monkeypatch.setattr(s.request, 'urlopen', fake_urlopen)
    cfg = s.SmsConfig(modo='labsmobile', url=s.URL_POR_DEFECTO, usuario='u@x.es', token='t', remitente='SOLTEC')
    env = s.enviar('600111222', 'Código 123456', cfg=cfg)
    import json
    assert vistos['url'] == 'https://api.labsmobile.com/json/send'
    assert json.loads(vistos['body']) == {'message': 'Codigo 123456', 'recipient': [{'msisdn': '34600111222'}], 'tpoa': 'SOLTEC'}
    assert env.id == '65f33a88ceb3d'
    with pytest.raises(s.SmsError):
        s._interpretar(200, '{"code":"35","message":"The account has no enough credit"}', '34600111222')


def test_reenvio_solo_vale_el_ultimo_y_van_numerados(tenant_client, session, entorno):
    """Caso real: los SMS llegaron desordenados. Solo vale el último y se numeran."""
    t, trab = entorno['tenant'], entorno['trab']
    _login(tenant_client, 'admin@test.com', 'admin123')
    _subir(tenant_client, trab.id)
    cf = _cf(session, t, trab.id)
    _login(tenant_client, 'nuevo@gmail.com', 'trab123')
    url = f'/firma/contrato/{cf.id}'
    r1 = tenant_client.post(url + '/codigo', json={}).get_json()
    assert r1['numero'] == 1 and '#1' in r1['message']
    assert entorno['sms'][-1][1].startswith('Codigo #1 ')
    primero = _codigo(entorno['sms'])
    cf = _cf(session, t, trab.id)
    cf.otp_enviado_at = cf.otp_enviado_at - dt.timedelta(seconds=61)
    session.commit()
    r2 = tenant_client.post(url + '/codigo', json={}).get_json()
    assert r2['numero'] == 2 and 'desordenados' in r2['message']
    assert entorno['sms'][-1][1].startswith('Codigo #2 ')
    segundo = _codigo(entorno['sms'])
    if primero != segundo:
        r = tenant_client.post(url + '/firmar', json={'codigo': primero, 'firma': _firma_png(), 'acepta': True}).get_json()
        assert not r['ok'] and '«#2»' in r['error']
    r = tenant_client.post(url + '/firmar', json={'codigo': segundo, 'firma': _firma_png(), 'acepta': True}).get_json()
    assert r['ok'], r
