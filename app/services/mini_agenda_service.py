"""v2.0 — Mini-agendas de «próximos días» para listados (mismo lenguaje que la tira de Flota).

Todo en pocas consultas (una por tipo) para no penalizar listados de cientos de filas:
- ``dias_cabecera``: días con su etiqueta y si son laborables (sin fines de semana ni festivos).
- ``ocupacion_obras``: personas distintas asignadas por obra y día.
- ``agenda_personas``: por persona y día, si está en obra (y en cuál) o de ausencia.
"""
from datetime import timedelta

from sqlalchemy import distinct, func

from app.utils.timezone_utils import today_local

_LETRAS = ('L', 'M', 'X', 'J', 'V', 'S', 'D')


def dias_cabecera(desde=None, n=10):
    from app.models import Festivo
    desde = desde or today_local()
    hasta = desde + timedelta(days=n - 1)
    festivos = {f.fecha for f in Festivo.query.filter(Festivo.fecha >= desde, Festivo.fecha <= hasta).all()}
    hoy = today_local()
    return [
        {
            'fecha': d,
            'letra': _LETRAS[d.weekday()],
            'laborable': d.weekday() < 5 and d not in festivos,
            'es_hoy': d == hoy,
        }
        for d in (desde + timedelta(days=i) for i in range(n))
    ]


def ocupacion_obras(obra_ids, dias):
    """{obra_id: {fecha: nº personas}}"""
    from app.models import Asignacion
    from app import db
    if not obra_ids or not dias:
        return {}
    filas = (
        db.session.query(Asignacion.obra_id, Asignacion.fecha, func.count(distinct(Asignacion.user_id)))
        .filter(Asignacion.obra_id.in_(list(obra_ids)),
                Asignacion.fecha >= dias[0]['fecha'], Asignacion.fecha <= dias[-1]['fecha'])
        .group_by(Asignacion.obra_id, Asignacion.fecha)
        .all()
    )
    out = {}
    for oid, fecha, n in filas:
        out.setdefault(oid, {})[fecha] = n
    return out


def agenda_personas(user_ids, dias):
    """{user_id: {fecha: ('obra', 'S26/001 Nombre') | ('ausente', 'Vacaciones')}}"""
    from app.models import Asignacion, Obra
    from app import db
    from app.services.leave_service import build_leaves_by_user, leave_covering
    if not user_ids or not dias:
        return {}
    d0, d1 = dias[0]['fecha'], dias[-1]['fecha']
    out = {}
    filas = (
        db.session.query(Asignacion.user_id, Asignacion.fecha, Obra.codigo, Obra.nombre)
        .join(Obra, Obra.id == Asignacion.obra_id)
        .filter(Asignacion.user_id.in_(list(user_ids)), Asignacion.fecha >= d0, Asignacion.fecha <= d1)
        .all()
    )
    for uid, fecha, cod, nom in filas:
        out.setdefault(uid, {}).setdefault(fecha, ('obra', f'{cod or ""} {nom or ""}'.strip()))
    leaves = build_leaves_by_user(list(user_ids), d0, d1)
    for uid, lst in leaves.items():
        for d in dias:
            aus = leave_covering(lst, d['fecha'])
            if aus:
                out.setdefault(uid, {})[d['fecha']] = ('ausente', aus.tipo or 'Ausencia')
    return out


def ocupacion_empresa(company_id, dias):
    """{fecha: nº personas de la empresa asignadas} (subcontratas)."""
    from app.models import Asignacion, User
    from app import db
    if not company_id or not dias:
        return {}
    filas = (
        db.session.query(Asignacion.fecha, func.count(distinct(Asignacion.user_id)))
        .join(User, User.id == Asignacion.user_id)
        .filter(User.company_id == company_id,
                Asignacion.fecha >= dias[0]['fecha'], Asignacion.fecha <= dias[-1]['fecha'])
        .group_by(Asignacion.fecha)
        .all()
    )
    return dict(filas)


def celdas_agenda(dias, *, conteo=None, persona=None, unidad='personas'):
    """Celdas listas para pintar en la ficha (componente _entity_agenda.html).

    conteo: {fecha: n}  → barras con número (obra, empresa)
    persona: {fecha: ('obra'|'ausente', texto)} → estado por día (trabajador)
    """
    from app.services.i18n_service import translate
    celdas = []
    mx = max((conteo or {}).values() or [0]) or 1
    for d in dias:
        c = {'fecha': d['fecha'], 'letra': d['letra'], 'laborable': d['laborable'], 'es_hoy': d['es_hoy']}
        if conteo is not None:
            n = conteo.get(d['fecha'], 0)
            c.update(valor=n, nivel=(n / mx) if n else 0,
                     estado='con' if n else ('off' if not d['laborable'] else 'vacio'),
                     texto=f"{n} {translate(unidad)}")
        else:
            e = (persona or {}).get(d['fecha'])
            if e and e[0] == 'ausente':
                c.update(estado='ausente', valor='', texto=e[1])
            elif e:
                c.update(estado='obra', valor=(e[1].split(' ')[0] if e[1] else ''), texto=e[1])
            else:
                c.update(estado='off' if not d['laborable'] else 'libre', valor='',
                         texto=translate('No laborable') if not d['laborable'] else translate('Libre'))
        celdas.append(c)
    return celdas


def ocupacion_empresas(company_ids, dias):
    """{company_id: {fecha: nº personas}} en una sola consulta."""
    from app.models import Asignacion, User
    from app import db
    if not company_ids or not dias:
        return {}
    filas = (
        db.session.query(User.company_id, Asignacion.fecha, func.count(distinct(Asignacion.user_id)))
        .join(User, User.id == Asignacion.user_id)
        .filter(User.company_id.in_(list(company_ids)),
                Asignacion.fecha >= dias[0]['fecha'], Asignacion.fecha <= dias[-1]['fecha'])
        .group_by(User.company_id, Asignacion.fecha)
        .all()
    )
    out = {}
    for cid, fecha, n in filas:
        out.setdefault(cid, {})[fecha] = n
    return out
