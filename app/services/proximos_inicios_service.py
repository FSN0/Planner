"""Próximos inicios de obra (Inicio → bloque superior).

Obras pre-contratadas o contratadas en Odoo que aún no han arrancado, ordenadas
por fecha de inicio, para prever cuánta gente hará falta y cuándo.

Tres grupos:
  - ``proximas``: fecha de inicio hoy o más adelante (lo que importa).
  - ``sin_fecha``: contratadas sin fecha de inicio en Odoo.
  - ``vencidas``: la fecha ya pasó pero en Odoo siguen sin pasar a Ejecución.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import func
from sqlalchemy.orm import joinedload

from app.models import Asignacion, Obra
from app.services.obra_estado_service import (
    ESTADO_PRECONTRATADA,
    ESTADOS_PREVIOS_INICIO,
)

# Abreviaturas de mes en español: el template las pasa por _() para traducir.
MESES_ABBR = ('ene', 'feb', 'mar', 'abr', 'may', 'jun',
              'jul', 'ago', 'sep', 'oct', 'nov', 'dic')


def _personal_planificado(obras: list[Obra]) -> dict[int, int]:
    """Operarios distintos ya planificados en cada obra desde su fecha de inicio
    (sin fecha: desde hoy en adelante)."""
    from app.utils.timezone_utils import today_local

    ids = [o.id for o in obras]
    if not ids:
        return {}
    hoy = today_local()
    filas = (
        Asignacion.query
        .join(Obra, Obra.id == Asignacion.obra_id)
        .with_entities(Asignacion.obra_id, func.count(func.distinct(Asignacion.user_id)))
        .filter(Asignacion.obra_id.in_(ids))
        .filter(Asignacion.fecha >= func.coalesce(Obra.fecha_inicio, hoy))
        .group_by(Asignacion.obra_id)
        .all()
    )
    return {obra_id: n for obra_id, n in filas}


def _item(obra: Obra, hoy: date, planificados: dict[int, int]) -> dict:
    f = obra.fecha_inicio
    dias = (f - hoy).days if f else None
    jefe = getattr(obra, 'jefe_obra', None)
    jefe_nombre = ' '.join(
        p for p in (getattr(jefe, 'name', None), getattr(jefe, 'lastname', None)) if p
    ) if jefe else ''
    return {
        'obra': obra,
        'fecha': f,
        'dias': dias,
        'dia': f.day if f else None,
        'mes_abbr': MESES_ABBR[f.month - 1] if f else '',
        'anio': f.year if f else None,
        'es_pre': (obra.estado or '').strip() == ESTADO_PRECONTRATADA,
        'jefe_nombre': jefe_nombre,
        'planificados': planificados.get(obra.id, 0),
    }


def proximos_inicios_obra(user, panel: str | None = None, hoy: date | None = None) -> dict:
    """Obras previas al inicio dentro del alcance del usuario, agrupadas.

    ``panel``: panel de alcance (por defecto, el del planificador).
    """
    from app.services.panel_scope_service import PANEL_PLANIFICADOR, apply_obra_scope_filter
    from app.utils.timezone_utils import today_local

    hoy = hoy or today_local()
    q = (
        Obra.query
        .options(joinedload(Obra.jefe_obra))
        .filter(
            Obra.is_deleted.is_(False),
            Obra.estado.in_(list(ESTADOS_PREVIOS_INICIO)),
        )
    )
    q = apply_obra_scope_filter(q, user, panel or PANEL_PLANIFICADOR)
    obras = q.all()

    planificados = _personal_planificado(obras)
    items = [_item(o, hoy, planificados) for o in obras]

    proximas = sorted(
        (i for i in items if i['fecha'] and i['fecha'] >= hoy),
        key=lambda i: (i['fecha'], (i['obra'].nombre or '').lower()),
    )
    vencidas = sorted(
        (i for i in items if i['fecha'] and i['fecha'] < hoy),
        key=lambda i: i['fecha'],
        reverse=True,
    )
    sin_fecha = sorted(
        (i for i in items if not i['fecha']),
        key=lambda i: (i['obra'].nombre or '').lower(),
    )
    return {
        'proximas': proximas,
        'vencidas': vencidas,
        'sin_fecha': sin_fecha,
        'total': len(items),
    }
