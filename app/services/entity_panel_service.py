# app/services/entity_panel_service.py
"""Estadísticas e indicadores para fichas de Obra, Empleado, Empresa y Vehículo."""

from datetime import timedelta

from flask import url_for
from sqlalchemy import func, distinct, or_

from app import db
from app.models import (
    User, Asignacion, Solicitud, RegistroFichaje, Rating, Obra,
    ROLE_OPERARIO, ROLE_JEFE,
)
from app.services.i18n_service import translate as _
from app.utils.timezone_utils import today_local

OPEN_SOLICITUD = ('PENDIENTE', 'EN_PROCESO')
FICHAJE_INCIDENTES = ('Conflicto', 'Paracaidista', 'Ausencia')
FICHAJE_OK = (
    'Correcto', 'Correcto_Automatico', 'Aceptado_Odoo',
    'Resuelto_Movido', 'Resuelto_Asignado', 'Resuelto_Dividido',
    'Resuelto_Ignorado', 'Resuelto_Falta', 'Resuelto_Ausencia',
    'Exento_Ausencia', 'Cerrado_Multiobra',
)


def _tf(msgid, **kwargs):
    """Traduce msgid y aplica .format(**kwargs) sobre el resultado."""
    return _(msgid).format(**kwargs)


def _stats_sin_buzon(stats):
    """Si el rol jefe_obra escribe en directo, el KPI de buzón no aplica."""
    from app.models import ROLE_JEFE
    from app.services.assign_mode_service import role_assigns_direct

    if role_assigns_direct(ROLE_JEFE):
        return [s for s in stats if s.get('key') != 'solicitudes']
    return stats


def _month_bounds(ref):
    start = ref.replace(day=1)
    if start.month == 12:
        end = start.replace(year=start.year + 1, month=1, day=1) - timedelta(days=1)
    else:
        end = start.replace(month=start.month + 1, day=1) - timedelta(days=1)
    return start, end


def _asignaciones_empresa_q(company_id):
    """Asignaciones atribuibles a una empresa (snapshot o empresa actual del operario)."""
    return (
        Asignacion.query
        .outerjoin(User, Asignacion.user_id == User.id)
        .filter(or_(Asignacion.company_id == company_id, User.company_id == company_id))
    )


def _odometer_regs_for_worker(worker, start_date, end_date, end_exclusive=True):
    """RegistroOdometro del rango cuyo conductor Odoo (o planned_user) es este operario."""
    from sqlalchemy import or_
    from app.models import RegistroOdometro
    from app.services.vehicle_sync_service import _build_user_indexes, _match_driver_user, _norm_name

    q = RegistroOdometro.query.filter(RegistroOdometro.fecha >= start_date)
    if end_exclusive:
        q = q.filter(RegistroOdometro.fecha < end_date)
    else:
        q = q.filter(RegistroOdometro.fecha <= end_date)

    partner_ids = []
    ext = getattr(worker, 'external_ids', None) or {}
    for key in ('odoo', 'odoo_partner', 'partner'):
        val = ext.get(key)
        if val is None or str(val).strip() == '':
            continue
        try:
            partner_ids.append(int(val))
        except (TypeError, ValueError):
            continue

    full_name = _norm_name(f"{getattr(worker, 'name', '') or ''} {getattr(worker, 'lastname', '') or ''}")

    # Candidatos SQL (planned_user / partner_id) + filas con nombre para match por texto
    clauses = [RegistroOdometro.planned_user_id == worker.id]
    if partner_ids:
        clauses.append(RegistroOdometro.odoo_driver_partner_id.in_(partner_ids))
    if full_name:
        clauses.append(RegistroOdometro.odoo_driver_name.isnot(None))

    candidates = q.filter(or_(*clauses)).all() if clauses else []

    users_by_odoo, users_by_name = _build_user_indexes()
    matched = []
    seen = set()
    for reg in candidates:
        if reg.id in seen:
            continue
        if reg.planned_user_id == worker.id:
            matched.append(reg)
            seen.add(reg.id)
            continue
        # Solo uso real respaldado por viaje tms.shipment (NO odómetro contaminado)
        if not getattr(reg, 'viaje_odoo_id', None):
            continue
        has_usage = bool(
            reg.valor is not None
            or reg.qty_km is not None
            or (reg.odoo_driver_name or '').strip()
            or reg.odoo_driver_partner_id
        )
        if not has_usage:
            continue
        u = _match_driver_user(
            reg.odoo_driver_partner_id,
            reg.odoo_driver_name,
            users_by_odoo,
            users_by_name,
        )
        if u and u.id == worker.id:
            matched.append(reg)
            seen.add(reg.id)
    return matched


def get_worker_vehicle_day_map(worker, start_date, end_date, end_exclusive=True):
    """
    Días con vehículo para un operario: planificación local ∪ uso Odoo.
    Devuelve {fecha: {label, vehiculo_id, km, source, plan_status, ...}}.

    plan_status (misma regla que el calendario del coche):
      - plan: asignado, sin dato Odoo aún (hoy/futuro)
      - cumplido: asignado + km Odoo (misma persona)
      - conflicto: km sin plan | plan pasado sin km | otro conductor
      - ausencia: asignado en vacaciones/baja
    """
    from app.models import AsignacionVehiculo, LEAVE_STATUS_APROBADA, RegistroOdometro, Vehiculo
    from app.services.leave_service import build_leaves_by_user, leave_covering
    from app.services.vehicle_sync_service import _build_user_indexes, _match_driver_user

    day_map = {}
    hoy = today_local()

    planned = AsignacionVehiculo.query.filter(
        AsignacionVehiculo.user_id == worker.id,
        AsignacionVehiculo.fecha >= start_date,
    )
    if end_exclusive:
        planned = planned.filter(AsignacionVehiculo.fecha < end_date)
    else:
        planned = planned.filter(AsignacionVehiculo.fecha <= end_date)
    planned = planned.all()
    # Efectivas primero; fantasmas no_usada solo si no hay efectiva ese día.
    planned_sorted = sorted(
        planned,
        key=lambda a: 0 if getattr(a, 'estado', 'efectiva') == 'efectiva' else 1,
    )

    veh_ids = {a.vehiculo_id for a in planned}
    odo_regs = []
    try:
        odo_regs = _odometer_regs_for_worker(worker, start_date, end_date, end_exclusive=end_exclusive)
        veh_ids |= {r.vehiculo_id for r in odo_regs}
    except Exception:
        odo_regs = []

    planned_veh_dates = {(a.vehiculo_id, a.fecha) for a in planned}
    odo_on_planned = {}
    if planned_veh_dates:
        p_veh_ids = {vid for vid, _ in planned_veh_dates}
        p_fechas = {f for _, f in planned_veh_dates}
        try:
            for r in RegistroOdometro.query.filter(
                RegistroOdometro.vehiculo_id.in_(p_veh_ids),
                RegistroOdometro.fecha.in_(p_fechas),
            ).all():
                if (r.vehiculo_id, r.fecha) in planned_veh_dates:
                    odo_on_planned[(r.vehiculo_id, r.fecha)] = r
                    veh_ids.add(r.vehiculo_id)
        except Exception:
            odo_on_planned = {}

    vehiculos = {
        v.id: v for v in Vehiculo.query.filter(Vehiculo.id.in_(veh_ids)).all()
    } if veh_ids else {}

    range_end = (end_date - timedelta(days=1)) if end_exclusive and end_date > start_date else end_date
    leaves_idx = build_leaves_by_user([worker.id], start_date, range_end)
    user_leaves = leaves_idx.get(worker.id, [])

    users_by_odoo, users_by_name = _build_user_indexes()

    def _odo_has_usage(odo):
        return bool(
            odo and (
                odo.valor is not None
                or odo.qty_km is not None
                or (odo.odoo_driver_name or '').strip()
                or odo.odoo_driver_partner_id
            )
        )

    for a in planned_sorted:
        is_ghost = getattr(a, 'estado', 'efectiva') == 'no_usada'
        # Si ya hay efectiva ese día, el fantasma no pisa el mapa del operario
        # (vive en el panel del vehículo planificado).
        if is_ghost and a.fecha in day_map:
            continue

        v = vehiculos.get(a.vehiculo_id)
        label = v.label() if v else _tf('Vehículo #{n}', n=a.vehiculo_id)
        odo = odo_on_planned.get((a.vehiculo_id, a.fecha))
        km = None
        if odo:
            if odo.qty_km is not None:
                km = odo.qty_km
            elif odo.valor is not None:
                km = odo.valor

        leave = leave_covering(user_leaves, a.fecha)
        on_leave = bool(leave and leave.estado == LEAVE_STATUS_APROBADA)

        effective_other = None
        mismatch = False
        if _odo_has_usage(odo):
            matched = _match_driver_user(
                odo.odoo_driver_partner_id,
                odo.odoo_driver_name,
                users_by_odoo,
                users_by_name,
            )
            if matched and matched.id != worker.id:
                mismatch = True
                effective_other = f"{matched.name} {matched.lastname}".strip()
            elif not matched and (odo.odoo_driver_name or '').strip():
                mismatch = True
                effective_other = (odo.odoo_driver_name or '').strip()

        if is_ghost:
            plan_status = 'conflicto'
            source = 'planificado'
        elif on_leave:
            plan_status = 'ausencia'
            source = 'planificado'
        elif mismatch:
            plan_status = 'conflicto'
            source = 'planificado'
        elif _odo_has_usage(odo):
            plan_status = 'cumplido'
            source = 'ambos'
        elif a.fecha < hoy:
            # Sin ERP no hay km: el pasado planificado no es un conflicto.
            from flask import g
            tenant = getattr(g, 'current_tenant', None)
            mods = getattr(tenant, 'modulos_activos', None) or {} if tenant else {}
            if mods.get('odoo'):
                plan_status = 'conflicto'
                source = 'planificado'
            else:
                plan_status = 'plan'
                source = 'planificado'
        else:
            plan_status = 'plan'
            source = 'planificado'

        day_map[a.fecha] = {
            'label': label,
            'vehiculo_id': a.vehiculo_id,
            'km': km,
            'source': source,
            'plan_status': plan_status,
            'en_ausencia': on_leave,
            'ausencia_tipo': leave.tipo if on_leave else None,
            'mismatch': mismatch,
            'effective_other': effective_other,
            'conductor': (odo.odoo_driver_name if odo else None) or (v.odoo_driver_name if v else None),
            'notas': (a.notas or '').strip() or None,
            'asig_estado': getattr(a, 'estado', 'efectiva') or 'efectiva',
        }

    for r in odo_regs:
        if r.fecha in day_map and day_map[r.fecha]['vehiculo_id'] == r.vehiculo_id:
            # Completar km/notas si faltan
            if day_map[r.fecha].get('km') is None:
                day_map[r.fecha]['km'] = r.qty_km if r.qty_km is not None else r.valor
            continue
        if r.fecha in day_map:
            # Día ya tiene efectiva distinta: enriquecer tooltip con el uso Odoo
            meta = day_map[r.fecha]
            if not meta.get('notas'):
                v_odo = vehiculos.get(r.vehiculo_id)
                lab = v_odo.label() if v_odo else _tf('Vehículo #{n}', n=r.vehiculo_id)
                meta['notas'] = _tf(
                    'También hay uso Odoo en {veh} este día.',
                    veh=lab,
                )
            continue
        v = vehiculos.get(r.vehiculo_id)
        label = v.label() if v else _tf('Vehículo #{n}', n=r.vehiculo_id)
        km = r.qty_km if r.qty_km is not None else (r.valor if r.valor is not None else None)
        day_map[r.fecha] = {
            'label': label,
            'vehiculo_id': r.vehiculo_id,
            'km': km,
            'source': 'odoo',
            'plan_status': 'conflicto',  # km sin plan propio
            'en_ausencia': False,
            'ausencia_tipo': None,
            'mismatch': False,
            'effective_other': None,
            'conductor': r.odoo_driver_name or (v.odoo_driver_name if v else None),
            'notas': None,
            'asig_estado': None,
        }

    return day_map


def get_worker_vehicle_today(worker):
    """Vehículo del operario en el día actual (plan o Odoo)."""
    today = today_local()
    day_map = get_worker_vehicle_day_map(worker, today, today, end_exclusive=False)
    info = day_map.get(today)
    if not info:
        return None
    from app.models import Vehiculo
    veh = Vehiculo.query.get(info['vehiculo_id']) if info.get('vehiculo_id') else None
    conductor = info.get('conductor')
    propio = f"{worker.name or ''} {worker.lastname or ''}".strip().lower()
    if conductor and conductor.strip().lower() == propio:
        conductor = None  # no repetir el nombre del propio trabajador
    return {
        'fecha': today,
        'vehiculo_id': info['vehiculo_id'],
        'vehiculo_label': info['label'],
        'matricula': veh.matricula if veh else None,
        'modelo': veh.modelo_legible() if veh else None,
        'avisos': veh.avisos_caducidad() if veh else [],
        'km': info.get('km'),
        'conductor': conductor,
        'source': info.get('source'),
    }


def get_worker_vehicle_rows(worker, days=90, offset=0, limit=30):
    """Días con vehículo en un rango; paginable para historial en ficha."""
    try:
        days = int(days or 90)
    except (TypeError, ValueError):
        days = 90
    days = max(1, min(730, days))
    try:
        offset = max(0, int(offset or 0))
    except (TypeError, ValueError):
        offset = 0
    try:
        limit = int(limit or 30)
    except (TypeError, ValueError):
        limit = 30
    limit = max(1, min(50, limit))

    today = today_local()
    start = today - timedelta(days=days - 1)
    day_map = get_worker_vehicle_day_map(worker, start, today, end_exclusive=False)
    all_rows = []
    for fecha in sorted(day_map.keys(), reverse=True):
        info = day_map[fecha]
        all_rows.append({
            'fecha': fecha,
            'vehiculo_id': info['vehiculo_id'],
            'vehiculo_label': info['label'],
            'km': info.get('km'),
            'conductor': info.get('conductor'),
            'source': info.get('source'),
        })
    total = len(all_rows)
    rows = all_rows[offset:offset + limit]
    return {
        'rows': rows,
        'total': total,
        'offset': offset,
        'limit': limit,
        'days': days,
        'has_prev': offset > 0,
        'has_next': offset + limit < total,
    }


def get_obra_vehicle_rows(obra, days=30):
    """Days when operario assigned to obra ALSO has AsignacionVehiculo that day."""
    from app.models import Asignacion, AsignacionVehiculo, RegistroOdometro, Vehiculo, User
    today = today_local()
    start = today - timedelta(days=days - 1)
    obra_asigs = Asignacion.query.filter(
        Asignacion.obra_id == obra.id,
        Asignacion.fecha >= start,
        Asignacion.fecha <= today,
        Asignacion.user_id.isnot(None),
    ).all()
    if not obra_asigs:
        return []
    pairs = {(a.user_id, a.fecha) for a in obra_asigs}
    user_ids = {u for u, _ in pairs}
    fechas = {f for _, f in pairs}
    veh_asigs = AsignacionVehiculo.query.filter(
        AsignacionVehiculo.user_id.in_(user_ids),
        AsignacionVehiculo.fecha.in_(fechas),
    ).all()
    veh_asigs = [a for a in veh_asigs if (a.user_id, a.fecha) in pairs]
    if not veh_asigs:
        return []
    veh_ids = {a.vehiculo_id for a in veh_asigs}
    vehiculos = {v.id: v for v in Vehiculo.query.filter(Vehiculo.id.in_(veh_ids)).all()}
    users = {u.id: u for u in User.query.filter(User.id.in_(user_ids)).all()}
    odo_map = {}
    try:
        for r in RegistroOdometro.query.filter(
            RegistroOdometro.vehiculo_id.in_(veh_ids),
            RegistroOdometro.fecha.in_(fechas),
        ).all():
            odo_map[(r.vehiculo_id, r.fecha)] = r
    except Exception:
        odo_map = {}
    rows = []
    for a in sorted(veh_asigs, key=lambda x: (x.fecha, x.id), reverse=True):
        v = vehiculos.get(a.vehiculo_id)
        u = users.get(a.user_id)
        odo = odo_map.get((a.vehiculo_id, a.fecha))
        km = odo.valor if odo and odo.valor is not None else None
        if km is None and v and v.odoo_odometer_date == a.fecha:
            km = v.odoo_odometer_value
        rows.append({
            'fecha': a.fecha,
            'vehiculo_id': a.vehiculo_id,
            'vehiculo_label': v.label() if v else f'#{a.vehiculo_id}',
            'matricula': (v.matricula or v.nombre) if v else f'#{a.vehiculo_id}',
            'modelo': v.modelo_legible() if v else '',
            'user_id': a.user_id,
            'operario': f'{u.name} {u.lastname}' if u else f'#{a.user_id}',
            'km': km,
        })
    return rows


def agrupar_tramos_vehiculo(rows):
    """
    Junta las filas día a día (vehículo + operario) en tramos «del X al Y».
    Un fin de semana en medio no corta el tramo. Más reciente primero.
    """
    por_par = {}
    for r in rows:
        por_par.setdefault((r['vehiculo_id'], r.get('user_id'), r['operario']), []).append(r)
    tramos = []
    for (vid, uid, operario), lst in por_par.items():
        fechas = sorted({r['fecha'] for r in lst})
        base = lst[0]
        ini = fin = fechas[0]
        n = 1
        for d in fechas[1:]:
            hueco = [fin + timedelta(days=i) for i in range(1, (d - fin).days)]
            if all(x.weekday() >= 5 for x in hueco):
                fin = d
                n += 1
            else:
                tramos.append({'vehiculo_id': vid, 'matricula': base['matricula'], 'modelo': base['modelo'],
                               'user_id': uid, 'operario': operario, 'desde': ini, 'hasta': fin, 'dias': n})
                ini = fin = d
                n = 1
        tramos.append({'vehiculo_id': vid, 'matricula': base['matricula'], 'modelo': base['modelo'],
                       'user_id': uid, 'operario': operario, 'desde': ini, 'hasta': fin, 'dias': n})
    tramos.sort(key=lambda t: (t['hasta'], t['desde']), reverse=True)
    return tramos


def get_vehicle_panel_stats(vehiculo):
    """KPIs for vehicle ficha: planificación local + uso Odoo (odómetros)."""
    from app.models import AsignacionVehiculo, RegistroOdometro, SolicitudVehiculo
    from app.services.vehicle_sync_service import _build_user_indexes, _match_driver_user
    from sqlalchemy import or_

    today = today_local()
    range_30 = today - timedelta(days=29)
    veh_id = vehiculo.id

    def _odo_usage_filter():
        return or_(
            RegistroOdometro.valor.isnot(None),
            RegistroOdometro.odoo_driver_name.isnot(None),
            RegistroOdometro.odoo_driver_partner_id.isnot(None),
        )

    # «En uso hoy» = la asignación efectiva; una «no_usada» es solo rastro.
    planned_hoy = (
        AsignacionVehiculo.query.filter_by(vehiculo_id=veh_id, fecha=today)
        .order_by(db.case((AsignacionVehiculo.estado == 'efectiva', 0), else_=1))
        .first()
    )
    odo_hoy = (
        RegistroOdometro.query
        .filter(
            RegistroOdometro.vehiculo_id == veh_id,
            RegistroOdometro.fecha == today,
            _odo_usage_filter(),
        )
        .first()
    )

    users_by_odoo, users_by_name = _build_user_indexes()
    conductor_hoy = None
    usado_hoy = False
    if planned_hoy and planned_hoy.user:
        conductor_hoy = f'{planned_hoy.user.name} {planned_hoy.user.lastname}'
        usado_hoy = True
    elif odo_hoy:
        usado_hoy = True
        matched = _match_driver_user(
            odo_hoy.odoo_driver_partner_id,
            odo_hoy.odoo_driver_name,
            users_by_odoo,
            users_by_name,
        )
        if matched:
            conductor_hoy = f'{matched.name} {matched.lastname}'
        elif (odo_hoy.odoo_driver_name or '').strip():
            conductor_hoy = _tf('{name} (no está en el programa)', name=odo_hoy.odoo_driver_name.strip())
        else:
            conductor_hoy = 'Uso Odoo (sin conductor)'

    planned_fechas = {
        f for (f,) in db.session.query(AsignacionVehiculo.fecha).filter(
            AsignacionVehiculo.vehiculo_id == veh_id,
            AsignacionVehiculo.fecha >= range_30,
            AsignacionVehiculo.fecha <= today,
        ).all()
    }
    odo_fechas = {
        f for (f,) in db.session.query(RegistroOdometro.fecha).filter(
            RegistroOdometro.vehiculo_id == veh_id,
            RegistroOdometro.fecha >= range_30,
            RegistroOdometro.fecha <= today,
            _odo_usage_filter(),
        ).all()
    }
    dias_30 = len(planned_fechas | odo_fechas)

    # Conductores distintos: users de planificación + matches Odoo + nombres externos
    conductor_keys = set()
    for a in AsignacionVehiculo.query.filter(
        AsignacionVehiculo.vehiculo_id == veh_id,
        AsignacionVehiculo.fecha >= range_30,
        AsignacionVehiculo.fecha <= today,
    ).all():
        if a.user_id:
            conductor_keys.add(f'u:{a.user_id}')

    for r in RegistroOdometro.query.filter(
        RegistroOdometro.vehiculo_id == veh_id,
        RegistroOdometro.fecha >= range_30,
        RegistroOdometro.fecha <= today,
        _odo_usage_filter(),
    ).all():
        matched = _match_driver_user(
            r.odoo_driver_partner_id, r.odoo_driver_name, users_by_odoo, users_by_name
        )
        if matched:
            conductor_keys.add(f'u:{matched.id}')
        elif (r.odoo_driver_name or '').strip():
            conductor_keys.add(f'n:{(r.odoo_driver_name or "").strip().lower()}')
        elif r.odoo_driver_partner_id is not None:
            conductor_keys.add(f'p:{r.odoo_driver_partner_id}')
    conductores_unicos = len(conductor_keys)

    solicitudes_abiertas = SolicitudVehiculo.query.filter(
        SolicitudVehiculo.vehiculo_id == veh_id,
        SolicitudVehiculo.estado.in_(OPEN_SOLICITUD),
    ).count()

    chart_start = today - timedelta(days=13)
    usage_dates = set()
    for (f,) in db.session.query(AsignacionVehiculo.fecha).filter(
        AsignacionVehiculo.vehiculo_id == veh_id,
        AsignacionVehiculo.fecha >= chart_start,
        AsignacionVehiculo.fecha <= today,
    ).all():
        usage_dates.add(f)
    for (f,) in db.session.query(RegistroOdometro.fecha).filter(
        RegistroOdometro.vehiculo_id == veh_id,
        RegistroOdometro.fecha >= chart_start,
        RegistroOdometro.fecha <= today,
        _odo_usage_filter(),
    ).all():
        usage_dates.add(f)
    chart_14d = [
        1 if (chart_start + timedelta(days=i)) in usage_dates else 0
        for i in range(14)
    ]

    km_txt = '—'
    if vehiculo.odoo_odometer_value is not None:
        km_txt = f'{int(vehiculo.odoo_odometer_value):,}'.replace(',', '.')
        if vehiculo.odoo_odometer_date:
            km_txt = f'{km_txt} ({vehiculo.odoo_odometer_date.strftime("%d/%m")})'

    stats = [
        {
            'key': 'hoy',
            'label': 'En uso hoy',
            'value': 1 if usado_hoy else 0,
            'sub': conductor_hoy or 'Libre hoy',
            'icon': 'fa-calendar-day',
            'tone': 'green' if usado_hoy else 'slate',
        },
        {
            'key': 'dias_30',
            'label': 'Días en uso (30d)',
            'value': dias_30,
            'sub': 'Planificado + Odoo',
            'icon': 'fa-calendar-check',
            'tone': 'slate',
        },
        {
            'key': 'conductores',
            'label': 'Conductores (30d)',
            'value': conductores_unicos,
            'sub': 'Personas distintas',
            'icon': 'fa-users',
            'tone': 'blue',
        },
        {
            'key': 'odometro',
            'label': 'Odómetro Odoo',
            'value': km_txt,
            'sub': vehiculo.odoo_driver_name or 'Sin conductor Odoo',
            'icon': 'fa-tachometer-alt',
            'tone': 'slate',
        },
        {
            'key': 'solicitudes',
            'label': 'Solicitudes abiertas',
            'value': solicitudes_abiertas,
            'sub': 'Pendientes / en proceso',
            'icon': 'fa-clipboard-list',
            'tone': 'amber' if solicitudes_abiertas else 'slate',
            'href': url_for('admin.solicitudes_list', seccion='vehiculos') if solicitudes_abiertas else None,
        },
    ]

    return {
        'stats': _stats_sin_buzon(stats),
        'chart_14d': chart_14d,
        'chart_14d_max': max(chart_14d) if chart_14d else 1,
    }


def get_vehicle_history_rows(vehiculo, days=30):
    """Últimos N días: planificación local + uso Odoo (odómetro), unidos por fecha."""
    from app.models import AsignacionVehiculo, Asignacion, RegistroOdometro, User, Obra
    from app.services.vehicle_sync_service import _build_user_indexes, _match_driver_user

    try:
        days = int(days or 30)
    except (TypeError, ValueError):
        days = 30
    days = max(1, min(730, days))

    today = today_local()
    start = today - timedelta(days=days - 1)
    veh_id = vehiculo.id

    asignaciones = (
        AsignacionVehiculo.query
        .filter(
            AsignacionVehiculo.vehiculo_id == veh_id,
            AsignacionVehiculo.fecha >= start,
            AsignacionVehiculo.fecha <= today,
        )
        .all()
    )
    planned_by_date = {a.fecha: a for a in asignaciones}

    odo_regs = RegistroOdometro.query.filter(
        RegistroOdometro.vehiculo_id == veh_id,
        RegistroOdometro.fecha >= start,
        RegistroOdometro.fecha <= today,
    ).all()
    odo_by_date = {
        r.fecha: r for r in odo_regs
        if r.valor is not None or (r.odoo_driver_name or '').strip() or r.odoo_driver_partner_id
    }

    if not planned_by_date and not odo_by_date:
        return []

    users_by_odoo, users_by_name = _build_user_indexes()
    user_ids = {a.user_id for a in asignaciones if a.user_id}
    for r in odo_regs:
        matched = _match_driver_user(
            r.odoo_driver_partner_id, r.odoo_driver_name, users_by_odoo, users_by_name
        )
        if matched:
            user_ids.add(matched.id)
    users = {u.id: u for u in User.query.filter(User.id.in_(user_ids)).all()} if user_ids else {}

    fechas = set(planned_by_date.keys()) | set(odo_by_date.keys())
    obra_map = {}
    if user_ids and fechas:
        for a in Asignacion.query.filter(
            Asignacion.user_id.in_(user_ids),
            Asignacion.fecha.in_(fechas),
        ).all():
            key = (a.user_id, a.fecha)
            if key not in obra_map:
                obra_map[key] = a

    obra_ids = {a.obra_id for a in obra_map.values() if a.obra_id}
    # Obra real del viaje (Odoo): prioridad sobre la planificada del conductor.
    for _odo in odo_by_date.values():
        for _oid in (getattr(_odo, 'obra_destino_id', None), getattr(_odo, 'obra_origen_id', None)):
            if _oid:
                obra_ids.add(_oid)
    obras = {o.id: o for o in Obra.query.filter(Obra.id.in_(obra_ids)).all()} if obra_ids else {}

    rows = []
    for fecha in sorted(fechas, reverse=True):
        a = planned_by_date.get(fecha)
        odo = odo_by_date.get(fecha)

        planned_user = users.get(a.user_id) if a else None
        matched = None
        if odo:
            matched = _match_driver_user(
                odo.odoo_driver_partner_id, odo.odoo_driver_name, users_by_odoo, users_by_name
            )

        display_user = planned_user or matched
        user_id = display_user.id if display_user else (a.user_id if a else None)

        if planned_user:
            operario = f'{planned_user.name} {planned_user.lastname}'
            origen = 'planificado'
        elif matched:
            operario = f'{matched.name} {matched.lastname}'
            origen = 'odoo'
        elif odo and (odo.odoo_driver_name or '').strip():
            operario = _tf('{name} (no está en el programa)', name=odo.odoo_driver_name.strip())
            origen = 'odoo_externo'
        elif odo:
            operario = _('Uso Odoo (sin conductor)')
            origen = 'odoo'
        else:
            operario = f'#{a.user_id}' if a else '—'
            origen = 'planificado'

        obra_asig = obra_map.get((user_id, fecha)) if user_id else None
        obra = obras.get(obra_asig.obra_id) if obra_asig and obra_asig.obra_id else None
        obra_viaje = None
        if odo is not None:
            _dest = getattr(odo, 'obra_destino_id', None) or getattr(odo, 'obra_origen_id', None)
            obra_viaje = obras.get(_dest) if _dest else None
        obra_de_viaje = obra_viaje is not None
        if obra_viaje is not None:
            obra = obra_viaje
        km = odo.valor if odo and odo.valor is not None else None
        if km is None and vehiculo.odoo_odometer_date == fecha:
            km = vehiculo.odoo_odometer_value
        driver = (odo.odoo_driver_name if odo else None) or None
        if not driver and vehiculo.odoo_odometer_date == fecha:
            driver = vehiculo.odoo_driver_name

        rows.append({
            'fecha': fecha,
            'user_id': user_id,
            'operario': operario,
            'origen': origen,
            'obra_id': obra.id if obra else None,
            'obra_label': (
                f'{obra.codigo} - {obra.nombre}' if obra and obra.codigo
                else (obra.nombre if obra else None)
            ),
            'km': km,
            'conductor': driver,
            'obra_de_viaje': obra_de_viaje,
            'nota_viaje': getattr(odo, 'nota_viaje', None) if odo else None,
        })
    return rows


def get_obra_panel_stats(obra):
    today = today_local()
    month_start, month_end = _month_bounds(today)
    chart_start = today - timedelta(days=13)
    range_30 = today - timedelta(days=29)
    obra_id = obra.id

    q_hoy = Asignacion.query.filter(Asignacion.obra_id == obra_id, Asignacion.fecha == today)
    operarios_hoy = q_hoy.with_entities(func.count(distinct(Asignacion.user_id))).scalar() or 0
    # Mismo criterio que el tablero: planificados + los que «siguen» (inercia).
    operarios_sigue = 0
    try:
        from app.services.inercia_service import presencias_en_fecha
        _pres = [p for p in presencias_en_fecha(today) if p['obra_id'] == obra_id]
        _total = len({p['user_id'] for p in _pres})
        operarios_sigue = max(0, _total - operarios_hoy)
        operarios_hoy = max(operarios_hoy, _total)
    except Exception:
        pass
    empresas_hoy = (
        q_hoy.filter(Asignacion.company_id.isnot(None))
        .with_entities(func.count(distinct(Asignacion.company_id)))
        .scalar() or 0
    )

    dias_mes = (
        Asignacion.query.filter(
            Asignacion.obra_id == obra_id,
            Asignacion.fecha >= month_start,
            Asignacion.fecha <= month_end,
        ).count()
    )

    operarios_unicos_mes = (
        db.session.query(func.count(distinct(Asignacion.user_id)))
        .filter(
            Asignacion.obra_id == obra_id,
            Asignacion.fecha >= month_start,
            Asignacion.fecha <= month_end,
        )
        .scalar() or 0
    )

    proximos_7 = (
        Asignacion.query.filter(
            Asignacion.obra_id == obra_id,
            Asignacion.fecha > today,
            Asignacion.fecha <= today + timedelta(days=7),
        ).count()
    )

    solicitudes_abiertas = Solicitud.query.filter(
        Solicitud.obra_id == obra_id,
        Solicitud.estado.in_(OPEN_SOLICITUD),
    ).all()
    plazas_pendientes = sum(
        max(0, (s.cantidad_solicitada or 0) - (s.cantidad_cubierta or 0))
        for s in solicitudes_abiertas
        if s.tipo == 'generica'
    )

    fichajes_hoy = RegistroFichaje.query.filter(
        RegistroFichaje.fecha == today,
        or_(
            RegistroFichaje.obra_planificada_id == obra_id,
            RegistroFichaje.obra_real_id == obra_id,
        ),
    ).all()
    fichajes_ok = sum(1 for f in fichajes_hoy if f.estado in FICHAJE_OK)
    fichajes_alertas = sum(1 for f in fichajes_hoy if f.estado in FICHAJE_INCIDENTES)

    asig_rows = (
        db.session.query(Asignacion.fecha, func.count(Asignacion.id))
        .filter(
            Asignacion.obra_id == obra_id,
            Asignacion.fecha >= chart_start,
            Asignacion.fecha <= today,
        )
        .group_by(Asignacion.fecha)
        .all()
    )
    asig_map = {f: c for f, c in asig_rows}
    chart_14d = [asig_map.get(chart_start + timedelta(days=i), 0) for i in range(14)]

    dias_restantes = None
    if obra.fecha_fin and obra.fecha_fin >= today:
        dias_restantes = (obra.fecha_fin - today).days
    elif obra.fecha_fin and obra.fecha_fin < today:
        dias_restantes = -(today - obra.fecha_fin).days

    stats = [
        {
            'key': 'operarios_hoy',
            'label': 'Operarios hoy',
            'value': operarios_hoy,
            'sub': (
                f'Asignados a esta obra · {operarios_sigue} siguen'
                if operarios_sigue else 'Asignados a esta obra'
            ),
            'icon': 'fa-users',
            'tone': 'green',
            'progress': None,
        },
        {
            'key': 'empresas_hoy',
            'label': 'Empresas hoy',
            'value': empresas_hoy,
            'sub': 'Subcontratas activas',
            'icon': 'fa-briefcase',
            'tone': 'blue',
        },
        {
            'key': 'solicitudes',
            'label': 'Solicitudes abiertas',
            'value': len(solicitudes_abiertas),
            'sub': _tf('{n} plazas pendientes', n=plazas_pendientes) if plazas_pendientes else 'Sin plazas genéricas',
            'icon': 'fa-clipboard-list',
            'tone': 'amber' if solicitudes_abiertas else 'slate',
            'href': url_for('admin.solicitudes_list', obra_id=obra_id) if solicitudes_abiertas else None,
        },
        {
            'key': 'dias_mes',
            'label': 'Días-persona mes',
            'value': dias_mes,
            'sub': _tf('{n} operarios distintos', n=operarios_unicos_mes),
            'icon': 'fa-calendar-check',
            'tone': 'slate',
        },
        {
            'key': 'proximos_7',
            'label': 'Próx. 7 días',
            'value': proximos_7,
            # Quien «sigue» no tiene asignaciones futuras explícitas: decirlo para
            # que «0» no parezca que la obra se queda vacía.
            'sub': (
                f'Asignaciones planificadas · {operarios_sigue} siguen en la obra'
                if operarios_sigue else 'Asignaciones planificadas'
            ),
            'icon': 'fa-forward',
            'tone': 'slate',
        },
        {
            'key': 'fichajes',
            'label': 'Fichajes hoy',
            'value': f'{fichajes_ok}/{len(fichajes_hoy)}' if fichajes_hoy else '—',
            'sub': (
                _tf('{n} incidencias', n=fichajes_alertas) if fichajes_alertas
                else ('Sin registros' if not fichajes_hoy else 'Sin incidencias')
            ),
            'icon': 'fa-fingerprint',
            'tone': 'red' if fichajes_alertas else ('green' if fichajes_hoy else 'slate'),
        },
    ]

    if dias_restantes is not None:
        stats.append({
            'key': 'plazo',
            'label': 'Plazo obra',
            'value': abs(dias_restantes),
            'sub': 'días restantes' if dias_restantes >= 0 else 'días desde cierre',
            'icon': 'fa-hourglass-half',
            'tone': 'amber' if 0 <= dias_restantes <= 14 else ('red' if dias_restantes < 0 else 'slate'),
        })

    return {
        'stats': _stats_sin_buzon(stats),
        'chart_14d': chart_14d,
        'chart_14d_max': max(chart_14d) if chart_14d else 1,
        'operarios_hoy': operarios_hoy,
        'ocupacion_pct': None,
    }


def _obra_activa_para_jefe(obra, today):
    estado = (obra.estado or '').strip().lower()
    if estado in ('finalizada', 'cerrada', 'cancelada'):
        return False
    if obra.fecha_fin and obra.fecha_fin < today:
        return False
    return True


def get_jefe_panel_stats(worker):
    """Indicadores de un jefe de obra: carga de sus obras, no su ficha de operario."""
    today = today_local()
    chart_start = today - timedelta(days=13)
    range_30 = today - timedelta(days=29)

    obras = Obra.query.filter(
        Obra.jefe_obra_id == worker.id,
        Obra.is_deleted.is_(False),
    ).all()
    obra_ids = [o.id for o in obras]
    activas = [o for o in obras if _obra_activa_para_jefe(o, today)]
    activas_ids = [o.id for o in activas]

    personas_hoy = 0
    obras_con_gente_hoy = 0
    equipo_30 = 0
    solicitudes_abiertas = 0
    chart_14d = [0] * 14

    if obra_ids:
        from app.services.inercia_service import presencias_en_fecha
        presencias = [
            p for p in presencias_en_fecha(today)
            if p['obra_id'] in set(obra_ids)
        ]
        personas_hoy = len({p['user_id'] for p in presencias})
        if activas_ids:
            activas_set = set(activas_ids)
            obras_con_gente_hoy = len({
                p['obra_id'] for p in presencias if p['obra_id'] in activas_set
            })
        q = Asignacion.query.filter(Asignacion.obra_id.in_(obra_ids))
        equipo_30 = (
            q.filter(Asignacion.fecha >= range_30, Asignacion.fecha <= today)
            .with_entities(func.count(distinct(Asignacion.user_id)))
            .scalar() or 0
        )
        chart_rows = (
            db.session.query(Asignacion.fecha, func.count(distinct(Asignacion.user_id)))
            .filter(
                Asignacion.obra_id.in_(obra_ids),
                Asignacion.fecha >= chart_start,
                Asignacion.fecha <= today,
            )
            .group_by(Asignacion.fecha)
            .all()
        )
        chart_map = {f: c for f, c in chart_rows}
        chart_14d = [chart_map.get(chart_start + timedelta(days=i), 0) for i in range(14)]
        solicitudes_abiertas = Solicitud.query.filter(
            Solicitud.obra_id.in_(obra_ids),
            Solicitud.estado.in_(OPEN_SOLICITUD),
        ).count()

    huecos_hoy = max(0, len(activas_ids) - obras_con_gente_hoy)
    pico = max(chart_14d) if chart_14d else 0
    media = round(sum(chart_14d) / 14, 1) if any(chart_14d) else 0
    planificador_url = None
    try:
        planificador_url = url_for('admin.planificador_jo', jefe_id=worker.id)
    except Exception:
        planificador_url = None

    stats = [
        {
            'key': 'obras_cargo',
            'label': 'Obras a cargo',
            'value': len(activas),
            'sub': _tf('{n} en total', n=len(obras)) if len(obras) != len(activas) else 'Activas ahora',
            'icon': 'fa-hard-hat',
            'tone': 'blue' if activas else 'slate',
            'href': planificador_url,
        },
        {
            'key': 'obras_hoy',
            'label': 'Obras en marcha hoy',
            'value': f'{obras_con_gente_hoy}/{len(activas) or 0}',
            'sub': _tf('{n} sin personal hoy', n=huecos_hoy) if huecos_hoy else 'Todas con gente',
            'icon': 'fa-layer-group',
            'tone': 'amber' if huecos_hoy else ('green' if obras_con_gente_hoy else 'slate'),
        },
        {
            'key': 'personas_hoy',
            'label': 'Personas hoy',
            'value': personas_hoy,
            'sub': _tf('Media 14 días: {n}', n=media) if media else 'Nadie en campo',
            'icon': 'fa-users',
            'tone': 'green' if personas_hoy else 'slate',
        },
        {
            'key': 'equipo_30',
            'label': 'Equipo (30 días)',
            'value': equipo_30,
            'sub': _tf('Pico: {n} personas/día', n=pico) if pico else 'Sin movimiento reciente',
            'icon': 'fa-user-friends',
            'tone': 'blue' if equipo_30 else 'slate',
        },
        {
            'key': 'solicitudes',
            'label': 'Solicitudes',
            'value': solicitudes_abiertas,
            'sub': 'Pendientes en sus obras',
            'icon': 'fa-clipboard-list',
            'tone': 'amber' if solicitudes_abiertas else 'slate',
        },
    ]

    return {
        'stats': _stats_sin_buzon(stats),
        'chart_14d': chart_14d,
        'chart_14d_max': max(chart_14d) if chart_14d else 1,
        'chart_caption': 'Personas en sus obras (14 días)',
    }


def get_worker_panel_stats(worker):
    if getattr(worker, 'role', None) == ROLE_JEFE:
        return get_jefe_panel_stats(worker)
    today = today_local()
    month_start, month_end = _month_bounds(today)
    range_30 = today - timedelta(days=29)
    user_id = worker.id

    dias_mes = Asignacion.query.filter(
        Asignacion.user_id == user_id,
        Asignacion.fecha >= month_start,
        Asignacion.fecha <= month_end,
    ).count()

    obras_distintas_30 = (
        db.session.query(func.count(distinct(Asignacion.obra_id)))
        .filter(
            Asignacion.user_id == user_id,
            Asignacion.fecha >= range_30,
            Asignacion.fecha <= today,
        )
        .scalar() or 0
    )

    multi_obra_rows = len(
        db.session.query(Asignacion.fecha)
        .filter(
            Asignacion.user_id == user_id,
            Asignacion.fecha >= range_30,
            Asignacion.fecha <= today,
        )
        .group_by(Asignacion.fecha)
        .having(func.count(distinct(Asignacion.obra_id)) > 1)
        .all()
    )

    proxima = (
        Asignacion.query.filter(Asignacion.user_id == user_id, Asignacion.fecha > today)
        .order_by(Asignacion.fecha.asc())
        .first()
    )

    asignado_hoy = Asignacion.query.filter(
        Asignacion.user_id == user_id, Asignacion.fecha == today
    ).count()

    solicitudes_abiertas = Solicitud.query.filter(
        Solicitud.empleado_id == user_id,
        Solicitud.estado.in_(OPEN_SOLICITUD),
    ).count()

    from flask_login import current_user
    from app.services.rating_service import apply_valoraciones_author_filter, reputation_for_viewer

    ratings_q = Rating.query.filter(
        Rating.user_id == user_id,
        Rating.is_active.is_(True),
        or_(Rating.actitud.isnot(None), Rating.conocimiento.isnot(None)),
    )
    ratings_count = apply_valoraciones_author_filter(ratings_q, current_user).count()
    rep_score, _rep_n = reputation_for_viewer(worker, current_user)

    fichajes_30 = RegistroFichaje.query.filter(
        RegistroFichaje.user_id == user_id,
        RegistroFichaje.fecha >= range_30,
        RegistroFichaje.fecha <= today,
    ).all()
    fichajes_ok = sum(1 for f in fichajes_30 if f.estado in FICHAJE_OK)
    fichajes_alertas = sum(1 for f in fichajes_30 if f.estado in FICHAJE_INCIDENTES)
    fichaje_total = len(fichajes_30)
    fichaje_pct = round(fichajes_ok / fichaje_total * 100) if fichaje_total else None

    chart_start = today - timedelta(days=13)
    asig_rows = (
        db.session.query(Asignacion.fecha, func.count(Asignacion.obra_id))
        .filter(
            Asignacion.user_id == user_id,
            Asignacion.fecha >= chart_start,
            Asignacion.fecha <= today + timedelta(days=13),
        )
        .group_by(Asignacion.fecha)
        .all()
    )
    asig_map = {f: c for f, c in asig_rows}
    chart_14d = [asig_map.get(chart_start + timedelta(days=i), 0) for i in range(14)]

    stats = [
        {
            'key': 'hoy',
            'label': 'Asignado hoy',
            'value': asignado_hoy,
            'sub': _tf('{n} obra(s)', n=asignado_hoy) if asignado_hoy else 'Libre hoy',
            'icon': 'fa-calendar-day',
            'tone': 'green' if asignado_hoy else 'slate',
        },
        {
            'key': 'dias_mes',
            'label': 'Días asignados mes',
            'value': dias_mes,
            'sub': 'En calendario actual',
            'icon': 'fa-calendar-alt',
            'tone': 'slate',
        },
        {
            'key': 'obras_30',
            'label': 'Obras (30 días)',
            'value': obras_distintas_30,
            'sub': _tf('{n} días multi-obra', n=multi_obra_rows) if multi_obra_rows else 'Sin pluriempleo',
            'icon': 'fa-building',
            'tone': 'amber' if multi_obra_rows else 'blue',
        },
        {
            'key': 'fichajes',
            'label': 'Fichajes 30 días',
            'value': f'{fichaje_pct}%' if fichaje_pct is not None else '—',
            'sub': _tf('{n} incidencias', n=fichajes_alertas) if fichajes_alertas else ('Sin datos' if not fichaje_total else 'Correctos'),
            'icon': 'fa-fingerprint',
            'tone': 'red' if fichajes_alertas else ('green' if fichaje_pct and fichaje_pct >= 90 else 'slate'),
            'progress': fichaje_pct,
        },
    ]

    from app.services.tenant_modules import has_valoraciones
    from app.services.permission_service import user_can
    from app.services.rating_service import reputation_tone
    if has_valoraciones() and user_can(current_user, 'valoraciones', 'r'):
        stats.append({
            'key': 'reputacion',
            'label': 'Reputación',
            'value': rep_score,
            'sub': _tf('{n} valoraciones activas', n=ratings_count),
            'icon': 'fa-star',
            'tone': reputation_tone(rep_score if ratings_count else None),
        })

    stats.append({
        'key': 'solicitudes',
        'label': 'Solicitudes',
        'value': solicitudes_abiertas,
        'sub': 'Abiertas vinculadas',
        'icon': 'fa-clipboard-list',
        'tone': 'amber' if solicitudes_abiertas else 'slate',
    })

    if proxima:
        stats.append({
            'key': 'proxima',
            'label': 'Próxima asignación',
            'value': proxima.fecha.strftime('%d/%m'),
            'sub': proxima.obra.nombre if proxima.obra else 'Obra',
            'icon': 'fa-arrow-right',
            'tone': 'blue',
        })

    return {
        'stats': _stats_sin_buzon(stats),
        'chart_14d': chart_14d,
        'chart_14d_max': max(chart_14d) if chart_14d else 1,
    }


def get_company_panel_stats(company):
    today = today_local()
    month_start, month_end = _month_bounds(today)
    range_30 = today - timedelta(days=29)
    company_id = company.id

    workers_total = User.query.filter_by(
        company_id=company_id, role=ROLE_OPERARIO, is_deleted=False
    ).count()
    workers_active = User.query.filter_by(
        company_id=company_id, role=ROLE_OPERARIO, is_deleted=False, active=True
    ).count()

    q_emp = _asignaciones_empresa_q(company_id)

    planificados_hoy = (
        q_emp.filter(Asignacion.fecha == today)
        .with_entities(func.count(distinct(Asignacion.user_id)))
        .scalar() or 0
    )

    intervenciones_30 = q_emp.filter(
        Asignacion.fecha >= range_30,
        Asignacion.fecha <= today,
    ).count()

    obras_30 = (
        q_emp.filter(Asignacion.fecha >= range_30, Asignacion.fecha <= today)
        .with_entities(func.count(distinct(Asignacion.obra_id)))
        .scalar() or 0
    )

    dias_mes = q_emp.filter(
        Asignacion.fecha >= month_start,
        Asignacion.fecha <= month_end,
    ).count()

    worker_ids = [
        uid for (uid,) in User.query.filter_by(
            company_id=company_id, role=ROLE_OPERARIO, is_deleted=False
        ).with_entities(User.id).all()
    ]

    avg_rating = None
    ratings_count = 0
    from app.services.tenant_modules import has_valoraciones
    from app.services.permission_service import user_can
    from app.services.rating_service import apply_valoraciones_author_filter
    from flask_login import current_user
    show_ratings = has_valoraciones() and user_can(current_user, 'valoraciones', 'r')
    if show_ratings and worker_ids:
        q = (
            db.session.query(func.avg(Rating.score), func.count(Rating.id))
            .filter(
                Rating.user_id.in_(worker_ids),
                Rating.is_active.is_(True),
                or_(Rating.actitud.isnot(None), Rating.conocimiento.isnot(None)),
            )
        )
        q = apply_valoraciones_author_filter(q, current_user)
        row = q.first()
        if row and row[1]:
            avg_rating = round(float(row[0]), 1)
            ratings_count = row[1]

    solicitudes_abiertas = (
        Solicitud.query
        .outerjoin(User, Solicitud.empleado_id == User.id)
        .filter(
            Solicitud.estado.in_(OPEN_SOLICITUD),
            or_(
                Solicitud.perfil_empresa_id == company_id,
                User.company_id == company_id,
            ),
        )
        .count()
    )

    fichajes_alertas = 0
    if worker_ids:
        fichajes_alertas = RegistroFichaje.query.filter(
            RegistroFichaje.user_id.in_(worker_ids),
            RegistroFichaje.fecha >= range_30,
            RegistroFichaje.fecha <= today,
            RegistroFichaje.estado.in_(FICHAJE_INCIDENTES),
        ).count()

    ocupacion_pct = round(planificados_hoy / workers_active * 100) if workers_active else None

    chart_start = today - timedelta(days=13)
    asig_rows = (
        q_emp.filter(Asignacion.fecha >= chart_start, Asignacion.fecha <= today)
        .with_entities(Asignacion.fecha, func.count(Asignacion.id))
        .group_by(Asignacion.fecha)
        .all()
    )
    asig_map = {f: c for f, c in asig_rows}
    chart_14d = [asig_map.get(chart_start + timedelta(days=i), 0) for i in range(14)]

    personal_url = url_for('admin.personal', company_id=company_id) + ('#internos' if company.is_internal else '#operarios')

    stats = [
        {
            'key': 'plantilla',
            'label': 'Plantilla',
            'value': workers_total,
            'sub': _tf('{n} activos', n=workers_active),
            'icon': 'fa-users',
            'tone': 'green',
            'href': personal_url,
        },
        {
            'key': 'hoy',
            'label': 'En obra hoy',
            'value': planificados_hoy,
            'sub': _tf('{pct}% de activos', pct=ocupacion_pct) if ocupacion_pct is not None else 'Sin activos',
            'icon': 'fa-hard-hat',
            'tone': 'green',
            'progress': ocupacion_pct,
        },
        {
            'key': 'obras',
            'label': 'Obras (30 días)',
            'value': obras_30,
            'sub': 'Con personal asignado',
            'icon': 'fa-building',
            'tone': 'blue',
        },
        {
            'key': 'intervenciones',
            'label': 'Intervenciones 30d',
            'value': intervenciones_30,
            'sub': _tf('{n} días-persona este mes', n=dias_mes),
            'icon': 'fa-calendar-check',
            'tone': 'slate',
        },
    ]
    if show_ratings:
        from app.services.rating_service import reputation_tone
        stats.append({
            'key': 'valoracion',
            'label': 'Valoración media',
            'value': avg_rating if avg_rating is not None else '—',
            'sub': _tf('{n} valoraciones', n=ratings_count) if ratings_count else 'Sin valoraciones',
            'icon': 'fa-star',
            'tone': reputation_tone(avg_rating),
            'href': personal_url if ratings_count else None,
        })
    stats.extend([
        {
            'key': 'solicitudes',
            'label': 'Solicitudes',
            'value': solicitudes_abiertas,
            'sub': 'Abiertas de la empresa',
            'icon': 'fa-clipboard-list',
            'tone': 'amber' if solicitudes_abiertas else 'slate',
        },
        {
            'key': 'fichajes',
            'label': 'Incidencias fichaje',
            'value': fichajes_alertas,
            'sub': 'Últimos 30 días',
            'icon': 'fa-exclamation-triangle',
            'tone': 'red' if fichajes_alertas else 'green',
        },
    ])

    return {
        'stats': _stats_sin_buzon(stats),
        'chart_14d': chart_14d,
        'chart_14d_max': max(chart_14d) if chart_14d else 1,
        'avg_rating': avg_rating,
        'ratings_count': ratings_count,
    }
