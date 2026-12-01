# app/services/fleet_overview_service.py
"""
Vista de flota de un vistazo: quién lleva cada coche hoy, en qué obra, cómo
está los próximos días y cuándo queda libre.

Solo lectura y en bloque (pocas consultas para toda la flota), para el listado
de Flota y la parrilla vehículos × días.
"""
from __future__ import annotations

from datetime import timedelta

from app.models import (
    Asignacion,
    AsignacionVehiculo,
    Festivo,
    Obra,
    User,
)
from app.services.leave_service import build_leaves_by_user, leave_covering
from app.utils.timezone_utils import today_local

ESTADO_OCUPADO = 'ocupado'
ESTADO_LIBRE = 'libre'
ESTADO_AUSENCIA = 'ausencia'  # planificado, pero el conductor está de ausencia → libre de facto
ESTADO_NO_LABORABLE = 'no_laborable'

_DIAS_CORTOS = ('L', 'M', 'X', 'J', 'V', 'S', 'D')


def _label_user(u):
    if not u:
        return ''
    return f"{(u.name or '').strip()} {(u.lastname or '').strip()}".strip() or f'#{u.id}'


def _iniciales(u):
    if not u:
        return ''
    partes = [p for p in f"{u.name or ''} {u.lastname or ''}".split() if p]
    if not partes:
        return '?'
    if len(partes) == 1:
        return partes[0][:2].upper()
    return (partes[0][0] + partes[1][0]).upper()


def _obra_label(o):
    if not o:
        return ''
    return (o.nombre or o.codigo or f'#{o.id}').strip()


def fleet_overview(vehiculos, *, desde=None, dias=14, buscar_libre_hasta=60):
    """
    Devuelve (dias_cab, filas, resumen):

    - dias_cab: [{fecha, dia, num, laborable, hoy}]
    - filas: {vehiculo_id: {
          'celdas': [{fecha, estado, conductor, iniciales, obra}],
          'hoy': celda de hoy (o None),
          'proximo_libre': date | None (primer día laborable libre desde hoy),
          'proxima_ocupacion': date | None (si hoy está libre, cuándo deja de estarlo),
      }}
    - resumen: {en_uso_hoy, libres_hoy, total}
    """
    hoy = today_local()
    desde = desde or hoy
    hasta = desde + timedelta(days=max(1, dias) - 1)
    horizonte = max(hasta, hoy + timedelta(days=buscar_libre_hasta))

    veh_ids = [v.id for v in vehiculos]
    if not veh_ids:
        # Sin flota: cabecera de días igualmente (la parrilla la necesita).
        vacia = []
        d = desde
        while d <= hasta:
            vacia.append({'fecha': d, 'dia': _DIAS_CORTOS[d.weekday()], 'num': d.day,
                          'laborable': d.weekday() < 5, 'hoy': d == hoy})
            d += timedelta(days=1)
        return vacia, {}, {'en_uso_hoy': 0, 'libres_hoy': 0, 'total': 0}

    rango_ini = min(desde, hoy)
    asigs = AsignacionVehiculo.query.filter(
        AsignacionVehiculo.vehiculo_id.in_(veh_ids),
        AsignacionVehiculo.fecha >= rango_ini,
        AsignacionVehiculo.fecha <= horizonte,
        AsignacionVehiculo.estado == 'efectiva',
    ).all()
    plan = {(a.vehiculo_id, a.fecha): a for a in asigs}

    user_ids = {a.user_id for a in asigs if a.user_id}
    users = {u.id: u for u in User.query.filter(User.id.in_(user_ids)).all()} if user_ids else {}
    leaves = build_leaves_by_user(list(user_ids), rango_ini, horizonte) if user_ids else {}

    festivos = {
        f.fecha for f in Festivo.query.filter(
            Festivo.fecha >= rango_ini, Festivo.fecha <= horizonte
        ).all()
    }

    def laborable(d):
        return d.weekday() < 5 and d not in festivos

    # Obra del conductor en cada día de la ventana visible (para «Hoy: X · obra»).
    obra_de = {}
    if user_ids:
        rows = (
            Asignacion.query
            .filter(
                Asignacion.user_id.in_(user_ids),
                Asignacion.fecha >= rango_ini,
                Asignacion.fecha <= hasta,
            )
            .with_entities(Asignacion.user_id, Asignacion.fecha, Asignacion.obra_id)
            .all()
        )
        obra_ids = {r.obra_id for r in rows}
        obras = {o.id: o for o in Obra.query.filter(Obra.id.in_(obra_ids)).all()} if obra_ids else {}
        for r in rows:
            obra_de.setdefault((r.user_id, r.fecha), obras.get(r.obra_id))

    def estado_dia(vid, d):
        a = plan.get((vid, d))
        if not a:
            return (ESTADO_LIBRE if laborable(d) else ESTADO_NO_LABORABLE), None
        if leave_covering(leaves.get(a.user_id), d) is not None:
            return ESTADO_AUSENCIA, a
        return ESTADO_OCUPADO, a

    dias_cab = []
    d = desde
    while d <= hasta:
        dias_cab.append({
            'fecha': d,
            'dia': _DIAS_CORTOS[d.weekday()],
            'num': d.day,
            'laborable': laborable(d),
            'hoy': d == hoy,
        })
        d += timedelta(days=1)

    filas = {}
    en_uso_hoy = 0
    for vid in veh_ids:
        celdas = []
        for cab in dias_cab:
            est, a = estado_dia(vid, cab['fecha'])
            u = users.get(a.user_id) if a else None
            celdas.append({
                'fecha': cab['fecha'],
                'estado': est,
                'conductor': _label_user(u),
                'iniciales': _iniciales(u),
                'obra': _obra_label(obra_de.get((a.user_id, cab['fecha']))) if a else '',
            })

        est_hoy, a_hoy = estado_dia(vid, hoy)
        u_hoy = users.get(a_hoy.user_id) if a_hoy else None
        celda_hoy = {
            'fecha': hoy,
            'estado': est_hoy,
            'conductor': _label_user(u_hoy),
            'obra': _obra_label(obra_de.get((a_hoy.user_id, hoy))) if a_hoy else '',
        }
        if est_hoy == ESTADO_OCUPADO:
            en_uso_hoy += 1

        proximo_libre = None
        proxima_ocupacion = None
        d = hoy
        while d <= horizonte:
            if laborable(d):
                est, _ = estado_dia(vid, d)
                libre = est in (ESTADO_LIBRE, ESTADO_AUSENCIA)
                if libre and proximo_libre is None:
                    proximo_libre = d
                if not libre and est_hoy != ESTADO_OCUPADO and d > hoy and proxima_ocupacion is None:
                    proxima_ocupacion = d
                if proximo_libre and (proxima_ocupacion or est_hoy == ESTADO_OCUPADO):
                    break
            d += timedelta(days=1)

        filas[vid] = {
            'celdas': celdas,
            'hoy': celda_hoy,
            'proximo_libre': proximo_libre,
            'proxima_ocupacion': proxima_ocupacion,
        }

    resumen = {
        'en_uso_hoy': en_uso_hoy,
        'libres_hoy': len(veh_ids) - en_uso_hoy,
        'total': len(veh_ids),
    }
    return dias_cab, filas, resumen


def flota_hoy_para_panel(user):
    """Bloque «Flota hoy» de los paneles de inicio (None si no ve flota o no hay coches)."""
    from flask import current_app
    from app.models import Vehiculo
    from app.services.permission_service import user_can
    if not user_can(user, 'vehiculos', 'r'):
        return None
    try:
        vehs = Vehiculo.query.filter(Vehiculo.active.is_(True)).all()
        if not vehs:
            return None
        _, _, resumen = fleet_overview(vehs, dias=1, buscar_libre_hasta=0)
        avisos = []
        for v in vehs:
            for et, fe, niv in v.avisos_caducidad():
                avisos.append({'v': v, 'que': et, 'fecha': fe, 'nivel': niv})
        avisos.sort(key=lambda a: a['fecha'])
        n_probables = n_varios = 0
        try:
            from app.services.vehicle_daily_insights_service import (
                obras_con_varios_vehiculos,
                vehiculos_sin_fichaje_ayer,
            )
            n_probables = len(vehiculos_sin_fichaje_ayer()['lista'])
            n_varios = len(obras_con_varios_vehiculos())
        except Exception:
            current_app.logger.exception('Panel: avisos diarios de flota')
        return {
            'resumen': resumen, 'avisos': avisos[:5], 'n_avisos': len(avisos),
            'n_probables_libres': n_probables, 'n_obras_varios_vehiculos': n_varios,
        }
    except Exception:
        current_app.logger.exception('Panel: no se pudo calcular la flota de hoy')
        return None
