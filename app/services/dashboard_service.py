# app/services/dashboard_service.py

from datetime import date, datetime, timedelta
import calendar
from sqlalchemy import func, or_
from sqlalchemy.orm import joinedload
from flask import url_for

from app import db
# IMPORTANTE: Añadido RegistroFichaje a los imports
from app.models import Obra, User, Asignacion, Solicitud, Company, ROLE_JEFE, ROLE_OPERARIO, ROLE_ADMIN, ROLE_LABORAL, ROLE_RRHH, UserObraConfig, RegistroFichaje
from app.services.oficina_obra_service import es_obra_oficina
from app.utils.timezone_utils import today_local

def parse_date(date_str):
    """Utilidad interna para parsear fechas de forma segura"""
    if not date_str:
        return date.today()
    try:
        if isinstance(date_str, (date, datetime)):
            return date_str if isinstance(date_str, date) else date_str.date()
        return datetime.strptime(date_str, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return date.today()

_DIAS_CORTOS = ('Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb', 'Dom')


def _dia_semana_corto(d):
    """Abreviatura del día en el idioma del usuario (strftime('%a') sale en inglés)."""
    from app.services.i18n_service import translate
    return translate(_DIAS_CORTOS[d.weekday()])


def get_dashboard_data(user, date_arg, view_param='mis'):
    """
    Función MAESTRA unificada.
    """
    
    # 1. Gestión de Fechas
    selected_date = parse_date(date_arg)
    year = selected_date.year
    month = selected_date.month
    
    if month == 1:
        prev_date = date(year - 1, 12, 1)
    else:
        prev_date = date(year, month - 1, 1)
        
    if month == 12:
        next_date = date(year + 1, 1, 1)
    else:
        next_date = date(year, month + 1, 1)

    from app.services.i18n_service import month_name as i18n_month_name
    month_name = i18n_month_name(month)

    # 2. Query de Obras (siempre vía alcance del tablero; sin atajo por rol)
    query = Obra.query.options(
        joinedload(Obra.jefe_obra),
        joinedload(Obra.encargado)
    ).filter(
        Obra.is_deleted.is_(False),
        Obra.estado.in_(['En Curso', 'En Garantía'])
    )

    from app.services.panel_scope_service import (
        PANEL_TABLERO,
        apply_obra_scope_filter,
        user_panel_mode,
    )
    mode = user_panel_mode(user, PANEL_TABLERO)
    if mode == 'none':
        query = query.filter(Obra.id.is_(None))
    elif mode == 'custody':
        query = apply_obra_scope_filter(query, user, PANEL_TABLERO)
    elif view_param == 'mis':
        # Alcance «todos» pero eligió vista «mis»: solo si es jefe de alguna.
        query = query.filter(Obra.jefe_obra_id == user.id)
    # mode office + view todas → sin filtro extra
 
    # Obtenemos la lista inicial
    obras = query.order_by(Obra.fecha_inicio.desc()).all()

    # Solo obras vigentes en la fecha del tablero:
    # si fecha_fin ya pasó (o aún no ha empezado), no aparecen — evita planificar en obras acabadas.
    obras = [
        o for o in obras
        if (not o.fecha_inicio or o.fecha_inicio <= selected_date)
        and (not o.fecha_fin or o.fecha_fin >= selected_date)
    ]

    # --- 3. PRE-CARGA Y ORDENACIÓN (LÓGICA NUEVA) ---
    obra_ids = [o.id for o in obras]
    mapa_asig = {oid: [] for oid in obra_ids}

    # Precargar fichajes del día si el usuario puede ver auditoría (pelotitas).
    from app.services.fichaje_operario_service import usuario_ve_estado_fichaje
    ve_estado_fichaje = usuario_ve_estado_fichaje(user)
    fichajes_dict = {}
    if ve_estado_fichaje:
        from collections import defaultdict
        from app.services.fichaje_estado_service import estado_fichaje_agregado

        por_usuario = defaultdict(list)
        for f in RegistroFichaje.query.filter_by(fecha=selected_date).all():
            por_usuario[f.user_id].append(f.estado)
        fichajes_dict = {
            uid: estado_fichaje_agregado(estados)
            for uid, estados in por_usuario.items()
        }

    if obra_ids:
        # Buscamos asignaciones HOY para saber cuántos hay en cada obra
        asig_hoy = Asignacion.query.filter(
            Asignacion.obra_id.in_(obra_ids), 
            Asignacion.fecha == selected_date
        ).all()
        
        users_by_id = {}
        for a in asig_hoy:
            if a.obra_id in mapa_asig:
                u = users_by_id.get(a.user_id) or User.query.get(a.user_id)
                if u:
                    users_by_id[u.id] = u
                    u.temp_es_inercia = False
                    u.temp_estado_fichaje = (
                        fichajes_dict.get(u.id, 'Sin_Registro')
                        if ve_estado_fichaje
                        else None
                    )
                    mapa_asig[a.obra_id].append(u)

        from app.services.inercia_service import celdas_inercia
        hechos_ids = set(users_by_id.keys())
        for (uid, _dia), oid in celdas_inercia(None, selected_date, selected_date).items():
            if oid not in mapa_asig or uid in hechos_ids:
                continue
            u = users_by_id.get(uid) or User.query.get(uid)
            if not u or not u.active or u.is_deleted:
                continue
            users_by_id[uid] = u
            u.temp_es_inercia = True
            u.temp_estado_fichaje = (
                fichajes_dict.get(u.id, 'Sin_Registro')
                if ve_estado_fichaje
                else None
            )
            mapa_asig[oid].append(u)
            hechos_ids.add(uid)

    # Overlay vacaciones/ausencias del día seleccionado (tarjeta distinta en tablero)
    from app.services.leave_service import (
        build_leaves_by_user,
        leave_covering,
        leave_overlay_meta,
    )
    worker_ids_hoy = {u.id for workers in mapa_asig.values() for u in workers}
    leaves_idx = build_leaves_by_user(worker_ids_hoy, selected_date, selected_date)
    for workers in mapa_asig.values():
        for u in workers:
            leave = leave_covering(leaves_idx.get(u.id, []), selected_date)
            meta = leave_overlay_meta(leave)
            u.temp_en_ausencia = bool(meta)
            u.temp_ausencia_tipo = meta['label_prefix'] if meta else None
            u.temp_ausencia_aprobada = meta['aprobada'] if meta else False

    # Coche asignado ese día (para ver en la tarjeta quién lleva qué vehículo).
    veh_de = {}
    if worker_ids_hoy:
        try:
            from app.models import AsignacionVehiculo, Vehiculo
            rows = (
                AsignacionVehiculo.query
                .join(Vehiculo, Vehiculo.id == AsignacionVehiculo.vehiculo_id)
                .filter(
                    AsignacionVehiculo.user_id.in_(worker_ids_hoy),
                    AsignacionVehiculo.fecha == selected_date,
                    AsignacionVehiculo.estado == 'efectiva',
                )
                .with_entities(AsignacionVehiculo.user_id, Vehiculo.id, Vehiculo.matricula, Vehiculo.nombre)
                .all()
            )
            for uid, vid, mat, nom in rows:
                veh_de.setdefault(uid, (vid, (mat or nom or '').strip()))
        except Exception:
            veh_de = {}
    for workers in mapa_asig.values():
        for u in workers:
            u.temp_vehiculo = veh_de.get(u.id)
    
    # --- DIVISIÓN: PINEADAS vs NO PINEADAS ---
    # Recuperamos configuración del usuario
    user_configs = UserObraConfig.query.filter_by(user_id=user.id).all()
    config_map = {c.obra_id: c for c in user_configs}

    custom_order_obras = []
    default_obras = []

    for obra in obras:
        conf = config_map.get(obra.id)
        obra.is_pinned = conf.is_pinned if conf else False
        obra.personnel_count = len(mapa_asig.get(obra.id, []))

        if conf is not None:
            custom_order_obras.append((conf.position, obra))
        else:
            default_obras.append(obra)

    custom_order_obras.sort(key=lambda item: item[0])
    default_obras.sort(key=lambda o: o.personnel_count, reverse=True)
    obras = [obra for _, obra in custom_order_obras] + default_obras
    # ---------------------------------------------------------

    # 4. Datos de Cabecera
    _, num_days = calendar.monthrange(year, month)
    header_days = []
    today = today_local()
    
    from app.services.cuadrante_visibility import query_cuadrante
    all_operarios_count = query_cuadrante().count()
    
    month_start = date(year, month, 1)
    month_end = date(year, month, num_days)

    from app.services.inercia_service import ocupados_por_dia as ocupados_presencia
    ocupados_por_dia = ocupados_presencia(month_start, month_end)

    # Ausencias aprobadas del mes: un ausente no está «libre» para planificar.
    from app.services.leave_service import build_leaves_by_user
    _cuadrante_ids = [uid for (uid,) in query_cuadrante().with_entities(User.id).all()]
    leaves_mes = build_leaves_by_user(_cuadrante_ids, month_start, month_end)

    def _ausentes_en(dia):
        return {uid for uid, ls in leaves_mes.items() if any(l.covers(dia) for l in ls)}

    for day in range(1, num_days + 1):
        current = date(year, month, day)
        ocupados = ocupados_por_dia.get(current, 0)
        libres = max(0, all_operarios_count - ocupados - len(_ausentes_en(current)))
        
        header_days.append({
            'date': current,
            'date_str': current.strftime('%Y-%m-%d'),
            'date_human': current.strftime('%d/%m/%Y'),
            'day_num': day,
            'weekday': _dia_semana_corto(current),
            'is_weekend': current.weekday() >= 5,
            'is_selected': current == selected_date,
            'is_today': current == today,
            'free_count': libres,
            'ins': 0,
            'outs': 0
        })

    # 5. Estructura de Datos de Obras (Ya vienen ordenadas)
    obra_data = []
    for obra in obras:
        obra_data.append({
            'obra': obra,
            'workers': mapa_asig.get(obra.id, [])
        })

    # 6. Timeline
    timeline_data = []
    for obra in obras:
        days_status = []
        start = getattr(obra, 'fecha_inicio', None)
        end = getattr(obra, 'fecha_fin', None)
        
        for day in range(1, num_days + 1):
            curr = date(year, month, day)
            is_active = False
            if start:
                if end:
                    if start <= curr <= end: is_active = True
                elif start <= curr: is_active = True
            
            days_status.append({
                'date': curr,
                'is_active': is_active,
                'is_weekend': curr.weekday() >= 5
            })
        
        timeline_data.append({'obra': obra, 'days': days_status})

    # 7. Listas Auxiliares
    from app.services.cuadrante_visibility import query_cuadrante
    all_operarios = query_cuadrante().order_by(User.name).all()

    from app.services.inercia_service import ids_ocupados_en_fecha
    busy_ids = ids_ocupados_en_fecha(selected_date)
    
    free_workers = []
    busy_workers = []
    absent_workers = []

    if month_start <= selected_date <= month_end:
        leaves_sel = leaves_mes
    else:
        leaves_sel = build_leaves_by_user(
            [w.id for w in all_operarios], selected_date, selected_date
        )
    from app.services.leave_service import leave_covering

    for w in all_operarios:
        # Inyectamos estado de fichaje al usuario libre/ocupado
        w.temp_estado_fichaje = fichajes_dict.get(w.id, 'Sin_Registro') if ve_estado_fichaje else None

        if w.id in busy_ids:
            busy_workers.append(w)
            continue
        leave = leave_covering(leaves_sel.get(w.id), selected_date)
        if leave is not None:
            w.temp_ausencia = leave
            absent_workers.append(w)
        else:
            free_workers.append(w)

    jefes_list = User.query.filter(User.role.in_([ROLE_JEFE, ROLE_ADMIN]), User.is_deleted==False, User.active==True).all()
    companies_list = Company.query.filter_by(active=True).all()
    companies_dict = {c.code: c.nombre for c in companies_list}
    company_colors = {c.code: c.color for c in companies_list}

    # 8. Notificaciones
    notification_counts = {}
    if obra_ids:
        pendientes = db.session.query(Solicitud.obra_id, func.count(Solicitud.id))\
            .filter(Solicitud.obra_id.in_(obra_ids), Solicitud.estado.in_(["PENDIENTE", "EN_PROCESO"]))\
            .group_by(Solicitud.obra_id).all()
        temp_map = {oid: c for oid, c in pendientes}
        for o in obras:
            notification_counts[o.id] = temp_map.get(o.id, 0)

    # v2.0: mini-agenda de 7 días por obra (cabecera de cada tarjeta del tablero).
    try:
        from app.services.mini_agenda_service import dias_cabecera, ocupacion_obras
        semana_dias = dias_cabecera(desde=selected_date, n=7)
        semana_ocup = ocupacion_obras(obra_ids, semana_dias) if obra_ids else {}
    except Exception:
        semana_dias, semana_ocup = [], {}

    return {
        'semana_dias': semana_dias,
        'semana_ocup': semana_ocup,
        'selected_date': selected_date,
        'year': year,
        'month': month,
        'month_name': month_name,
        'header_days': header_days,
        'obra_data': obra_data,
        'kanban_sin_obras': all(es_obra_oficina(o) for o in obras),
        'timeline_data': timeline_data,
        'free_workers': free_workers,
        'busy_workers': busy_workers,
        'absent_workers': absent_workers,
        'jefes': jefes_list,
        'companies': companies_dict,
        'company_colors': company_colors,
        'notification_counts': notification_counts,
        'prev_date_str': prev_date.strftime('%Y-%m-%d'),
        'next_date_str': next_date.strftime('%Y-%m-%d'),
        'encargados': [], 
        'calendar_events': [],
        'datetime': datetime
    }