"""Avisos diarios de flota para el módulo de coches.

- Probablemente libres: vehículos asignados a alguien que el último día laborable
  no fichó. Si nadie lo usó ayer, lo normal es que esa furgoneta esté libre.
- Varios vehículos en la misma obra hoy: posible ineficiencia (dos coches para
  un mismo tajo).
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date

from app.models import (
    Asignacion,
    AsignacionVehiculo,
    Obra,
    RegistroFichaje,
    User,
    Vehiculo,
)
from app.services.leave_service import build_leaves_by_user, leave_covering
from app.utils.timezone_utils import today_local


def _user_label(user):
    if not user:
        return '—'
    return f"{(user.name or '').strip()} {(user.lastname or '').strip()}".strip() or f'#{user.id}'


def _veh_label(v):
    if not v:
        return '—'
    return v.label() if hasattr(v, 'label') else (v.matricula or v.nombre or f'#{v.id}')


def ultimo_laborable(hoy: date | None = None) -> date | None:
    """Último día laborable anterior a hoy (el viernes, si hoy es lunes)."""
    from app.services.inercia_service import _dia_laborable_previo, festivos_en
    from datetime import timedelta
    hoy = hoy or today_local()
    festivos = festivos_en(hoy - timedelta(days=15), hoy)
    return _dia_laborable_previo(hoy, festivos)


def vehiculos_sin_fichaje_ayer(hoy: date | None = None) -> dict:
    """Vehículos cuyo conductor asignado no fichó el último día laborable.

    Devuelve {'fecha': date|None, 'lista': [...]}. Sin ningún fichaje ese día en
    todo el espacio (empresa sin fichaje, o sync caída) no se deduce nada.
    """
    hoy = hoy or today_local()
    dia = ultimo_laborable(hoy)
    if dia is None:
        return {'fecha': None, 'lista': []}

    hubo_fichajes = RegistroFichaje.query.filter(
        RegistroFichaje.fecha == dia, RegistroFichaje.check_in.isnot(None),
    ).first() is not None
    if not hubo_fichajes:
        return {'fecha': dia, 'lista': []}

    avs = (
        AsignacionVehiculo.query.join(Vehiculo, Vehiculo.id == AsignacionVehiculo.vehiculo_id)
        .filter(
            AsignacionVehiculo.fecha == dia,
            AsignacionVehiculo.estado == AsignacionVehiculo.ESTADO_EFECTIVA,
            Vehiculo.active.is_(True),
        )
        .all()
    )
    if not avs:
        return {'fecha': dia, 'lista': []}

    user_ids = {a.user_id for a in avs}
    fichados = {
        uid for (uid,) in RegistroFichaje.query.with_entities(RegistroFichaje.user_id)
        .filter(
            RegistroFichaje.fecha == dia,
            RegistroFichaje.check_in.isnot(None),
            RegistroFichaje.user_id.in_(user_ids),
        ).all()
    }
    sin_fichar = [a for a in avs if a.user_id not in fichados]
    if not sin_fichar:
        return {'fecha': dia, 'lista': []}

    veh_ids = {a.vehiculo_id for a in sin_fichar}
    vehs = {v.id: v for v in Vehiculo.query.filter(Vehiculo.id.in_(veh_ids)).all()}
    users = {u.id: u for u in User.query.filter(User.id.in_(user_ids)).all()}
    leaves = build_leaves_by_user([a.user_id for a in sin_fichar], dia, dia)
    hoy_por_veh = {
        a.vehiculo_id: a for a in AsignacionVehiculo.query.filter(
            AsignacionVehiculo.vehiculo_id.in_(veh_ids),
            AsignacionVehiculo.fecha == hoy,
            AsignacionVehiculo.estado == AsignacionVehiculo.ESTADO_EFECTIVA,
        ).all()
    }
    for uid in {a.user_id for a in hoy_por_veh.values()} - set(users):
        u = User.query.get(uid)
        if u:
            users[uid] = u
    obra_ayer = {}
    for asig in Asignacion.query.filter(
        Asignacion.fecha == dia, Asignacion.user_id.in_([a.user_id for a in sin_fichar]),
    ).all():
        obra_ayer.setdefault(asig.user_id, asig.obra_id)
    obras = {o.id: o for o in Obra.query.filter(Obra.id.in_(set(obra_ayer.values()) or {0})).all()}

    items = []
    for a in sin_fichar:
        v = vehs.get(a.vehiculo_id)
        u = users.get(a.user_id)
        leave = leave_covering(leaves.get(a.user_id, []), dia)
        hoy_av = hoy_por_veh.get(a.vehiculo_id)
        obra = obras.get(obra_ayer.get(a.user_id))
        items.append({
            'vehiculo_id': a.vehiculo_id,
            'vehiculo_label': _veh_label(v),
            'conductor_id': a.user_id,
            'conductor': _user_label(u),
            'ausencia': (leave.tipo or 'Ausencia') if leave else None,
            'obra_ayer': obra.nombre if obra else None,
            'asignado_hoy': bool(hoy_av),
            'conductor_hoy': _user_label(users.get(hoy_av.user_id)) if hoy_av else None,
        })
    items.sort(key=lambda i: i['vehiculo_label'])
    return {'fecha': dia, 'lista': items}


def obras_con_varios_vehiculos(fecha: date | None = None) -> list[dict]:
    """Obras con más de un vehículo hoy (por la obra planificada de cada conductor)."""
    from app.services.desvio_fichaje_service import obras_comodin_ids

    fecha = fecha or today_local()
    avs = (
        AsignacionVehiculo.query.join(Vehiculo, Vehiculo.id == AsignacionVehiculo.vehiculo_id)
        .filter(
            AsignacionVehiculo.fecha == fecha,
            AsignacionVehiculo.estado == AsignacionVehiculo.ESTADO_EFECTIVA,
            Vehiculo.active.is_(True),
        )
        .all()
    )
    if len(avs) < 2:
        return []
    user_ids = {a.user_id for a in avs}
    obras_por_user = defaultdict(set)
    for asig in Asignacion.query.filter(
        Asignacion.fecha == fecha, Asignacion.user_id.in_(user_ids),
    ).all():
        obras_por_user[asig.user_id].add(asig.obra_id)

    comodin = obras_comodin_ids()
    por_obra = defaultdict(dict)  # obra_id -> {vehiculo_id: user_id}
    for a in avs:
        for oid in obras_por_user.get(a.user_id, ()):
            if oid in comodin:
                continue
            por_obra[oid].setdefault(a.vehiculo_id, a.user_id)
    por_obra = {oid: vs for oid, vs in por_obra.items() if len(vs) > 1}
    if not por_obra:
        return []

    obras = {o.id: o for o in Obra.query.filter(Obra.id.in_(por_obra.keys())).all()}
    veh_ids = {vid for vs in por_obra.values() for vid in vs}
    vehs = {v.id: v for v in Vehiculo.query.filter(Vehiculo.id.in_(veh_ids)).all()}
    users = {u.id: u for u in User.query.filter(User.id.in_(user_ids)).all()}
    out = []
    for oid, vs in por_obra.items():
        o = obras.get(oid)
        if o is None or getattr(o, 'is_deleted', False):
            continue
        out.append({
            'obra_id': oid,
            'obra': o.nombre,
            'codigo': o.codigo,
            'vehiculos': sorted(
                ({'vehiculo_id': vid, 'vehiculo_label': _veh_label(vehs.get(vid)),
                  'conductor': _user_label(users.get(uid))} for vid, uid in vs.items()),
                key=lambda x: x['vehiculo_label'],
            ),
        })
    out.sort(key=lambda r: (-len(r['vehiculos']), r['obra'] or ''))
    return out
