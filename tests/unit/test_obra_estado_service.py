"""Estados de obra y mapeo Odoo BIM."""
from app.services.obra_estado_service import (
    ESTADO_EN_CURSO,
    ESTADO_EN_GARANTIA,
    ESTADO_FINALIZADA,
    ESTADO_PENDIENTE,
    ESTADOS_PLANIFICABLES,
    map_odoo_bim_state_name,
    obra_estado_cerrado,
    obra_estado_planificable,
)


def test_map_odoo_bim_states():
    assert map_odoo_bim_state_name('Ejecución') == ESTADO_EN_CURSO
    assert map_odoo_bim_state_name('En Ejecucion') == ESTADO_EN_CURSO
    assert map_odoo_bim_state_name('Garantía') == ESTADO_EN_GARANTIA
    assert map_odoo_bim_state_name('En garantía') == ESTADO_EN_GARANTIA
    assert map_odoo_bim_state_name('Otro') == ESTADO_PENDIENTE


def test_planificable_incluye_garantia():
    assert obra_estado_planificable(ESTADO_EN_CURSO)
    assert obra_estado_planificable(ESTADO_EN_GARANTIA)
    assert not obra_estado_planificable(ESTADO_PENDIENTE)
    assert not obra_estado_planificable(ESTADO_FINALIZADA)
    assert ESTADO_EN_GARANTIA in ESTADOS_PLANIFICABLES


def test_cerrado():
    assert obra_estado_cerrado(ESTADO_FINALIZADA)
    assert not obra_estado_cerrado(ESTADO_EN_GARANTIA)


def test_map_odoo_contratados_y_previos_inicio():
    from app.services.obra_estado_service import (
        ESTADO_CONTRATADA,
        ESTADO_PRECONTRATADA,
        estado_para_obra_nueva,
        obra_estado_previo_inicio,
        odoo_state_es_previo_inicio,
    )
    assert map_odoo_bim_state_name('PRE-Contratado') == ESTADO_PRECONTRATADA
    assert map_odoo_bim_state_name('Contratado') == ESTADO_CONTRATADA
    # «No contratado» es un estado muerto: ni se trae ni cuenta como previo
    assert not odoo_state_es_previo_inicio('No contratado')
    assert map_odoo_bim_state_name('No contratado') == ESTADO_PENDIENTE
    assert obra_estado_previo_inicio(ESTADO_CONTRATADA)
    assert not obra_estado_previo_inicio(ESTADO_EN_CURSO)
    # Al crearse nuevas desde Odoo conservan su estado; Ejecución → Pendiente
    assert estado_para_obra_nueva(ESTADO_CONTRATADA) == ESTADO_CONTRATADA
    assert estado_para_obra_nueva(ESTADO_PRECONTRATADA) == ESTADO_PRECONTRATADA
    assert estado_para_obra_nueva(ESTADO_EN_CURSO) == ESTADO_PENDIENTE
    assert estado_para_obra_nueva(ESTADO_EN_GARANTIA) == ESTADO_EN_GARANTIA
