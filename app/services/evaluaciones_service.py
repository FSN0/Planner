# app/services/evaluaciones_service.py
#
# Módulo Evaluaciones: periodos de evaluación obligatoria.
#
# Cada cierto tiempo (1–4 veces al año, configurable por empresa) se abre un
# periodo. A cada jefe de obra se le reparte la lista de operarios que han
# FICHADO en sus obras (Obra.jefe_obra_id) al menos N días desde el periodo
# anterior. Tiene un plazo (N días) para evaluarlos; después se le cierra y
# solo un admin puede reabrírselo.
#
# Lo que se evalúa es lo mismo que en las valoraciones de siempre (actitud y
# conocimiento 0–5): cada evaluación crea un Rating normal, así que cuenta para
# la reputación en los mismos sitios.

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func

from app import db
from app.models import (
    EvaluacionJefe,
    EvaluacionPeriodo,
    EvaluacionTarea,
    Obra,
    Rating,
    RegistroFichaje,
    User,
)

# --- Configuración por empresa (ConfiguracionGlobal) -------------------------

CFG_AUTO = 'eval_periodicas_activas'
CFG_VECES = 'eval_veces_anio'
CFG_PRIMERA_FECHA = 'eval_primera_fecha'      # 'MM-DD'
CFG_MIN_DIAS = 'eval_min_dias'
CFG_PLAZO = 'eval_plazo_dias'
CFG_MOTIVO = 'eval_motivo_obligatorio'

VECES_PERMITIDAS = (1, 2, 3, 4)
# Margen para la apertura automática: si el servidor estuvo parado el día
# programado, se abre igualmente en los días siguientes. Más allá no, para no
# abrir de golpe un periodo antiguo al activar la opción a mitad de año.
MARGEN_APERTURA_DIAS = 3

DEFAULTS = {
    'auto': False,
    'veces': 2,
    'primera_fecha': '01-15',
    'min_dias': 15,
    'plazo_dias': 15,
    'motivo_obligatorio': True,
}


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_bool(raw, default):
    if raw is None or str(raw).strip() == '':
        return default
    return str(raw).strip().lower() in ('true', '1', 'yes', 'on', 'si', 'sí')


def _parse_int(raw, default, lo, hi):
    try:
        v = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def _parse_mmdd(raw, default='01-15'):
    try:
        mm, dd = str(raw).strip().split('-')
        mm, dd = int(mm), int(dd)
        if 1 <= mm <= 12 and 1 <= dd <= 31:
            dd = min(dd, 28 if mm == 2 else calendar.monthrange(2025, mm)[1])
            return f'{mm:02d}-{dd:02d}'
    except (TypeError, ValueError, AttributeError):
        pass
    return default


def get_config() -> dict:
    from app.services.config_service import get_tenant_config

    veces = _parse_int(get_tenant_config(CFG_VECES), DEFAULTS['veces'], 1, 4)
    return {
        'auto': _parse_bool(get_tenant_config(CFG_AUTO), DEFAULTS['auto']),
        'veces': veces,
        'primera_fecha': _parse_mmdd(get_tenant_config(CFG_PRIMERA_FECHA), DEFAULTS['primera_fecha']),
        'min_dias': _parse_int(get_tenant_config(CFG_MIN_DIAS), DEFAULTS['min_dias'], 1, 365),
        'plazo_dias': _parse_int(get_tenant_config(CFG_PLAZO), DEFAULTS['plazo_dias'], 1, 90),
        'motivo_obligatorio': _parse_bool(get_tenant_config(CFG_MOTIVO), DEFAULTS['motivo_obligatorio']),
    }


def save_config(data: dict) -> dict:
    from app.services.config_service import set_tenant_config

    data = data or {}
    veces = _parse_int(data.get('veces'), DEFAULTS['veces'], 1, 4)
    set_tenant_config(CFG_AUTO, 'True' if _parse_bool(data.get('auto'), False) else 'False')
    set_tenant_config(CFG_VECES, str(veces))
    set_tenant_config(CFG_PRIMERA_FECHA, _parse_mmdd(data.get('primera_fecha'), DEFAULTS['primera_fecha']))
    set_tenant_config(CFG_MIN_DIAS, str(_parse_int(data.get('min_dias'), DEFAULTS['min_dias'], 1, 365)))
    set_tenant_config(CFG_PLAZO, str(_parse_int(data.get('plazo_dias'), DEFAULTS['plazo_dias'], 1, 90)))
    set_tenant_config(CFG_MOTIVO, 'True' if _parse_bool(data.get('motivo_obligatorio'), False) else 'False')
    return get_config()


# --- Calendario --------------------------------------------------------------

def _add_months(d: date, months: int) -> date:
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def fechas_programadas(year: int, cfg: Optional[dict] = None) -> list[date]:
    """Fechas de apertura de un año: la primera y las siguientes repartidas."""
    cfg = cfg or get_config()
    mm, dd = (int(x) for x in cfg['primera_fecha'].split('-'))
    first = date(year, mm, min(dd, calendar.monthrange(year, mm)[1]))
    step = 12 // cfg['veces']
    out = []
    for i in range(cfg['veces']):
        f = _add_months(first, step * i)
        if f.year == year:
            out.append(f)
    return out


def proximas_fechas(hoy: date, cfg: Optional[dict] = None, n: int = 2) -> list[date]:
    cfg = cfg or get_config()
    fechas = [f for y in (hoy.year, hoy.year + 1) for f in fechas_programadas(y, cfg) if f >= hoy]
    return fechas[:n]


def ventana_por_defecto(apertura: date, cfg: Optional[dict] = None) -> tuple[date, date]:
    """
    Días que cuentan: desde el día siguiente al final del periodo anterior hasta
    el día antes de la apertura. Sin periodo anterior: los últimos 12/veces meses.
    """
    cfg = cfg or get_config()
    hasta = apertura - timedelta(days=1)
    prev = (
        EvaluacionPeriodo.query
        .filter(EvaluacionPeriodo.ventana_hasta < apertura)
        .order_by(EvaluacionPeriodo.ventana_hasta.desc())
        .first()
    )
    if prev:
        desde = prev.ventana_hasta + timedelta(days=1)
    else:
        desde = _add_months(apertura, -(12 // cfg['veces']))
    if desde > hasta:
        desde = hasta
    return desde, hasta


def nombre_por_defecto(apertura: date, cfg: Optional[dict] = None) -> str:
    cfg = cfg or get_config()
    veces = cfg['veces']
    if veces == 1:
        return f'Evaluación {apertura.year}'
    idx = (apertura.month - 1) * veces // 12 + 1
    etiqueta = {2: 'semestre', 3: 'cuatrimestre', 4: 'trimestre'}[veces]
    return f'Evaluación {idx}º {etiqueta} {apertura.year}'


# --- Candidatos: días fichados por jefe y operario -----------------------------

def dias_fichados_por_jefe(desde: date, hasta: date) -> dict[tuple[int, int], int]:
    """
    {(jefe_id, user_id): días distintos con fichaje en obras de ese jefe}.
    Solo cuentan días con entrada fichada (check_in) y obra real conocida.
    """
    dia = func.count(func.distinct(RegistroFichaje.fecha))
    rows = (
        db.session.query(Obra.jefe_obra_id, RegistroFichaje.user_id, dia)
        .join(Obra, Obra.id == RegistroFichaje.obra_real_id)
        .filter(
            RegistroFichaje.fecha >= desde,
            RegistroFichaje.fecha <= hasta,
            RegistroFichaje.check_in.isnot(None),
            Obra.jefe_obra_id.isnot(None),
            RegistroFichaje.user_id.isnot(None),
            RegistroFichaje.user_id != Obra.jefe_obra_id,
        )
        .group_by(Obra.jefe_obra_id, RegistroFichaje.user_id)
        .all()
    )
    return {(int(j), int(u)): int(n) for j, u, n in rows}


def calcular_candidatos(desde: date, hasta: date, min_dias: int) -> dict[int, list[tuple[int, int]]]:
    """{jefe_id: [(user_id, dias), ...]} con dias >= min_dias. Sin borrados."""
    dias = {k: v for k, v in dias_fichados_por_jefe(desde, hasta).items() if v >= min_dias}
    if not dias:
        return {}
    ids = {j for j, _ in dias} | {u for _, u in dias}
    vivos = {
        uid for (uid,) in db.session.query(User.id)
        .filter(User.id.in_(ids), db.or_(User.is_deleted.is_(False), User.is_deleted.is_(None)))
        .all()
    }
    out: dict[int, list[tuple[int, int]]] = {}
    for (jefe_id, user_id), n in dias.items():
        if jefe_id in vivos and user_id in vivos:
            out.setdefault(jefe_id, []).append((user_id, n))
    for lista in out.values():
        lista.sort(key=lambda t: -t[1])
    return out


# --- Apertura ----------------------------------------------------------------

def abrir_periodo(
    *,
    apertura: Optional[date] = None,
    ventana_desde: Optional[date] = None,
    ventana_hasta: Optional[date] = None,
    nombre: Optional[str] = None,
    origen: str = 'manual',
    fecha_programada: Optional[date] = None,
    created_by_id: Optional[int] = None,
    cfg: Optional[dict] = None,
) -> EvaluacionPeriodo:
    cfg = cfg or get_config()
    apertura = apertura or date.today()
    d_desde, d_hasta = ventana_por_defecto(apertura, cfg)
    desde = ventana_desde or d_desde
    hasta = ventana_hasta or d_hasta
    if desde > hasta:
        raise ValueError('La fecha «desde» no puede ser posterior a «hasta».')

    periodo = EvaluacionPeriodo(
        nombre=(nombre or '').strip() or nombre_por_defecto(apertura, cfg),
        fecha_apertura=apertura,
        fecha_programada=fecha_programada,
        ventana_desde=desde,
        ventana_hasta=hasta,
        min_dias=cfg['min_dias'],
        plazo_dias=cfg['plazo_dias'],
        motivo_obligatorio=cfg['motivo_obligatorio'],
        origen=origen,
        created_by_id=created_by_id,
    )
    db.session.add(periodo)
    db.session.flush()

    limite = apertura + timedelta(days=cfg['plazo_dias'] - 1)
    for jefe_id, lista in calcular_candidatos(desde, hasta, cfg['min_dias']).items():
        ej = EvaluacionJefe(periodo_id=periodo.id, jefe_id=jefe_id, fecha_limite=limite)
        db.session.add(ej)
        db.session.flush()
        for user_id, n in lista:
            db.session.add(EvaluacionTarea(evaluacion_jefe_id=ej.id, user_id=user_id, dias=n))
    db.session.flush()
    return periodo


def apertura_automatica_pendiente(hoy: Optional[date] = None) -> Optional[date]:
    """Fecha programada que toca abrir hoy (y aún no se abrió), o None."""
    cfg = get_config()
    if not cfg['auto']:
        return None
    hoy = hoy or date.today()
    for f in fechas_programadas(hoy.year, cfg) + fechas_programadas(hoy.year - 1, cfg):
        if f <= hoy <= f + timedelta(days=MARGEN_APERTURA_DIAS):
            existe = EvaluacionPeriodo.query.filter_by(fecha_programada=f).first()
            if not existe:
                return f
    return None


def tick_apertura_automatica(hoy: Optional[date] = None) -> Optional[EvaluacionPeriodo]:
    """Llamado a diario por Celery en cada tenant con el módulo activo."""
    hoy = hoy or date.today()
    f = apertura_automatica_pendiente(hoy)
    if not f:
        return None
    return abrir_periodo(apertura=hoy, origen='auto', fecha_programada=f)


# --- Vista del jefe ----------------------------------------------------------

def plazo_abierto(ej: EvaluacionJefe, hoy: Optional[date] = None) -> bool:
    hoy = hoy or date.today()
    return ej.periodo.fecha_apertura <= hoy <= ej.fecha_limite


def _plazos_jefe(user_id: int):
    return (
        EvaluacionJefe.query
        .join(EvaluacionPeriodo, EvaluacionPeriodo.id == EvaluacionJefe.periodo_id)
        .filter(EvaluacionJefe.jefe_id == int(user_id))
        .order_by(EvaluacionPeriodo.fecha_apertura.desc(), EvaluacionJefe.id.desc())
    )


def _pendientes(ej: EvaluacionJefe) -> int:
    return ej.tareas.filter(EvaluacionTarea.estado == EvaluacionTarea.ESTADO_PENDIENTE).count()


@dataclass
class ResumenJefe:
    visible: bool = False
    abierto: bool = False
    pendientes: int = 0
    total: int = 0
    fecha_limite: Optional[date] = None
    cerrado_con_pendientes: bool = False
    periodo_nombre: str = ''


def resumen_jefe(user, hoy: Optional[date] = None) -> ResumenJefe:
    """
    Lo que necesita el menú y el aviso: si tiene algún periodo abierto y cuántas
    le faltan. Si su último periodo cerró con pendientes, la pestaña sigue
    visible (para que vea que está cerrado) pero sin aviso.
    """
    hoy = hoy or date.today()
    uid = getattr(user, 'id', None)
    if not uid:
        return ResumenJefe()
    plazos = _plazos_jefe(uid).limit(6).all()
    if not plazos:
        return ResumenJefe()
    abiertos = [p for p in plazos if plazo_abierto(p, hoy)]
    if abiertos:
        pend = sum(_pendientes(p) for p in abiertos)
        total = sum(p.tareas.count() for p in abiertos)
        return ResumenJefe(
            visible=True, abierto=True, pendientes=pend, total=total,
            fecha_limite=min(p.fecha_limite for p in abiertos),
            periodo_nombre=abiertos[0].periodo.nombre,
        )
    ultimo = plazos[0]
    pend = _pendientes(ultimo)
    if pend and ultimo.fecha_limite < hoy:
        return ResumenJefe(
            visible=True, abierto=False, pendientes=pend, total=ultimo.tareas.count(),
            fecha_limite=ultimo.fecha_limite, cerrado_con_pendientes=True,
            periodo_nombre=ultimo.periodo.nombre,
        )
    return ResumenJefe()


def plazos_para_jefe(user, hoy: Optional[date] = None, limite: int = 4) -> list[dict]:
    """Periodos del jefe (más reciente primero) con sus tareas."""
    hoy = hoy or date.today()
    out = []
    for ej in _plazos_jefe(user.id).limit(limite).all():
        if ej.periodo.fecha_apertura > hoy:
            continue
        tareas = (
            ej.tareas.join(User, User.id == EvaluacionTarea.user_id)
            .order_by(User.name.asc(), User.lastname.asc())
            .all()
        )
        out.append({
            'plazo': ej,
            'periodo': ej.periodo,
            'abierto': plazo_abierto(ej, hoy),
            'tareas': tareas,
            'pendientes': sum(1 for t in tareas if t.estado == EvaluacionTarea.ESTADO_PENDIENTE),
            'hechas': sum(1 for t in tareas if t.estado == EvaluacionTarea.ESTADO_HECHA),
            'no_procede': sum(1 for t in tareas if t.estado == EvaluacionTarea.ESTADO_NO_PROCEDE),
            'dias_restantes': (ej.fecha_limite - hoy).days,
        })
    return out


def _tarea_del_jefe(tarea_id: int, jefe) -> EvaluacionTarea:
    tarea = db.session.get(EvaluacionTarea, int(tarea_id))
    if not tarea or tarea.jefe_plazo.jefe_id != jefe.id:
        raise LookupError('Evaluación no encontrada')
    if not plazo_abierto(tarea.jefe_plazo):
        raise PermissionError(
            'El plazo de este periodo está cerrado. Pide a un administrador que te lo reabra.'
        )
    return tarea


def evaluar(tarea_id: int, jefe, data: dict) -> EvaluacionTarea:
    """Guarda (o corrige mientras el plazo siga abierto) la evaluación."""
    from app.services.rating_service import composite_score, parse_dimension

    tarea = _tarea_del_jefe(tarea_id, jefe)
    periodo = tarea.jefe_plazo.periodo
    data = data or {}
    actitud = parse_dimension(data.get('actitud'))
    conocimiento = parse_dimension(data.get('conocimiento'))
    if actitud is None or conocimiento is None:
        raise ValueError('Puntúa actitud y conocimiento.')
    motivo = str(data.get('reason') or '').strip()
    if periodo.motivo_obligatorio and not motivo:
        raise ValueError('El motivo es obligatorio.')
    media = composite_score(actitud, conocimiento)

    rating = tarea.rating if tarea.rating_id else None
    if rating is None or not rating.is_active:
        rating = Rating(
            user_id=tarea.user_id,
            created_by_id=jefe.id,
            evaluacion_periodo_id=periodo.id,
            is_active=True,
        )
        db.session.add(rating)
    rating.actitud = actitud
    rating.conocimiento = conocimiento
    rating.score = media
    rating.reason = motivo or None
    db.session.flush()

    tarea.rating_id = rating.id
    tarea.estado = EvaluacionTarea.ESTADO_HECHA
    tarea.nota = None
    tarea.completada_at = _utcnow()
    db.session.flush()
    return tarea


def marcar_no_procede(tarea_id: int, jefe, nota: str = '') -> EvaluacionTarea:
    tarea = _tarea_del_jefe(tarea_id, jefe)
    if tarea.rating_id and tarea.rating is not None:
        # Si ya la había evaluado y cambia de idea, la nota deja de contar.
        db.session.delete(tarea.rating)
        tarea.rating_id = None
    tarea.estado = EvaluacionTarea.ESTADO_NO_PROCEDE
    tarea.nota = (nota or '').strip() or None
    tarea.completada_at = _utcnow()
    db.session.flush()
    return tarea


def deshacer_no_procede(tarea_id: int, jefe) -> EvaluacionTarea:
    tarea = _tarea_del_jefe(tarea_id, jefe)
    if tarea.estado == EvaluacionTarea.ESTADO_NO_PROCEDE:
        tarea.estado = EvaluacionTarea.ESTADO_PENDIENTE
        tarea.nota = None
        tarea.completada_at = None
        db.session.flush()
    return tarea


# --- Vista del admin ---------------------------------------------------------

def puede_gestionar(user) -> bool:
    """Admin, u oficina de valoraciones con escritura."""
    if getattr(user, 'role', None) == 'admin':
        return True
    try:
        from app.services.panel_scope_service import valoraciones_acts_as_office
        from app.services.permission_service import user_can
        return user_can(user, 'valoraciones', 'w') and valoraciones_acts_as_office(user)
    except Exception:
        return False


def resumen_periodos(hoy: Optional[date] = None, limite: int = 12) -> list[dict]:
    hoy = hoy or date.today()
    periodos = (
        EvaluacionPeriodo.query
        .order_by(EvaluacionPeriodo.fecha_apertura.desc(), EvaluacionPeriodo.id.desc())
        .limit(limite).all()
    )
    out = []
    for p in periodos:
        conteos = dict(
            db.session.query(EvaluacionTarea.estado, func.count(EvaluacionTarea.id))
            .join(EvaluacionJefe, EvaluacionJefe.id == EvaluacionTarea.evaluacion_jefe_id)
            .filter(EvaluacionJefe.periodo_id == p.id)
            .group_by(EvaluacionTarea.estado)
            .all()
        )
        jefes = []
        for ej in p.jefes.join(User, User.id == EvaluacionJefe.jefe_id).order_by(User.name.asc()).all():
            c = dict(
                db.session.query(EvaluacionTarea.estado, func.count(EvaluacionTarea.id))
                .filter(EvaluacionTarea.evaluacion_jefe_id == ej.id)
                .group_by(EvaluacionTarea.estado)
                .all()
            )
            total = sum(c.values())
            pend = c.get(EvaluacionTarea.ESTADO_PENDIENTE, 0)
            jefes.append({
                'plazo': ej,
                'jefe': ej.jefe,
                'total': total,
                'hechas': c.get(EvaluacionTarea.ESTADO_HECHA, 0),
                'no_procede': c.get(EvaluacionTarea.ESTADO_NO_PROCEDE, 0),
                'pendientes': pend,
                'abierto': plazo_abierto(ej, hoy),
                'pct': int(round(100 * (total - pend) / total)) if total else 100,
            })
        total = sum(conteos.values())
        pend = conteos.get(EvaluacionTarea.ESTADO_PENDIENTE, 0)
        out.append({
            'periodo': p,
            'jefes': jefes,
            'total': total,
            'pendientes': pend,
            'pct': int(round(100 * (total - pend) / total)) if total else 100,
            'abierto': any(j['abierto'] for j in jefes),
        })
    return out


def tareas_de_plazo(plazo_id: int) -> list[EvaluacionTarea]:
    ej = db.session.get(EvaluacionJefe, int(plazo_id))
    if not ej:
        raise LookupError('Plazo no encontrado')
    return (
        ej.tareas.join(User, User.id == EvaluacionTarea.user_id)
        .order_by(User.name.asc(), User.lastname.asc())
        .all()
    )


def reabrir_plazo(plazo_id: int, admin, hasta: Optional[date] = None) -> EvaluacionJefe:
    ej = db.session.get(EvaluacionJefe, int(plazo_id))
    if not ej:
        raise LookupError('Plazo no encontrado')
    hoy = date.today()
    hasta = hasta or (hoy + timedelta(days=ej.periodo.plazo_dias - 1))
    if hasta < hoy:
        raise ValueError('La nueva fecha límite no puede estar en el pasado.')
    ej.fecha_limite = hasta
    ej.reaperturas = (ej.reaperturas or 0) + 1
    ej.reabierto_por_id = admin.id
    ej.reabierto_at = _utcnow()
    db.session.flush()
    return ej


def cerrar_plazo(plazo_id: int) -> EvaluacionJefe:
    """Cierra ya el plazo de un jefe (fecha límite = ayer)."""
    ej = db.session.get(EvaluacionJefe, int(plazo_id))
    if not ej:
        raise LookupError('Plazo no encontrado')
    ej.fecha_limite = date.today() - timedelta(days=1)
    db.session.flush()
    return ej


def borrar_periodo(periodo_id: int) -> None:
    """Borra un periodo y sus tareas. Las valoraciones ya hechas se conservan."""
    p = db.session.get(EvaluacionPeriodo, int(periodo_id))
    if not p:
        raise LookupError('Periodo no encontrado')
    db.session.delete(p)
    db.session.flush()
