"""Pestaña «Sin planificar» de auditoría de fichajes.

Personal de la empresa principal (no subcontratas) que está en el cuadrante y
no tiene planificación ese día: mismo criterio que la columna Libres del
tablero (asignaciones del día + inercia), solo internos.

De cada persona: última y próxima asignación, si ha fichado igualmente (está
trabajando sin estar planificado) y si está de vacaciones o baja.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import func

from app.models import Asignacion, Company, Obra, RegistroFichaje, User
from app.utils.timezone_utils import today_local

ESTADO_FICHO = 'ficho'          # sin plan pero ha fichado: hay que planificarle
ESTADO_DISPONIBLE = 'disponible'
ESTADO_AUSENTE = 'ausente'      # vacaciones / baja aprobada


def _nombre(u) -> str:
    return f"{(u.name or '').strip()} {(u.lastname or '').strip()}".strip()


def _obra_txt(o) -> dict:
    if not o:
        return {'obra_id': None, 'obra': '—', 'codigo': ''}
    return {'obra_id': o.id, 'obra': (o.nombre or '').strip(), 'codigo': (o.codigo or '').strip()}


def _hhmm(dt) -> str:
    from app.services.auditoria_hoy_service import _hhmm as hhmm
    return hhmm(dt)


def sin_planificar_dia(user, *, dia: date | None = None, q: str = '') -> dict:
    from app.services.inercia_service import es_dia_laborable
    from app.services.leave_service import build_leaves_by_user
    from app.services.panel_service import estado_personal_hoy
    from app.services.auditoria_hoy_service import _obra_ids_alcance

    hoy = today_local()
    dia = dia or hoy
    sets = estado_personal_hoy(dia)
    candidatos = sets['cuadrante'] - sets['ocupados']
    out = {
        'hoy': dia.isoformat(),
        'hoy_txt': dia.strftime('%d/%m/%Y'),
        'laborable': es_dia_laborable(dia),
        'personas': [],
        'totales': {'personas': 0, ESTADO_FICHO: 0, ESTADO_DISPONIBLE: 0, ESTADO_AUSENTE: 0,
                    'internos': 0},
    }
    if not candidatos:
        return out

    # Solo empresa principal (is_internal). Sin empresa = no se sabe: fuera.
    users = (
        User.query.join(Company, User.company_id == Company.id)
        .filter(User.id.in_(candidatos), Company.is_internal.is_(True))
        .all()
    )
    internos_cuadrante = (
        User.query.join(Company, User.company_id == Company.id)
        .filter(User.id.in_(sets['cuadrante']), Company.is_internal.is_(True))
        .count()
    )
    out['totales']['internos'] = internos_cuadrante
    if not users:
        return out
    ids = [u.id for u in users]

    # Alcance (jefe en custodia): solo gente que trabajó por última vez en sus obras.
    obra_ids_alcance = _obra_ids_alcance(user)

    # Última asignación antes del día y próxima después.
    ult_sub = (
        Asignacion.query.with_entities(Asignacion.user_id, func.max(Asignacion.fecha).label('f'))
        .filter(Asignacion.user_id.in_(ids), Asignacion.fecha < dia)
        .group_by(Asignacion.user_id).subquery()
    )
    ultimas = {}
    for a in Asignacion.query.join(
        ult_sub, (Asignacion.user_id == ult_sub.c.user_id) & (Asignacion.fecha == ult_sub.c.f)
    ).all():
        ultimas.setdefault(a.user_id, []).append(a)
    prox_sub = (
        Asignacion.query.with_entities(Asignacion.user_id, func.min(Asignacion.fecha).label('f'))
        .filter(Asignacion.user_id.in_(ids), Asignacion.fecha > dia)
        .group_by(Asignacion.user_id).subquery()
    )
    proximas = {}
    for a in Asignacion.query.join(
        prox_sub, (Asignacion.user_id == prox_sub.c.user_id) & (Asignacion.fecha == prox_sub.c.f)
    ).all():
        proximas.setdefault(a.user_id, []).append(a)

    # Días trabajados (asignados) en los últimos 30 días: ¿está parado o es un hueco?
    desde30 = date.fromordinal(dia.toordinal() - 30)
    dias30 = dict(
        Asignacion.query.with_entities(Asignacion.user_id, func.count(func.distinct(Asignacion.fecha)))
        .filter(Asignacion.user_id.in_(ids), Asignacion.fecha >= desde30, Asignacion.fecha < dia)
        .group_by(Asignacion.user_id).all()
    )

    fichajes = {}
    for r in RegistroFichaje.query.filter(
        RegistroFichaje.user_id.in_(ids), RegistroFichaje.fecha == dia,
        RegistroFichaje.obra_real_id.isnot(None),
    ).all():
        prev = fichajes.get(r.user_id)
        if prev is None or (r.check_in and (not prev.check_in or r.check_in < prev.check_in)):
            fichajes[r.user_id] = r

    leaves = build_leaves_by_user(ids, dia, dia)

    obra_ids = set()
    for lst in list(ultimas.values()) + list(proximas.values()):
        obra_ids.update(a.obra_id for a in lst)
    obra_ids.update(r.obra_real_id for r in fichajes.values())
    obras = {o.id: o for o in Obra.query.filter(Obra.id.in_(obra_ids)).all()} if obra_ids else {}

    qn = (q or '').strip().lower()
    personas = []
    for u in users:
        ult = ultimas.get(u.id) or []
        if obra_ids_alcance is not None:
            if not ult or not any(a.obra_id in obra_ids_alcance for a in ult):
                continue
        ult_obra = obras.get(ult[0].obra_id) if ult else None
        ult_fecha = ult[0].fecha if ult else None
        prox = proximas.get(u.id) or []
        prox_obra = obras.get(prox[0].obra_id) if prox else None
        prox_fecha = prox[0].fecha if prox else None
        reg = fichajes.get(u.id)
        ausencia = (leaves.get(u.id) or [None])[0]

        if reg:
            estado = ESTADO_FICHO
        elif ausencia:
            estado = ESTADO_AUSENTE
        else:
            estado = ESTADO_DISPONIBLE

        nombre = _nombre(u) or f'#{u.id}'
        dni = (u.dni or '').strip()
        bits = [nombre.lower(), dni.lower(), (u.categoria_profesional or '').lower()]
        if ult_obra:
            bits += [(ult_obra.nombre or '').lower(), (ult_obra.codigo or '').lower()]
        if qn and qn not in ' '.join(bits):
            continue

        p = {
            'user_id': u.id,
            'nombre': nombre,
            'dni': dni,
            'categoria': u.categoria_profesional or '',
            'fecha': dia.isoformat(),
            'estado': estado,
            'dias_30': int(dias30.get(u.id, 0)),
            'ultima': None,
            'proxima': None,
            'fichaje': None,
            'ausencia': None,
        }
        if ult_fecha:
            p['ultima'] = {**_obra_txt(ult_obra), 'fecha': ult_fecha.isoformat(),
                           'fecha_txt': ult_fecha.strftime('%d/%m/%y'),
                           'hace': (dia - ult_fecha).days, 'mas': len(ult) - 1}
        if prox_fecha:
            p['proxima'] = {**_obra_txt(prox_obra), 'fecha': prox_fecha.isoformat(),
                            'fecha_txt': prox_fecha.strftime('%d/%m/%y'),
                            'en': (prox_fecha - dia).days}
        if reg:
            p['fichaje'] = {**_obra_txt(obras.get(reg.obra_real_id)), 'entrada': _hhmm(reg.check_in)}
        if ausencia:
            p['ausencia'] = {'tipo': ausencia.tipo or 'Ausencia',
                             'hasta': ausencia.fecha_fin.strftime('%d/%m/%y') if ausencia.fecha_fin else ''}
        personas.append(p)
        out['totales'][estado] += 1
        out['totales']['personas'] += 1

    orden = {ESTADO_FICHO: 0, ESTADO_DISPONIBLE: 1, ESTADO_AUSENTE: 2}
    personas.sort(key=lambda p: (
        orden[p['estado']],
        # Disponibles: primero los que acaban de quedarse libres; nunca asignados al final.
        p['ultima']['hace'] if p['ultima'] else 10 ** 6,
        p['nombre'].lower(),
    ))
    out['personas'] = personas
    return out
