"""Firma de contratos dentro del Planner.

Flujo:
1. La oficina sube el PDF del contrato (pendiente_trabajador).
2. El trabajador lo lee en el móvil, dibuja su firma y confirma con un código
   que le llega por SMS (pendiente_empresa).
3. Firma la empresa, alguien con el permiso «firma_contratos»:
   - garabato: se estampa en la página de firmas;
   - certificado: AutoFirma firma (PAdES) el PDF ya montado con la página de
     firmas. Es lo último que se hace al fichero: cualquier cambio posterior
     invalidaría la firma.
4. El PDF final queda como documento «Contrato de trabajo firmado» validado.

El PDF final = contrato original sin tocar + una página de firmas con las dos
firmas y las evidencias (fecha y hora, IP, navegador, teléfono enmascarado,
huella SHA-256 del contrato original).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import logging
import os
import re
import secrets
import uuid
from datetime import timedelta

from flask import current_app, render_template, url_for
from sqlalchemy import text

from app import db
from app.models import ContratoFirma, DocumentoAporte, DocumentoTipo, User
from app.services import sms_service
from app.utils import register_log
from app.utils.timezone_utils import format_datetime, utc_now

logger = logging.getLogger(__name__)

CODIGO_TIPO = 'contrato_firmado_interno'
MAX_PDF = 20 * 1024 * 1024
MAX_FIRMA_PNG = 1024 * 1024
OTP_VALIDEZ = timedelta(minutes=10)
OTP_MAX_INTENTOS = 5
OTP_MAX_ENVIOS = 5
OTP_ESPERA_REENVIO = timedelta(seconds=60)

ESTADOS_ACTIVOS = ('pendiente_trabajador', 'pendiente_empresa', 'firmado')

# Recuadro reservado para el sello visible del certificado en la página de firmas
# (A4, en puntos PDF; origen abajo a la izquierda). Coincide con
# .firma-cert-hueco en templates/firma/pagina_firmas.html.
MM = 72 / 25.4
SELLO_CERT = {
    'llx': round(110 * MM), 'lly': round(22 * MM),
    'urx': round(195 * MM), 'ury': round(52 * MM),
}


class FirmaError(ValueError):
    pass


# ----------------------------------------------------------------- ficheros

def _directorio() -> str:
    schema = db.session.execute(text('SELECT current_schema()')).scalar() or 'tenant'
    safe = ''.join(ch for ch in str(schema) if ch.isalnum() or ch == '_')
    base = os.path.abspath(os.path.join(current_app.root_path, '..', 'uploads', 'firmas', safe))
    os.makedirs(base, exist_ok=True)
    return base


def _guardar(data: bytes, ext: str) -> str:
    nombre = f'{uuid.uuid4().hex}{ext}'
    with open(os.path.join(_directorio(), nombre), 'wb') as fh:
        fh.write(data)
    return nombre


def ruta(nombre: str | None) -> str | None:
    if not nombre or '/' in nombre or '\\' in nombre or nombre.startswith('.'):
        return None
    path = os.path.join(_directorio(), nombre)
    return path if os.path.isfile(path) else None


def leer(nombre: str | None) -> bytes:
    path = ruta(nombre)
    if not path:
        raise FirmaError('No se encuentra el fichero del contrato.')
    with open(path, 'rb') as fh:
        return fh.read()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------- consultas

def activo(user_id: int) -> ContratoFirma | None:
    return (
        ContratoFirma.query
        .filter(ContratoFirma.user_id == user_id, ContratoFirma.estado.in_(ESTADOS_ACTIVOS))
        .order_by(ContratoFirma.id.desc())
        .first()
    )


def pendientes_empresa() -> list[ContratoFirma]:
    return (
        ContratoFirma.query
        .filter(ContratoFirma.estado == 'pendiente_empresa')
        .order_by(ContratoFirma.trab_firmado_at.asc())
        .all()
    )


def puede_firmar_empresa(user) -> bool:
    from app.services.permission_service import user_can
    return bool(user and user_can(user, 'firma_contratos', 'w'))


def tipo_contrato() -> DocumentoTipo | None:
    """Tipo «Contrato de trabajo firmado»; se activa si el módulo está encendido."""
    from app.services.documentacion_service import asegurar_catalogo
    from app.services.tenant_modules import has_firma_contratos
    asegurar_catalogo()
    tipo = DocumentoTipo.query.filter_by(codigo=CODIGO_TIPO).first()
    if tipo is not None and not tipo.activo and has_firma_contratos():
        tipo.activo = True
        db.session.add(tipo)
    return tipo


def exigir_para_finalizar(valor: bool | None = None) -> bool:
    """Lee o cambia si el contrato firmado es obligatorio en la fase 2."""
    tipo = tipo_contrato()
    if tipo is None:
        return False
    if valor is not None and bool(tipo.obligatorio) != bool(valor):
        tipo.obligatorio = bool(valor)
        db.session.add(tipo)
    return bool(tipo.obligatorio)


# -------------------------------------------------------------- 1. subida

def _validar_pdf(data: bytes) -> int:
    from pypdf import PdfReader
    if not data or len(data) > MAX_PDF:
        raise FirmaError('El contrato debe ser un PDF de menos de 20 MB.')
    if not data.lstrip()[:5].startswith(b'%PDF'):
        raise FirmaError('El fichero no es un PDF.')
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise FirmaError('El PDF está protegido con contraseña. Descárgalo sin protección.')
        paginas = len(reader.pages)
    except FirmaError:
        raise
    except Exception as exc:
        raise FirmaError('No se puede leer el PDF. ¿Está dañado?') from exc
    if paginas < 1:
        raise FirmaError('El PDF no tiene páginas.')
    return paginas


def subir_contrato(user: User, storage, *, actor: User, avisar_sms: bool = False) -> ContratoFirma:
    if not user or user.is_deleted:
        raise FirmaError('Ficha no encontrada.')
    if not storage or not storage.filename:
        raise FirmaError('Elige el PDF del contrato.')
    data = storage.read(MAX_PDF + 1)
    _validar_pdf(data)
    previo = activo(user.id)
    if previo is not None:
        if previo.estado == 'firmado':
            raise FirmaError('Ya hay un contrato firmado. Anúlalo antes de subir otro.')
        _anular(previo, actor=actor, motivo='Sustituido por un contrato nuevo')
    cf = ContratoFirma(
        user_id=user.id,
        estado='pendiente_trabajador',
        original_path=_guardar(data, '.pdf'),
        original_nombre=(storage.filename or 'contrato.pdf')[:255],
        original_sha256=sha256(data),
        subido_por_id=actor.id,
    )
    db.session.add(cf)
    db.session.flush()
    register_log(actor.id, 'contratacion', 'Contrato para firmar',
                 f'Subido el contrato para firmar de {user.name} {user.lastname or ""}.',
                 target_user_id=user.id)
    if avisar_sms:
        avisar_trabajador(cf)
    return cf


def avisar_trabajador(cf: ContratoFirma) -> None:
    """SMS opcional con el enlace para firmar."""
    user = cf.user
    if not (user.telefono or '').strip():
        raise FirmaError('La ficha no tiene teléfono para avisarle por SMS.')
    enlace = url_for('firma.trabajador', contrato_id=cf.id, _external=True)
    from flask import g
    empresa = (sms_service.get_config().remitente
               or getattr(getattr(g, 'current_tenant', None), 'nombre', '') or 'Tu empresa')
    sms_service.enviar(user.telefono, f'{empresa}: tu contrato esta listo para firmar. Entra aqui: {enlace}')


def anular(cf: ContratoFirma, *, actor: User, motivo: str) -> None:
    if cf.estado == 'anulado':
        return
    motivo = (motivo or '').strip()
    if not motivo:
        raise FirmaError('Indica por qué se anula.')
    _anular(cf, actor=actor, motivo=motivo)
    if cf.aporte_id:
        aporte = DocumentoAporte.query.get(cf.aporte_id)
        if aporte is not None and aporte.vigente:
            aporte.vigente = False
            db.session.add(aporte)
    register_log(actor.id, 'contratacion', 'Contrato anulado', motivo, target_user_id=cf.user_id)


def _anular(cf: ContratoFirma, *, actor: User, motivo: str) -> None:
    cf.estado = 'anulado'
    cf.anulado_por_id = actor.id
    cf.anulado_at = utc_now()
    cf.anulado_motivo = motivo[:2000]
    cf.otp_hash = None
    db.session.add(cf)


# ------------------------------------------------------- 2. trabajador (SMS)

def _otp_hash(cf: ContratoFirma, codigo: str) -> str:
    clave = (current_app.config.get('SECRET_KEY') or '').encode()
    return hmac.new(clave, f'{cf.id}:{codigo}'.encode(), hashlib.sha256).hexdigest()


def _exigir_trabajador(cf: ContratoFirma, user: User) -> None:
    if cf is None or cf.user_id != user.id:
        raise FirmaError('Este contrato no es tuyo.')
    if cf.estado != 'pendiente_trabajador':
        raise FirmaError('Este contrato ya no está pendiente de tu firma.')


def enviar_codigo(cf: ContratoFirma, user: User) -> tuple[str, int]:
    """Manda el código por SMS. Devuelve (teléfono enmascarado, nº de código).

    Solo vale el último código enviado.
    """
    _exigir_trabajador(cf, user)
    ahora = utc_now()
    if cf.otp_enviado_at and ahora - cf.otp_enviado_at < OTP_ESPERA_REENVIO:
        faltan = int((OTP_ESPERA_REENVIO - (ahora - cf.otp_enviado_at)).total_seconds()) + 1
        raise FirmaError(f'Espera {faltan} segundos para pedir otro código.')
    if (cf.otp_envios or 0) >= OTP_MAX_ENVIOS:
        raise FirmaError('Has pedido demasiados códigos. Avisa a la oficina para que te vuelva a enviar el contrato.')
    if not (user.telefono or '').strip():
        raise FirmaError('No tenemos tu móvil. Escríbelo en «Tus datos» y guarda.')
    try:
        destino = sms_service.normalizar_telefono(user.telefono)
    except sms_service.SmsError as exc:
        raise FirmaError(str(exc)) from exc
    codigo = f'{secrets.randbelow(10 ** 6):06d}'
    numero = (cf.otp_envios or 0) + 1
    # Los SMS pueden llegar desordenados: se numeran para que se sepa cuál es el último.
    try:
        enviado = sms_service.enviar(
            destino, f'Codigo #{numero} para firmar tu contrato: {codigo}. Caduca en 10 min. No lo compartas.',
        )
    except sms_service.SmsError as exc:
        raise FirmaError(str(exc)) from exc
    cf.otp_hash = _otp_hash(cf, codigo)
    cf.otp_expira = ahora + OTP_VALIDEZ
    cf.otp_intentos = 0
    cf.otp_envios = (cf.otp_envios or 0) + 1
    cf.otp_enviado_at = ahora
    cf.otp_telefono = destino
    cf.otp_sms_id = enviado.id
    db.session.add(cf)
    return sms_service.enmascarar(destino), numero


def _decodificar_png(data_url: str) -> bytes:
    from PIL import Image
    m = re.match(r'^data:image/png;base64,([A-Za-z0-9+/=\s]+)$', (data_url or '').strip())
    if not m:
        raise FirmaError('Falta la firma. Firma con el dedo en el recuadro.')
    try:
        raw = base64.b64decode(m.group(1), validate=False)
    except Exception as exc:
        raise FirmaError('La firma no se ha podido leer. Vuelve a firmar.') from exc
    if len(raw) > MAX_FIRMA_PNG:
        raise FirmaError('La firma es demasiado grande.')
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
        if img.format != 'PNG' or img.width > 3000 or img.height > 3000:
            raise FirmaError('La firma no es válida.')
        rgba = img.convert('RGBA')
        # Píxeles con tinta: no transparentes y oscuros.
        tinta = sum(1 for r, g, b, a in rgba.getdata() if a > 40 and (r + g + b) < 600)
    except FirmaError:
        raise
    except Exception as exc:
        raise FirmaError('La firma no es válida.') from exc
    if tinta < 150:
        raise FirmaError('La firma está casi vacía. Firma con el dedo en el recuadro.')
    out = io.BytesIO()
    rgba.save(out, format='PNG')
    return out.getvalue()


def firmar_trabajador(cf: ContratoFirma, user: User, *, codigo: str, firma_png: str,
                      acepta: bool, ip: str | None, user_agent: str | None) -> None:
    _exigir_trabajador(cf, user)
    if not acepta:
        raise FirmaError('Marca que has leído el contrato y estás de acuerdo.')
    png = _decodificar_png(firma_png)
    codigo = re.sub(r'\D', '', codigo or '')
    if not cf.otp_hash or not cf.otp_expira:
        raise FirmaError('Pide primero el código por SMS.')
    if utc_now() > cf.otp_expira:
        cf.otp_hash = None
        db.session.add(cf)
        raise FirmaError('El código ha caducado. Pide otro.')
    if (cf.otp_intentos or 0) >= OTP_MAX_INTENTOS:
        cf.otp_hash = None
        db.session.add(cf)
        raise FirmaError('Demasiados intentos. Pide un código nuevo.')
    if len(codigo) != 6 or not hmac.compare_digest(cf.otp_hash, _otp_hash(cf, codigo)):
        cf.otp_intentos = (cf.otp_intentos or 0) + 1
        db.session.add(cf)
        quedan = OTP_MAX_INTENTOS - cf.otp_intentos
        if quedan <= 0:
            cf.otp_hash = None
            raise FirmaError('Código incorrecto. Has agotado los intentos: pide un código nuevo.')
        raise FirmaError(
            f'Código incorrecto. Usa el del SMS «#{cf.otp_envios}», que es el último. Te quedan {quedan} intentos.'
        )
    # Comprobación de que el original sigue siendo el que se subió.
    if sha256(leer(cf.original_path)) != cf.original_sha256:
        raise FirmaError('El contrato ha cambiado desde que se subió. Avisa a la oficina.')
    cf.otp_hash = None
    cf.trab_firma_path = _guardar(png, '.png')
    cf.trab_firmado_at = utc_now()
    cf.trab_ip = (ip or '')[:64]
    cf.trab_user_agent = (user_agent or '')[:400]
    cf.trab_nombre = f'{user.name or ""} {user.lastname or ""}'.strip()[:200]
    dni = (user.dni or '').strip()
    cf.trab_dni = None if dni.startswith('PEND-') else dni[:40]
    cf.estado = 'pendiente_empresa'
    db.session.add(cf)
    register_log(user.id, 'contratacion', 'Contrato firmado por el trabajador',
                 f'Firma con código SMS a {sms_service.enmascarar(cf.otp_telefono or "")}.',
                 target_user_id=user.id)


# ------------------------------------------------------- 3. empresa

def _exigir_empresa(cf: ContratoFirma, actor: User) -> None:
    if not puede_firmar_empresa(actor):
        raise FirmaError('No tienes permiso para firmar contratos en nombre de la empresa.')
    if cf is None or cf.estado != 'pendiente_empresa':
        raise FirmaError('Este contrato no está pendiente de la firma de la empresa.')
    if cf.user_id == actor.id:
        raise FirmaError('No puedes firmar como empresa tu propio contrato.')


def _datos_pagina(cf: ContratoFirma, *, metodo: str, firmante: User, emp_png: bytes | None) -> dict:
    def uri(png):
        return 'data:image/png;base64,' + base64.b64encode(png).decode() if png else None
    from flask import g
    from pypdf import PdfReader
    tenant = getattr(g, 'current_tenant', None)
    return {
        'cf': cf,
        'paginas_original': len(PdfReader(io.BytesIO(leer(cf.original_path))).pages),
        'empresa_nombre': getattr(tenant, 'nombre', '') or '',
        'trab_firma': uri(leer(cf.trab_firma_path)),
        'trab_fecha': format_datetime(cf.trab_firmado_at, '%d/%m/%Y %H:%M:%S') if cf.trab_firmado_at else '',
        'trab_telefono': sms_service.enmascarar(cf.otp_telefono or ''),
        'emp_metodo': metodo,
        'emp_firmante': f'{firmante.name or ""} {firmante.lastname or ""}'.strip(),
        'emp_firma': uri(emp_png),
        'emp_fecha': format_datetime(utc_now(), '%d/%m/%Y %H:%M:%S'),
        'sello': SELLO_CERT,
    }


def _pagina_firmas(datos: dict) -> bytes:
    import pdfkit
    html = render_template('firma/pagina_firmas.html', **datos)
    opciones = {
        'page-size': 'A4', 'encoding': 'UTF-8', 'quiet': '',
        'margin-top': '0', 'margin-bottom': '0', 'margin-left': '0', 'margin-right': '0',
        'disable-smart-shrinking': '', 'dpi': '96', 'zoom': '1',
    }
    try:
        return pdfkit.from_string(html, False, options=opciones)
    except Exception as exc:
        logger.exception('No se pudo generar la página de firmas')
        raise FirmaError('No se ha podido generar la página de firmas.') from exc


def _unir(original: bytes, pagina: bytes) -> bytes:
    from pypdf import PdfReader, PdfWriter
    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(original)))
    writer.append(PdfReader(io.BytesIO(pagina)))
    writer.add_metadata({'/Title': 'Contrato de trabajo firmado', '/Producer': 'SignaPlan'})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()



# ----------------------------------------------------------- ribete lateral
# Marca en el margen izquierdo de TODAS las páginas con quién firmó y cuándo,
# para que no se pueda colar o cambiar una página suelta sin que se note.

def _pdf_texto(texto: str) -> bytes:
    """Cadena literal PDF en WinAnsi (Helvetica estándar admite tildes y ñ)."""
    raw = texto.encode('cp1252', 'replace')
    raw = raw.replace(b'\\', b'\\\\').replace(b'(', b'\\(').replace(b')', b'\\)')
    return b'(' + raw + b')'


def _lineas_ribete(cf: ContratoFirma, *, metodo: str, firmante: str, fecha_empresa: str) -> list[str]:
    trab = cf.trab_nombre or f'{cf.user.name or ""} {cf.user.lastname or ""}'.strip()
    if cf.trab_dni:
        trab = f'{trab} ({cf.trab_dni})'
    trab_fecha = format_datetime(cf.trab_firmado_at, '%d/%m/%Y %H:%M:%S') if cf.trab_firmado_at else ''
    forma = 'certificado digital' if metodo == 'certificado' else 'firma manuscrita'
    return [
        f'Documento firmado electrónicamente en SignaPlan · Ref. contrato {cf.id} · '
        f'Huella del original (SHA-256): {(cf.original_sha256 or "")[:24]}… · Página {{n}} de {{total}}',
        f'Trabajador: {trab}, {trab_fecha}, firma manuscrita + código SMS  |  '
        f'Empresa: {firmante}, {fecha_empresa}, {forma}',
    ]


def _con_ribete(pdf: bytes, lineas: list[str]) -> bytes:
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import (
        DecodedStreamObject, DictionaryObject, NameObject,
    )
    from pypdf._page import PageObject

    reader = PdfReader(io.BytesIO(pdf))
    writer = PdfWriter()
    writer.append(reader)
    total = len(writer.pages)
    fuente = DictionaryObject({
        NameObject('/Type'): NameObject('/Font'),
        NameObject('/Subtype'): NameObject('/Type1'),
        NameObject('/BaseFont'): NameObject('/Helvetica'),
        NameObject('/Encoding'): NameObject('/WinAnsiEncoding'),
    })
    for n, page in enumerate(writer.pages, start=1):
        if page.get('/Rotate'):
            page.transfer_rotation_to_content()
        caja = page.cropbox
        x0, y0 = float(caja.left), float(caja.bottom)
        ancho, alto = float(caja.width), float(caja.height)
        tam = 7.0
        largo_max = alto - 40
        partes = [b'q 0.38 0.38 0.42 rg']
        for i, linea in enumerate(lineas):
            texto = linea.replace('{n}', str(n)).replace('{total}', str(total))
            # Helvetica ~0.5 em por carácter: si no cabe, se reduce la letra.
            t = min(tam, largo_max / max(len(texto) * 0.5, 1))
            x = x0 + 10 + i * (t + 3)
            partes.append(
                b'BT /FRib %.2f Tf 0 1 -1 0 %.2f %.2f Tm ' % (t, x + t, y0 + 20)
                + _pdf_texto(texto) + b' Tj ET'
            )
        partes.append(b'Q')
        capa = PageObject.create_blank_page(width=ancho, height=alto)
        stream = DecodedStreamObject()
        stream.set_data(b'\n'.join(partes))
        capa[NameObject('/Contents')] = writer._add_object(stream)
        capa[NameObject('/Resources')] = DictionaryObject({
            NameObject('/Font'): DictionaryObject({NameObject('/FRib'): fuente}),
        })
        if x0 or y0:
            from pypdf import Transformation
            page.merge_transformed_page(capa, Transformation().translate(x0, y0))
        else:
            page.merge_page(capa)
    writer.add_metadata({'/Title': 'Contrato de trabajo firmado', '/Producer': 'SignaPlan'})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def firmar_empresa_garabato(cf: ContratoFirma, actor: User, *, firma_png: str,
                            ip: str | None, user_agent: str | None) -> None:
    _exigir_empresa(cf, actor)
    png = _decodificar_png(firma_png)
    datos = _datos_pagina(cf, metodo='garabato', firmante=actor, emp_png=png)
    final = _con_ribete(
        _unir(leer(cf.original_path), _pagina_firmas(datos)),
        _lineas_ribete(cf, metodo='garabato', firmante=datos['emp_firmante'], fecha_empresa=datos['emp_fecha']),
    )
    cf.emp_metodo = 'garabato'
    cf.emp_firmante_id = actor.id
    cf.emp_firmante_nombre = datos['emp_firmante'][:200]
    cf.emp_firma_path = _guardar(png, '.png')
    cf.emp_firmado_at = utc_now()
    cf.emp_ip = (ip or '')[:64]
    cf.emp_user_agent = (user_agent or '')[:400]
    _cerrar(cf, final, actor)


def preparar_certificado(cf: ContratoFirma, actor: User) -> dict:
    """PDF a firmar con AutoFirma (contrato + página de firmas) y sus parámetros."""
    _exigir_empresa(cf, actor)
    datos = _datos_pagina(cf, metodo='certificado', firmante=actor, emp_png=None)
    # El ribete va ANTES de la firma con certificado: después la invalidaría.
    pre = _con_ribete(
        _unir(leer(cf.original_path), _pagina_firmas(datos)),
        _lineas_ribete(cf, metodo='certificado', firmante=datos['emp_firmante'], fecha_empresa=datos['emp_fecha']),
    )
    from pypdf import PdfReader
    paginas = len(PdfReader(io.BytesIO(pre)).pages)
    cf.presign_path = _guardar(pre, '.pdf')
    cf.presign_sha256 = sha256(pre)
    cf.emp_firmante_id = actor.id
    cf.emp_firmante_nombre = datos['emp_firmante'][:200]
    db.session.add(cf)
    params = '\n'.join([
        'mode=implicit',
        'alwaysCreateRevision=true',
        f'signaturePage={paginas}',
        f'signaturePositionOnPageLowerLeftX={SELLO_CERT["llx"]}',
        f'signaturePositionOnPageLowerLeftY={SELLO_CERT["lly"]}',
        f'signaturePositionOnPageUpperRightX={SELLO_CERT["urx"]}',
        f'signaturePositionOnPageUpperRightY={SELLO_CERT["ury"]}',
        'layer2Text=Firmado por $$SUBJECTCN$$ el $$SIGNDATE=dd/MM/yyyy HH:mm$$',
        'layer2FontSize=8',
        'signReason=Firma del contrato de trabajo por la empresa',
    ])
    return {
        'pdf_b64': base64.b64encode(pre).decode(),
        'algoritmo': 'SHA512withRSA',
        'formato': 'PAdES',
        'params': params,
        'presign_sha256': cf.presign_sha256,
    }


def _certificados_de_firma(pdf: bytes) -> list:
    """Certificados del último /Contents (CMS) del PDF firmado."""
    from cryptography.hazmat.primitives.serialization import pkcs7
    matches = list(re.finditer(rb'/Contents\s*<([0-9A-Fa-f]+)>', pdf))
    if not matches:
        return []
    hexdata = matches[-1].group(1)
    if len(hexdata) % 2:
        return []
    der = bytes.fromhex(hexdata.decode())
    # El hueco de /Contents va relleno de ceros: se recorta a la longitud que
    # declara la propia estructura DER (SEQUENCE).
    if len(der) < 2 or der[0] != 0x30:
        return []
    if der[1] & 0x80:
        n = der[1] & 0x7F
        if n == 0 or n > 4 or len(der) < 2 + n:
            return []
        largo = int.from_bytes(der[2:2 + n], 'big') + 2 + n
    else:
        largo = der[1] + 2
    if largo > len(der):
        return []
    der = der[:largo]
    try:
        return pkcs7.load_der_pkcs7_certificates(der)
    except Exception:
        logger.warning('No se pudieron leer los certificados de la firma', exc_info=True)
        return []


def _certificado_firmante(certs: list):
    from cryptography import x509
    for cert in certs:
        try:
            bc = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
            if bc.ca:
                continue
        except x509.ExtensionNotFound:
            pass
        return cert
    return certs[0] if certs else None


def _byte_range_cubre_todo(pdf: bytes) -> bool:
    m = list(re.finditer(rb'/ByteRange\s*\[\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s*\]', pdf))
    if not m:
        return False
    a, b, c, d = (int(x) for x in m[-1].groups())
    return a == 0 and c + d == len(pdf) and b < c


def _mismo_contenido(pre: bytes, firmado: bytes) -> bool:
    """Respaldo si AutoFirma reescribió el fichero: mismas páginas y mismo texto."""
    from pypdf import PdfReader
    try:
        ra, rb_ = PdfReader(io.BytesIO(pre)), PdfReader(io.BytesIO(firmado))
        if len(ra.pages) != len(rb_.pages):
            return False
        return all((pa.extract_text() or '') == (pb.extract_text() or '') for pa, pb in zip(ra.pages, rb_.pages))
    except Exception:
        return False


def completar_certificado(cf: ContratoFirma, actor: User, *, firmado_b64: str,
                          ip: str | None, user_agent: str | None) -> None:
    _exigir_empresa(cf, actor)
    if not cf.presign_path or cf.emp_firmante_id != actor.id:
        raise FirmaError('Vuelve a pulsar «Firmar con certificado».')
    try:
        firmado = base64.b64decode(re.sub(r'\s', '', firmado_b64 or ''), validate=False)
    except Exception as exc:
        raise FirmaError('La firma devuelta por AutoFirma no se puede leer.') from exc
    if not firmado or len(firmado) > MAX_PDF * 2 or not firmado[:5].startswith(b'%PDF'):
        raise FirmaError('AutoFirma no ha devuelto un PDF.')
    pre = leer(cf.presign_path)
    if sha256(pre) != cf.presign_sha256:
        raise FirmaError('El documento preparado ha cambiado. Vuelve a empezar la firma.')
    if not _byte_range_cubre_todo(firmado):
        raise FirmaError('El PDF devuelto no tiene una firma electrónica válida.')
    if not (firmado.startswith(pre) or _mismo_contenido(pre, firmado)):
        raise FirmaError('El PDF firmado no corresponde a este contrato.')
    cert = _certificado_firmante(_certificados_de_firma(firmado))
    if cert is None:
        raise FirmaError('No se encuentra el certificado en la firma.')
    cf.emp_metodo = 'certificado'
    cf.emp_firmado_at = utc_now()
    cf.emp_ip = (ip or '')[:64]
    cf.emp_user_agent = (user_agent or '')[:400]
    cf.emp_cert_subject = cert.subject.rfc4514_string()[:400]
    cf.emp_cert_issuer = cert.issuer.rfc4514_string()[:400]
    cf.emp_cert_serial = format(cert.serial_number, 'X')[:80]
    _cerrar(cf, firmado, actor)


def _cerrar(cf: ContratoFirma, final: bytes, actor: User) -> None:
    """Guarda el PDF final y lo deja como documento validado del trabajador."""
    from app.services.documentacion_service import guardar_bytes_documento
    cf.final_path = _guardar(final, '.pdf')
    cf.final_sha256 = sha256(final)
    cf.estado = 'firmado'
    db.session.add(cf)
    tipo = tipo_contrato()
    if tipo is not None:
        for viejo in DocumentoAporte.query.filter_by(user_id=cf.user_id, tipo_id=tipo.id, vigente=True).all():
            viejo.vigente = False
            db.session.add(viejo)
        aporte = DocumentoAporte(
            tipo_id=tipo.id,
            user_id=cf.user_id,
            archivo_path=guardar_bytes_documento(final, '.pdf'),
            nombre_original='Contrato firmado.pdf',
            estado='validado',
            validado_por_id=actor.id,
            validado_at=utc_now(),
            subido_por_id=actor.id,
            nota_oficina='Firmado en el Planner por el trabajador y la empresa.',
            vigente=True,
        )
        db.session.add(aporte)
        db.session.flush()
        cf.aporte_id = aporte.id
    metodo = 'certificado electrónico' if cf.emp_metodo == 'certificado' else 'firma manuscrita'
    register_log(actor.id, 'contratacion', 'Contrato firmado por la empresa',
                 f'Firma de la empresa con {metodo}.', target_user_id=cf.user_id)
    from app.services.contratacion_service import refrescar_fase
    user = User.query.get(cf.user_id)
    if user is not None:
        refrescar_fase(user)
