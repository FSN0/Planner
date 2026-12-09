"""Estados de obra (locales) y mapeo desde Odoo BIM.

Ciclo Soltec:
  Pre-contratada → Contratada → En Curso → En Garantía → Finalizada
  (Pendiente: obra local sin estado Odoo reconocible)

«Pre-contratada» y «Contratada» son obras que aún no han arrancado: se traen
de Odoo para prever personal (Inicio → «Próximos inicios») y salen atenuadas
en el planificador hasta su fecha de inicio.

«En Garantía» se planifica igual que «En Curso» (gente, flota, tablero…).
Solo deja de ser activa al pasar a Finalizada (o estados muertos equivalentes).
"""
from __future__ import annotations

ESTADO_PENDIENTE = 'Pendiente'
ESTADO_PRECONTRATADA = 'Pre-contratada'
ESTADO_CONTRATADA = 'Contratada'
ESTADO_EN_CURSO = 'En Curso'
ESTADO_EN_GARANTIA = 'En Garantía'
ESTADO_FINALIZADA = 'Finalizada'
ESTADO_PLANIFICADA = 'PLANIFICADA'  # legado puntual

ESTADOS_VALIDOS = (
    ESTADO_PENDIENTE,
    ESTADO_PRECONTRATADA,
    ESTADO_CONTRATADA,
    ESTADO_EN_CURSO,
    ESTADO_EN_GARANTIA,
    ESTADO_FINALIZADA,
)

# Aparecen en tablero / se puede asignar gente y coches
ESTADOS_PLANIFICABLES = frozenset({
    ESTADO_EN_CURSO,
    ESTADO_EN_GARANTIA,
    ESTADO_PLANIFICADA,
})

# Obras aún no iniciadas (contrato en marcha): previsión de personal
ESTADOS_PREVIOS_INICIO = frozenset({
    ESTADO_PRECONTRATADA,
    ESTADO_CONTRATADA,
})

ESTADOS_CERRADOS = frozenset({
    ESTADO_FINALIZADA,
    'Cerrada',
    'Cancelada',
    'FINALIZADA',
})


def normalize_estado(estado: str | None) -> str:
    return (estado or '').strip()


def obra_estado_planificable(estado: str | None) -> bool:
    return normalize_estado(estado) in ESTADOS_PLANIFICABLES


def obra_estado_previo_inicio(estado: str | None) -> bool:
    """True si la obra está pre-contratada o contratada (todavía sin arrancar)."""
    return normalize_estado(estado) in ESTADOS_PREVIOS_INICIO


def odoo_state_es_previo_inicio(state_name: str | None) -> bool:
    """Stages de Odoo que traemos para previsión: «PRE-Contratado» y «Contratado».

    Excluye «No contratado» (contiene la palabra pero es un estado muerto).
    """
    n = (state_name or '').strip().lower()
    if not n or n.startswith('no ') or 'contrat' not in n:
        return False
    return True


def estado_para_obra_nueva(estado_odoo_local: str | None) -> str:
    """Estado con el que se crea una obra que llega nueva de Odoo.

    Ejecución nueva → Pendiente (la oficina la activa). Garantía, Pre-contratada
    y Contratada se conservan tal cual.
    """
    e = normalize_estado(estado_odoo_local)
    if e == ESTADO_EN_GARANTIA or e in ESTADOS_PREVIOS_INICIO:
        return e
    return ESTADO_PENDIENTE


def obra_estado_cerrado(estado: str | None) -> bool:
    e = normalize_estado(estado)
    if not e:
        return False
    if e in ESTADOS_CERRADOS:
        return True
    return e.lower() in {'finalizada', 'cerrada', 'cancelada'}


def filter_obras_planificables(query):
    """Aplica filtro SQLAlchemy Obra.estado ∈ planificables."""
    from app.models import Obra
    return query.filter(Obra.estado.in_(list(ESTADOS_PLANIFICABLES)))


def map_odoo_bim_state_name(state_name: str | None) -> str:
    """Nombre de bim.project.state → estado local."""
    n = (state_name or '').strip().lower()
    if not n:
        return ESTADO_PENDIENTE
    if 'garant' in n:
        return ESTADO_EN_GARANTIA
    if 'ejecuci' in n:
        return ESTADO_EN_CURSO
    if odoo_state_es_previo_inicio(n):
        return ESTADO_PRECONTRATADA if n.startswith('pre') else ESTADO_CONTRATADA
    # Cualquier otro stage activo que hayamos pedido: no inventar Finalizada aquí
    return ESTADO_PENDIENTE
