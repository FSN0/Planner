"""Firma de contratos: trabajador (SMS + dedo), empresa (dedo o AutoFirma), ajustes.

Incluye el «servidor intermedio» de AutoFirma (/firma/afirma/storage y
/firma/afirma/retrieve) que usan el móvil y algunos navegadores para devolver
la firma. Los datos que pasan por ahí van cifrados por AutoFirma con una clave
que solo conoce el navegador; aquí solo se guardan unos minutos.
"""
from __future__ import annotations

import os
import re
import time

from flask import (
    Blueprint, Response, abort, current_app, flash, jsonify, redirect,
    render_template, request, send_file, url_for,
)
from flask_login import current_user, login_required

from app import csrf, db, limiter
from app.models import ContratoFirma, User
from app.services import firma_contrato_service as svc
from app.services import sms_service
from app.services.i18n_service import translate
from app.services.permission_service import user_can
from app.services.tenant_modules import has_firma_contratos

firma_bp = Blueprint('firma', __name__, url_prefix='/firma')

AFIRMA_TTL = 300  # segundos
AFIRMA_MAX = 30 * 1024 * 1024
AFIRMA_MAX_FICHEROS = 200
_AFIRMA_ID = re.compile(r'^[A-Za-z0-9_-]{8,128}$')


@firma_bp.before_request
def _modulo():
    if not has_firma_contratos():
        abort(404)


def _ip():
    return (request.access_route[0] if request.access_route else request.remote_addr) or ''


def _ua():
    return (request.headers.get('User-Agent') or '')[:400]


def _ok(**kw):
    return jsonify({'ok': True, **kw})


def _err(exc, status=400):
    return jsonify({'ok': False, 'error': str(exc)}), status


def _contrato(contrato_id) -> ContratoFirma:
    cf = ContratoFirma.query.get_or_404(contrato_id)
    return cf


def _es_oficina(user) -> bool:
    return user_can(user, 'contratacion', 'r') or svc.puede_firmar_empresa(user)


def _enviar_pdf(nombre, descarga):
    path = svc.ruta(nombre)
    if not path:
        abort(404)
    return send_file(path, mimetype='application/pdf', as_attachment=False,
                     download_name=descarga, max_age=0)


# ------------------------------------------------------------------ trabajador

@firma_bp.route('/contrato/<int:contrato_id>')
@login_required
def trabajador(contrato_id):
    cf = _contrato(contrato_id)
    if cf.user_id != current_user.id:
        if _es_oficina(current_user):
            return redirect(url_for('compliance.contratacion_ficha', user_id=cf.user_id))
        abort(404)
    from app.services.tenant_branding_service import logo_data_uri
    telefono = ''
    try:
        telefono = sms_service.enmascarar(sms_service.normalizar_telefono(current_user.telefono or ''))
    except sms_service.SmsError:
        telefono = ''
    return render_template('firma/trabajador.html', cf=cf, telefono=telefono,
                           brand_logo_src=logo_data_uri())


@firma_bp.route('/contrato/<int:contrato_id>/original.pdf')
@login_required
def original(contrato_id):
    cf = _contrato(contrato_id)
    if cf.user_id != current_user.id and not _es_oficina(current_user):
        abort(404)
    return _enviar_pdf(cf.original_path, 'Contrato.pdf')


@firma_bp.route('/contrato/<int:contrato_id>/firmado.pdf')
@login_required
def firmado(contrato_id):
    cf = _contrato(contrato_id)
    if cf.user_id != current_user.id and not _es_oficina(current_user):
        abort(404)
    if cf.estado != 'firmado':
        abort(404)
    return _enviar_pdf(cf.final_path, 'Contrato firmado.pdf')


@firma_bp.route('/contrato/<int:contrato_id>/codigo', methods=['POST'])
@login_required
@limiter.limit('10 per minute')
def trabajador_codigo(contrato_id):
    cf = _contrato(contrato_id)
    try:
        destino, numero = svc.enviar_codigo(cf, current_user)
        db.session.commit()
    except svc.FirmaError as exc:
        db.session.commit()
        return _err(exc)
    if numero > 1:
        texto = translate(
            'Te hemos enviado el código #{n} al {tel}. Los SMS a veces tardan o llegan desordenados: '
            'usa solo el que pone «#{n}».', n=numero, tel=destino)
    else:
        texto = translate('Te hemos enviado el código #{n} por SMS al {tel}. A veces tarda un par de minutos.',
                          n=numero, tel=destino)
    return _ok(message=texto, numero=numero)


@firma_bp.route('/contrato/<int:contrato_id>/firmar', methods=['POST'])
@login_required
@limiter.limit('20 per minute')
def trabajador_firmar(contrato_id):
    cf = _contrato(contrato_id)
    data = request.get_json(silent=True) or {}
    try:
        svc.firmar_trabajador(
            cf, current_user,
            codigo=data.get('codigo') or '', firma_png=data.get('firma') or '',
            acepta=bool(data.get('acepta')), ip=_ip(), user_agent=_ua(),
        )
        db.session.commit()
    except svc.FirmaError as exc:
        # Los intentos fallidos cuentan: se guardan.
        db.session.commit()
        return _err(exc)
    return _ok(message=translate('Contrato firmado. Ahora lo firmará la empresa.'))


# -------------------------------------------------------------------- oficina

def _exigir_oficina_w():
    if not user_can(current_user, 'contratacion', 'w'):
        abort(403)


@firma_bp.route('/gestion/<int:user_id>/subir', methods=['POST'])
@login_required
def gestion_subir(user_id):
    _exigir_oficina_w()
    user = User.query.get_or_404(user_id)
    try:
        cf = svc.subir_contrato(user, request.files.get('contrato'), actor=current_user,
                                avisar_sms=request.form.get('avisar_sms') == 'on')
        db.session.commit()
        flash(translate('Contrato subido. Ya lo puede firmar desde el móvil.'), 'success')
    except (svc.FirmaError, sms_service.SmsError) as exc:
        db.session.rollback()
        flash(str(exc), 'danger')
        return redirect(url_for('compliance.contratacion_ficha', user_id=user_id))
    if request.form.get('avisar_sms') == 'on':
        flash(translate('Le hemos avisado por SMS con el enlace.'), 'success')
    return redirect(url_for('compliance.contratacion_ficha', user_id=cf.user_id))


@firma_bp.route('/gestion/contrato/<int:contrato_id>/avisar', methods=['POST'])
@login_required
def gestion_avisar(contrato_id):
    _exigir_oficina_w()
    cf = _contrato(contrato_id)
    try:
        if cf.estado != 'pendiente_trabajador':
            raise svc.FirmaError(translate('Este contrato ya no está pendiente del trabajador.'))
        svc.avisar_trabajador(cf)
        flash(translate('Le hemos avisado por SMS con el enlace.'), 'success')
    except (svc.FirmaError, sms_service.SmsError) as exc:
        flash(str(exc), 'danger')
    return redirect(url_for('compliance.contratacion_ficha', user_id=cf.user_id))


@firma_bp.route('/gestion/contrato/<int:contrato_id>/anular', methods=['POST'])
@login_required
def gestion_anular(contrato_id):
    _exigir_oficina_w()
    cf = _contrato(contrato_id)
    try:
        svc.anular(cf, actor=current_user, motivo=request.form.get('motivo') or '')
        db.session.commit()
        flash(translate('Contrato anulado.'), 'success')
    except svc.FirmaError as exc:
        db.session.rollback()
        flash(str(exc), 'danger')
    return redirect(url_for('compliance.contratacion_ficha', user_id=cf.user_id))


# -------------------------------------------------------------------- empresa

def _exigir_firmante():
    if not svc.puede_firmar_empresa(current_user):
        abort(403)


@firma_bp.route('/empresa')
@login_required
def empresa_lista():
    _exigir_firmante()
    firmados = (
        ContratoFirma.query.filter_by(estado='firmado')
        .order_by(ContratoFirma.emp_firmado_at.desc()).limit(30).all()
    )
    return render_template('firma/empresa_lista.html', pendientes=svc.pendientes_empresa(), firmados=firmados)


@firma_bp.route('/empresa/<int:contrato_id>')
@login_required
def empresa(contrato_id):
    _exigir_firmante()
    cf = _contrato(contrato_id)
    return render_template('firma/empresa.html', cf=cf)


@firma_bp.route('/empresa/<int:contrato_id>/garabato', methods=['POST'])
@login_required
def empresa_garabato(contrato_id):
    _exigir_firmante()
    cf = _contrato(contrato_id)
    data = request.get_json(silent=True) or {}
    try:
        svc.firmar_empresa_garabato(cf, current_user, firma_png=data.get('firma') or '', ip=_ip(), user_agent=_ua())
        db.session.commit()
    except svc.FirmaError as exc:
        db.session.rollback()
        return _err(exc)
    return _ok(message=translate('Contrato firmado.'), url=url_for('firma.firmado', contrato_id=cf.id))


@firma_bp.route('/empresa/<int:contrato_id>/preparar', methods=['POST'])
@login_required
def empresa_preparar(contrato_id):
    _exigir_firmante()
    cf = _contrato(contrato_id)
    try:
        datos = svc.preparar_certificado(cf, current_user)
        db.session.commit()
    except svc.FirmaError as exc:
        db.session.rollback()
        return _err(exc)
    return _ok(**datos)


@firma_bp.route('/empresa/<int:contrato_id>/certificado', methods=['POST'])
@login_required
def empresa_certificado(contrato_id):
    _exigir_firmante()
    cf = _contrato(contrato_id)
    data = request.get_json(silent=True) or {}
    try:
        svc.completar_certificado(cf, current_user, firmado_b64=data.get('firmado') or '', ip=_ip(), user_agent=_ua())
        db.session.commit()
    except svc.FirmaError as exc:
        db.session.rollback()
        return _err(exc)
    return _ok(message=translate('Contrato firmado con certificado.'), url=url_for('firma.firmado', contrato_id=cf.id))


# --------------------------------------------------------------------- ajustes

def _exigir_ajustes():
    if not user_can(current_user, 'configuracion', 'w'):
        abort(403)


@firma_bp.route('/ajustes', methods=['GET', 'POST'])
@login_required
def ajustes():
    _exigir_ajustes()
    if request.method == 'POST':
        try:
            sms_service.save_config(
                modo=request.form.get('modo') or '',
                url=request.form.get('url') or '',
                usuario=request.form.get('usuario') or '',
                token=request.form.get('token') or None,
                remitente=request.form.get('remitente') or '',
            )
            svc.exigir_para_finalizar(request.form.get('exigir') == 'on')
            db.session.commit()
            flash(translate('Ajustes guardados.'), 'success')
        except Exception as exc:
            db.session.rollback()
            flash(str(exc), 'danger')
        return redirect(url_for('firma.ajustes'))
    cfg = sms_service.get_config()
    return render_template('firma/ajustes.html', cfg=cfg, exigir=svc.exigir_para_finalizar(),
                           url_defecto=sms_service.URL_POR_DEFECTO)


@firma_bp.route('/ajustes/prueba', methods=['POST'])
@login_required
def ajustes_prueba():
    _exigir_ajustes()
    try:
        env = sms_service.enviar(request.form.get('telefono') or '',
                                 'Prueba de SMS desde el Planner. Si te llega, el envio funciona.')
        if env.simulado:
            flash(translate('Modo simulado: no se ha enviado nada (mira el log).'), 'warning')
        else:
            flash(translate('SMS enviado a {tel}.', tel=sms_service.enmascarar(env.destino)), 'success')
    except sms_service.SmsError as exc:
        flash(str(exc), 'danger')
    return redirect(url_for('firma.ajustes'))


# ------------------------------------------- servidor intermedio de AutoFirma

def _afirma_dir():
    base = os.path.abspath(os.path.join(current_app.root_path, '..', 'uploads', 'afirma_tmp'))
    os.makedirs(base, exist_ok=True)
    return base


def _afirma_limpiar(base):
    ahora = time.time()
    for nombre in os.listdir(base):
        path = os.path.join(base, nombre)
        try:
            if os.path.isfile(path) and ahora - os.path.getmtime(path) > AFIRMA_TTL:
                os.remove(path)
        except OSError:
            pass


def _afirma_resp(texto):
    resp = Response(texto, mimetype='text/plain')
    resp.headers['Access-Control-Allow-Origin'] = '*'
    resp.headers['Cache-Control'] = 'no-store'
    return resp


def _afirma_params():
    if request.method == 'GET':
        return request.args
    if request.content_length and request.content_length > AFIRMA_MAX:
        abort(413)
    return request.form if request.form else request.args


@firma_bp.route('/afirma/storage', methods=['GET', 'POST'])
@csrf.exempt
@limiter.limit('120 per minute')
def afirma_storage():
    p = _afirma_params()
    op = p.get('op')
    if op == 'check':
        return _afirma_resp('OK')
    if op != 'put' or not p.get('v'):
        return _afirma_resp('ERR-01:=Operacion no soportada')
    ident = p.get('id') or ''
    if not _AFIRMA_ID.match(ident):
        return _afirma_resp('ERR-05:=Identificador no valido')
    datos = p.get('dat') or 'ERR-07:=Faltan datos'
    if len(datos) > AFIRMA_MAX:
        return _afirma_resp('ERR-07:=Datos demasiado grandes')
    base = _afirma_dir()
    _afirma_limpiar(base)
    if len(os.listdir(base)) >= AFIRMA_MAX_FICHEROS:
        return _afirma_resp('ERR-07:=Servicio ocupado')
    with open(os.path.join(base, ident), 'w', encoding='utf-8') as fh:
        fh.write(datos)
    return _afirma_resp('OK')


@firma_bp.route('/afirma/retrieve', methods=['GET', 'POST'])
@csrf.exempt
@limiter.limit('600 per minute')
def afirma_retrieve():
    p = _afirma_params()
    op = p.get('op')
    if op == 'check':
        return _afirma_resp('OK')
    if op != 'get' or not p.get('v'):
        return _afirma_resp('ERR-01:=Operacion no soportada')
    ident = p.get('id') or ''
    if not _AFIRMA_ID.match(ident):
        return _afirma_resp('ERR-05:=Identificador no valido')
    base = _afirma_dir()
    _afirma_limpiar(base)
    path = os.path.join(base, ident)
    if not os.path.isfile(path):
        return _afirma_resp('ERR-06:=No hay datos')
    with open(path, encoding='utf-8') as fh:
        datos = fh.read()
    os.remove(path)
    return _afirma_resp(datos)
