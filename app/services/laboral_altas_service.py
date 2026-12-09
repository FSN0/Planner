"""Altas para Laboral: documentación a la plataforma de acceso de la obra.

Cuando un trabajador entra en una obra por una solicitud (asignación ligada a
una solicitud, también al aprobarla), se crea una entrada en
Solicitudes → Laboral y se avisa por correo (evento ``laboral_alta`` de la
matriz de notificaciones). Opcionalmente (Ajustes → Correos → Laboral) también
las asignaciones directas del planificador, sin solicitud.

Solo altas: quitar a alguien de una obra no genera nada.

Se engancha a la sesión de SQLAlchemy (después de cada flush se apuntan las
asignaciones nuevas o movidas; antes del commit se crean las altas), así cubre
todos los caminos que crean asignaciones sin tocar cada uno. Si algo falla
aquí, se registra y la asignación se guarda igual (savepoint).
"""
from __future__ import annotations

import logging
from datetime import timedelta

from flask import has_app_context, has_request_context
from sqlalchemy import event, inspect as sa_inspect
from sqlalchemy.orm import Session as SASession

logger = logging.getLogger(__name__)

EVENT_KEY = 'laboral_alta'
CONFIG_ALTAS_DIRECTAS = 'laboral.altas_directas'
ORIGEN_SOLICITUD = 'solicitud'
ORIGEN_DIRECTA = 'directa'

# Asignaciones de días sueltos de la misma persona en la misma obra se juntan
# en una sola alta si no hay un hueco mayor que este.
_HUECO_MAX_DIAS = 7

_PENDING_KEY = '_laboral_altas_pendientes'
_BUSY_KEY = '_laboral_altas_en_curso'


# ── Configuración ────────────────────────────────────────────────────────────

def altas_directas_activas() -> bool:
    from app.services.config_service import get_tenant_config
    # Por defecto SÍ: Laboral tiene que enterarse de cualquier entrada en obra.
    raw = get_tenant_config(CONFIG_ALTAS_DIRECTAS, default='True')
    return str(raw or '').strip().lower() in ('1', 'true', 'yes', 'on', 'si', 'sí')


def set_altas_directas(activo: bool) -> None:
    from app.services.config_service import set_tenant_config
    set_tenant_config(CONFIG_ALTAS_DIRECTAS, 'True' if activo else 'False')


# ── Captura en la sesión ─────────────────────────────────────────────────────

def _after_flush(session, flush_context):
    if session.info.get(_BUSY_KEY):
        return
    from app.models import Asignacion
    pend = session.info.setdefault(_PENDING_KEY, [])
    for obj in list(session.new):
        if isinstance(obj, Asignacion):
            pend.append((obj.obra_id, obj.user_id, obj.fecha, obj.solicitud_id, obj.company_id))
    for obj in list(session.dirty):
        if not isinstance(obj, Asignacion):
            continue
        st = sa_inspect(obj)
        sol_hist = st.attrs.solicitud_id.history
        obra_hist = st.attrs.obra_id.history
        cambia_obra = obra_hist.has_changes() and obra_hist.deleted and obra_hist.deleted[0] != obj.obra_id
        liga_solicitud = (
            sol_hist.has_changes() and obj.solicitud_id
            and (not sol_hist.deleted or sol_hist.deleted[0] != obj.solicitud_id)
        )
        if cambia_obra or liga_solicitud:
            pend.append((obj.obra_id, obj.user_id, obj.fecha, obj.solicitud_id, obj.company_id))


def _before_commit(session):
    if session.info.get(_BUSY_KEY) or not has_app_context():
        return
    if not session.info.get(_PENDING_KEY) and not any(
        _es_asignacion(o) for o in list(session.new) + list(session.dirty)
    ):
        return
    # Lo que aún no se ha volcado también cuenta (after_flush lo apunta).
    session.flush()
    pend = session.info.pop(_PENDING_KEY, None)
    if not pend:
        return
    session.info[_BUSY_KEY] = True
    try:
        try:
            with session.begin_nested():
                registrar_altas(pend, session=session)
        except Exception:
            logger.exception('Laboral: no se pudieron registrar las altas (la asignación se guarda igual)')
    finally:
        session.info[_BUSY_KEY] = False


def _es_asignacion(obj) -> bool:
    from app.models import Asignacion
    return isinstance(obj, Asignacion)


def _after_soft_rollback(session, previous_transaction):
    if not session.info.get(_BUSY_KEY):
        session.info.pop(_PENDING_KEY, None)


def install():
    for name, fn in (
        ('after_flush', _after_flush),
        ('before_commit', _before_commit),
        ('after_soft_rollback', _after_soft_rollback),
    ):
        if not event.contains(SASession, name, fn):
            event.listen(SASession, name, fn)


# ── Lógica ───────────────────────────────────────────────────────────────────

def _tabla_disponible(session) -> bool:
    from sqlalchemy import text
    try:
        return bool(session.execute(text(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_name = 'altas_laborales' LIMIT 1"
        )).scalar())
    except Exception:
        return False


def registrar_altas(items, *, session=None) -> list:
    """items: (obra_id, user_id, fecha, solicitud_id, company_id).
    Crea o amplía altas. Devuelve las altas NUEVAS (las que se avisan)."""
    from app import db
    from app.models import AltaLaboral, User
    from app.utils.timezone_utils import today_local

    session = session or db.session
    if not items or not _tabla_disponible(session):
        return []
    hoy = today_local()
    directas = None

    # Agrupar por (obra, persona, solicitud): rango de fechas.
    grupos = {}
    for obra_id, user_id, fecha, solicitud_id, company_id in items:
        if not obra_id or not user_id or not fecha or fecha < hoy:
            continue  # sin fecha o en el pasado: no hay nada que enviar ya
        if not solicitud_id:
            if directas is None:
                directas = altas_directas_activas()
            if not directas:
                continue
        k = (obra_id, user_id, solicitud_id)
        g = grupos.get(k)
        if g is None:
            grupos[k] = {'ini': fecha, 'fin': fecha, 'company_id': company_id}
        else:
            g['ini'] = min(g['ini'], fecha)
            g['fin'] = max(g['fin'], fecha)
            g['company_id'] = g['company_id'] or company_id
    if not grupos:
        return []

    nuevas = []
    margen = timedelta(days=_HUECO_MAX_DIAS)
    with session.no_autoflush:
        for (obra_id, user_id, solicitud_id), g in grupos.items():
            q = AltaLaboral.query.filter(
                AltaLaboral.obra_id == obra_id,
                AltaLaboral.user_id == user_id,
            )
            if solicitud_id:
                existente = q.filter(AltaLaboral.solicitud_id == solicitud_id).first()
                if existente is None:
                    # Una asignación suelta que luego se liga a la solicitud: se
                    # reaprovecha su línea en vez de crear otra para lo mismo.
                    existente = q.filter(
                        AltaLaboral.solicitud_id.is_(None),
                        AltaLaboral.fecha_fin >= g['ini'] - margen,
                        AltaLaboral.fecha_inicio <= g['fin'] + margen,
                    ).order_by(AltaLaboral.id.desc()).first()
                    if existente is not None:
                        existente.solicitud_id = solicitud_id
                        existente.origen = ORIGEN_SOLICITUD
            else:
                # Directa: se suma a cualquier alta cercana de esa persona en esa
                # obra (también a la de una solicitud: es la misma entrada).
                existente = q.filter(
                    AltaLaboral.fecha_fin >= g['ini'] - margen,
                    AltaLaboral.fecha_inicio <= g['fin'] + margen,
                ).order_by(AltaLaboral.id.desc()).first()
            if existente:
                existente.fecha_inicio = min(existente.fecha_inicio, g['ini'])
                existente.fecha_fin = max(existente.fecha_fin, g['fin'])
                if not existente.company_id and g['company_id']:
                    existente.company_id = g['company_id']
                session.add(existente)
                continue
            company_id = g['company_id']
            if not company_id:
                u = User.query.get(user_id)
                company_id = getattr(u, 'company_id', None) if u else None
            alta = AltaLaboral(
                obra_id=obra_id,
                user_id=user_id,
                company_id=company_id,
                solicitud_id=solicitud_id,
                origen=ORIGEN_SOLICITUD if solicitud_id else ORIGEN_DIRECTA,
                fecha_inicio=g['ini'],
                fecha_fin=g['fin'],
                estado=AltaLaboral.ESTADO_PENDIENTE,
            )
            session.add(alta)
            nuevas.append(alta)
    session.flush()
    # El correo sale con la tarea periódica (avisar_pendientes): enviarlo aquí,
    # dentro del commit de la asignación, mezclaría SMTP y transacción.
    return nuevas


def avisar_pendientes(limit: int = 200) -> int:
    """Encola/envía el correo de las altas aún no avisadas. Lo llama la tarea de
    Celery que vacía la cola de notificaciones (cada minuto, por tenant)."""
    from app import db
    from app.models import AltaLaboral
    from app.utils.timezone_utils import utc_now
    if not _tabla_disponible(db.session):
        return 0
    ahora = utc_now()
    altas = (
        AltaLaboral.query.filter(AltaLaboral.avisada_at.is_(None))
        .order_by(AltaLaboral.id.asc()).limit(limit).all()
    )
    n = 0
    for alta in altas:
        # Las de hace días (p. ej. el sistema estuvo parado) no se reenvían en
        # avalancha: siguen en la bandeja de Laboral.
        reciente = alta.created_at and (ahora - alta.created_at) <= timedelta(days=2)
        if reciente and alta.estado == AltaLaboral.ESTADO_PENDIENTE:
            try:
                _avisar(alta)
                n += 1
            except Exception:
                logger.exception('Laboral: no se pudo avisar del alta %s', alta.id)
                db.session.rollback()
                continue
        alta.avisada_at = ahora
    db.session.commit()
    return n


def _fmt(d):
    return d.strftime('%d/%m/%Y') if d else '—'


def _nombre(user):
    if not user:
        return '—'
    return f'{(user.name or "").strip()} {(user.lastname or "").strip()}'.strip() or '—'


def _enlace():
    path = '/admin/solicitudes?seccion=laboral'
    try:
        if has_request_context():
            from flask import url_for
            return url_for('admin.solicitudes_list', seccion='laboral', _external=True)
        from flask import g
        tenant = getattr(g, 'current_tenant', None)
        if tenant is None:
            return ''
        from app.services.signup_service import url_acceso_tenant
        return url_acceso_tenant(tenant, path)
    except Exception:
        return ''


def _avisar(alta):
    from app.services.i18n_service import translate
    from app.services.notification_dispatch_service import dispatch_localized

    obra = alta.obra
    obra_txt = f'{obra.codigo} · {obra.nombre}' if obra and obra.codigo else (obra.nombre if obra else '—')
    trabajador = _nombre(alta.trabajador)
    empresa = alta.company.nombre if alta.company and getattr(alta.company, 'nombre', None) else ''
    jefe = None
    if obra and obra.jefe_obra_id:
        from app.models import User
        jefe = User.query.get(obra.jefe_obra_id)
    fechas = _fmt(alta.fecha_inicio) if alta.fecha_inicio == alta.fecha_fin else \
        f'{_fmt(alta.fecha_inicio)} – {_fmt(alta.fecha_fin)}'
    enlace = _enlace()

    def subject(loc):
        return translate('Nueva asignación en {obra}: enviar documentación a la plataforma', loc, obra=obra_txt)

    def summary(loc):
        quien = f'{trabajador} ({empresa})' if empresa else trabajador
        return translate('{obra}: {trabajador}, desde el {fecha}', loc, obra=obra_txt, trabajador=quien,
                         fecha=_fmt(alta.fecha_inicio))

    def body(loc):
        lineas = [
            translate('Ha habido una nueva asignación en la obra {obra}.', loc, obra=obra_txt),
            translate('Es necesario enviar la documentación del trabajador a la plataforma de acceso de la obra.', loc),
            '',
            f"{translate('Trabajador', loc)}: {trabajador}",
        ]
        if empresa:
            lineas.append(f"{translate('Empresa', loc)}: {empresa}")
        lineas.append(f"{translate('Fechas', loc)}: {fechas}")
        if jefe:
            lineas.append(f"{translate('Jefe de obra', loc)}: {_nombre(jefe)}")
        if alta.solicitud_id:
            lineas.append(f"{translate('Solicitud', loc)}: #{alta.solicitud_id}")
        else:
            lineas.append(translate('Origen: asignación directa en el planificador (sin solicitud).', loc))
        if enlace:
            lineas += ['', translate('Marcar como enviada en: {url}', loc, url=enlace)]
        return '\n'.join(lineas)

    dispatch_localized(
        EVENT_KEY, subject, body, summary_fn=summary,
        obra_id=alta.obra_id, worker_id=alta.user_id, company_id=alta.company_id,
    )


# ── Bandeja (pestaña Laboral) ────────────────────────────────────────────────

def contar_pendientes() -> int:
    from app import db
    from app.models import AltaLaboral
    if not _tabla_disponible(db.session):
        return 0
    try:
        return AltaLaboral.query.filter_by(estado=AltaLaboral.ESTADO_PENDIENTE).count()
    except Exception:
        db.session.rollback()
        return 0


def listar(estado: str = 'PENDIENTE', obra_id=None):
    from app import db
    from app.models import AltaLaboral
    if not _tabla_disponible(db.session):
        return []
    q = AltaLaboral.query
    if estado in (AltaLaboral.ESTADO_PENDIENTE, AltaLaboral.ESTADO_ENVIADA):
        q = q.filter(AltaLaboral.estado == estado)
    if obra_id:
        q = q.filter(AltaLaboral.obra_id == obra_id)
    if estado == AltaLaboral.ESTADO_PENDIENTE:
        q = q.order_by(AltaLaboral.fecha_inicio.asc(), AltaLaboral.id.asc())
    else:
        q = q.order_by(AltaLaboral.updated_at.desc(), AltaLaboral.id.desc())
    return q.limit(500).all()


def marcar(alta, enviada: bool, actor) -> None:
    from app.models import AltaLaboral
    from app.utils.timezone_utils import utc_now
    if enviada:
        alta.estado = AltaLaboral.ESTADO_ENVIADA
        alta.enviada_por_id = getattr(actor, 'id', None)
        alta.enviada_at = utc_now()
    else:
        alta.estado = AltaLaboral.ESTADO_PENDIENTE
        alta.enviada_por_id = None
        alta.enviada_at = None
