"""v2.0 — «Hoy y próximos días» del operario: dónde trabaja, con quién manda y qué coche lleva.

Se muestra encima de su calendario (que en el móvil corta los nombres de obra).
Solo lectura: reutiliza asignaciones, ausencias aprobadas y el mapa de coches del operario.
"""
from datetime import timedelta

from flask import current_app

from app.utils.timezone_utils import today_local

_DIAS = ('Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb', 'Dom')


def agenda_proximos_dias(user, dias=7):
    from app.models import Asignacion, Obra, User
    from app.services.entity_panel_service import get_worker_vehicle_day_map
    from app.services.leave_service import build_leaves_by_user, leave_covering
    from app.services.i18n_service import translate

    hoy = today_local()
    fin = hoy + timedelta(days=dias - 1)
    try:
        filas = (
            Asignacion.query.join(Obra, Obra.id == Asignacion.obra_id)
            .filter(Asignacion.user_id == user.id, Asignacion.fecha >= hoy, Asignacion.fecha <= fin)
            .with_entities(Asignacion.fecha, Obra)
            .order_by(Asignacion.fecha, Obra.codigo)
            .all()
        )
        por_dia = {}
        for fecha, obra in filas:
            por_dia.setdefault(fecha, [])
            if obra not in por_dia[fecha]:
                por_dia[fecha].append(obra)

        jefe_ids = {o.jefe_obra_id for obras in por_dia.values() for o in obras if o.jefe_obra_id}
        jefes = {u.id: u for u in User.query.filter(User.id.in_(jefe_ids)).all()} if jefe_ids else {}

        leaves = build_leaves_by_user([user.id], hoy, fin).get(user.id, [])
        try:
            coches = get_worker_vehicle_day_map(user, hoy, fin, end_exclusive=False)
        except Exception:
            current_app.logger.exception('Agenda operario: no se pudo leer el coche')
            coches = {}

        agenda = []
        for i in range(dias):
            d = hoy + timedelta(days=i)
            aus = leave_covering(leaves, d)
            obras = []
            for o in por_dia.get(d, []):
                j = jefes.get(o.jefe_obra_id)
                obras.append({
                    'codigo': o.codigo or '',
                    'nombre': o.nombre,
                    'ubicacion': o.ubicacion or '',
                    'mapa': (f'https://www.google.com/maps/search/?api=1&query={o.latitud},{o.longitud}'
                             if o.latitud and o.longitud else None),
                    'jefe': f'{j.name or ""} {j.lastname or ""}'.strip() if j else '',
                })
            coche = coches.get(d) or {}
            agenda.append({
                'fecha': d,
                'es_hoy': d == hoy,
                'dia': translate(_DIAS[d.weekday()]),
                'finde': d.weekday() >= 5,
                'obras': obras,
                'ausencia': (aus.tipo or translate('Ausencia')) if aus else None,
                'coche': coche.get('label') if coche.get('plan_status') != 'ausencia' else None,
            })
        # Fines de semana sin nada: no aportan.
        return [a for a in agenda if a['obras'] or a['ausencia'] or a['coche'] or not a['finde']]
    except Exception:
        current_app.logger.exception('Agenda operario: error')
        return []
