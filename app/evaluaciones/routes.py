# app/evaluaciones/routes.py
#
# Módulo Evaluaciones: periodos de evaluación obligatoria.
#   /evaluaciones/          → jefe: su lista para evaluar; admin: gestión.
#   /evaluaciones/gestion   → admin: configuración, periodos y avance.

from datetime import date, datetime

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app import db
from app.services.i18n_service import translate

evaluaciones_bp = Blueprint('evaluaciones', __name__, url_prefix='/evaluaciones')


@evaluaciones_bp.before_request
def _modulo_activo():
    from app.services.tenant_modules import has_evaluaciones
    if not has_evaluaciones():
        abort(404)


def _json_error(msg, code=400):
    return jsonify({'success': False, 'message': translate(msg)}), code


def _parse_date(raw):
    raw = (raw or '').strip()
    if not raw:
        return None
    return datetime.strptime(raw, '%Y-%m-%d').date()


def _require_gestion():
    from app.services.evaluaciones_service import puede_gestionar
    if not puede_gestionar(current_user):
        abort(403)


# --- Jefe -------------------------------------------------------------------

@evaluaciones_bp.route('/', methods=['GET'])
@login_required
def index():
    from app.services.evaluaciones_service import plazos_para_jefe, puede_gestionar

    plazos = plazos_para_jefe(current_user)
    gestiona = puede_gestionar(current_user)
    if not plazos and gestiona:
        return redirect(url_for('evaluaciones.gestion'))
    return render_template(
        'evaluaciones/jefe.html',
        plazos=plazos,
        puede_gestionar=gestiona,
        hoy=date.today(),
    )


@evaluaciones_bp.route('/api/tarea/<int:tarea_id>/evaluar', methods=['POST'])
@login_required
def api_evaluar(tarea_id):
    from app.services.evaluaciones_service import evaluar
    try:
        tarea = evaluar(tarea_id, current_user, request.get_json(silent=True) or {})
        db.session.commit()
    except LookupError as e:
        db.session.rollback()
        return _json_error(str(e), 404)
    except PermissionError as e:
        db.session.rollback()
        return _json_error(str(e), 403)
    except ValueError as e:
        db.session.rollback()
        return _json_error(str(e), 400)
    return jsonify({'success': True, 'estado': tarea.estado})


@evaluaciones_bp.route('/api/tarea/<int:tarea_id>/no_procede', methods=['POST'])
@login_required
def api_no_procede(tarea_id):
    from app.services.evaluaciones_service import deshacer_no_procede, marcar_no_procede
    data = request.get_json(silent=True) or {}
    try:
        if data.get('deshacer'):
            tarea = deshacer_no_procede(tarea_id, current_user)
        else:
            tarea = marcar_no_procede(tarea_id, current_user, data.get('nota') or '')
        db.session.commit()
    except LookupError as e:
        db.session.rollback()
        return _json_error(str(e), 404)
    except PermissionError as e:
        db.session.rollback()
        return _json_error(str(e), 403)
    return jsonify({'success': True, 'estado': tarea.estado})


# --- Admin ------------------------------------------------------------------

@evaluaciones_bp.route('/gestion', methods=['GET'])
@login_required
def gestion():
    _require_gestion()
    from app.services.evaluaciones_service import (
        fechas_programadas,
        get_config,
        nombre_por_defecto,
        proximas_fechas,
        resumen_periodos,
        ventana_por_defecto,
    )
    hoy = date.today()
    cfg = get_config()
    desde, hasta = ventana_por_defecto(hoy, cfg)
    return render_template(
        'evaluaciones/gestion.html',
        cfg=cfg,
        periodos=resumen_periodos(hoy),
        proximas=proximas_fechas(hoy, cfg) if cfg['auto'] else [],
        fechas_anio=fechas_programadas(hoy.year, cfg),
        nuevo_desde=desde,
        nuevo_hasta=hasta,
        nuevo_nombre=nombre_por_defecto(hoy, cfg),
        hoy=hoy,
    )


@evaluaciones_bp.route('/gestion/config', methods=['POST'])
@login_required
def gestion_config():
    _require_gestion()
    from app.services.evaluaciones_service import save_config
    save_config({
        'auto': request.form.get('auto'),
        'veces': request.form.get('veces'),
        'primera_fecha': request.form.get('primera_fecha'),
        'min_dias': request.form.get('min_dias'),
        'plazo_dias': request.form.get('plazo_dias'),
        'motivo_obligatorio': request.form.get('motivo_obligatorio'),
    })
    db.session.commit()
    flash(translate('Configuración de evaluaciones guardada.'), 'success')
    return redirect(url_for('evaluaciones.gestion'))


@evaluaciones_bp.route('/gestion/abrir', methods=['POST'])
@login_required
def gestion_abrir():
    _require_gestion()
    from app.services.evaluaciones_service import abrir_periodo
    try:
        periodo = abrir_periodo(
            ventana_desde=_parse_date(request.form.get('desde')),
            ventana_hasta=_parse_date(request.form.get('hasta')),
            nombre=request.form.get('nombre'),
            origen='manual',
            created_by_id=current_user.id,
        )
        db.session.commit()
    except ValueError as e:
        db.session.rollback()
        flash(translate(str(e)), 'danger')
        return redirect(url_for('evaluaciones.gestion'))
    n_jefes = periodo.jefes.count()
    flash(
        translate('Periodo abierto.') + f' {periodo.nombre}: {n_jefes} ' + translate('jefes con operarios por evaluar.'),
        'success',
    )
    return redirect(url_for('evaluaciones.gestion'))


@evaluaciones_bp.route('/gestion/plazo/<int:plazo_id>/reabrir', methods=['POST'])
@login_required
def gestion_reabrir(plazo_id):
    _require_gestion()
    from app.services.evaluaciones_service import reabrir_plazo
    try:
        reabrir_plazo(plazo_id, current_user, _parse_date(request.form.get('hasta')))
        db.session.commit()
    except LookupError:
        abort(404)
    except ValueError as e:
        db.session.rollback()
        flash(translate(str(e)), 'danger')
        return redirect(url_for('evaluaciones.gestion'))
    flash(translate('Plazo reabierto.'), 'success')
    return redirect(url_for('evaluaciones.gestion'))


@evaluaciones_bp.route('/gestion/plazo/<int:plazo_id>/cerrar', methods=['POST'])
@login_required
def gestion_cerrar(plazo_id):
    _require_gestion()
    from app.services.evaluaciones_service import cerrar_plazo
    try:
        cerrar_plazo(plazo_id)
        db.session.commit()
    except LookupError:
        abort(404)
    flash(translate('Plazo cerrado.'), 'success')
    return redirect(url_for('evaluaciones.gestion'))


@evaluaciones_bp.route('/gestion/periodo/<int:periodo_id>/borrar', methods=['POST'])
@login_required
def gestion_borrar(periodo_id):
    _require_gestion()
    from app.services.evaluaciones_service import borrar_periodo
    try:
        borrar_periodo(periodo_id)
        db.session.commit()
    except LookupError:
        abort(404)
    flash(translate('Periodo borrado. Las valoraciones ya hechas se conservan.'), 'success')
    return redirect(url_for('evaluaciones.gestion'))


@evaluaciones_bp.route('/gestion/plazo/<int:plazo_id>/detalle', methods=['GET'])
@login_required
def gestion_detalle(plazo_id):
    _require_gestion()
    from app.services.evaluaciones_service import tareas_de_plazo
    try:
        tareas = tareas_de_plazo(plazo_id)
    except LookupError:
        abort(404)
    return jsonify({
        'success': True,
        'tareas': [
            {
                'nombre': f'{t.user.name} {t.user.lastname}'.strip(),
                'dias': t.dias,
                'estado': t.estado,
                'actitud': t.rating.actitud if t.rating else None,
                'conocimiento': t.rating.conocimiento if t.rating else None,
                'motivo': (t.rating.reason if t.rating else t.nota) or '',
                'worker_url': url_for('admin.worker_panel', user_id=t.user_id),
            }
            for t in tareas
        ],
    })
