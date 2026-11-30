"""
v2.0 — Prueba de humo: las pantallas principales se pintan sin error 500.

No comprueba el contenido, solo que ninguna plantilla ni vista revienta
(errores de sintaxis Jinja, variables que faltan, imports rotos…).
"""
import pytest
from sqlalchemy import text

PANTALLAS = [
    '/admin/panel',
    '/admin/obras_detailed',
    '/admin/obras',
    '/admin/planificador',
    '/admin/personal',
    '/admin/vehiculos',
    '/admin/vehiculos?vista=parrilla',
    '/admin/vehiculos?show_inactive=1',
    '/admin/vehiculos/libres',
    '/admin/vehiculos/libres?todos=1',
    '/admin/vehiculos/nuevo',
    '/admin/solicitudes',
    '/admin/solicitudes?estado=todas',
    '/admin/solicitudes?seccion=vehiculos',
    '/admin/ausencias',
    '/admin/logs',
    '/admin/configuracion',
    '/admin/companies',
    '/notas/',
]


@pytest.mark.parametrize('ruta', PANTALLAS)
def test_pantalla_sin_error(authenticated_client, tenant_soltec, session, ruta):
    session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
    r = authenticated_client.get(ruta)
    assert r.status_code < 500, f'{ruta} → {r.status_code}'


def test_fichas_sin_error(authenticated_client, tenant_soltec, session, obra_activa, user_operario, company_subcontrata):
    from app.models import Vehiculo
    session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
    v = Vehiculo(nombre='Furgoneta prueba', matricula='0000TST', active=True)
    session.add(v)
    session.commit()
    for ruta in (
        f'/admin/obra_panel/{obra_activa.id}',
        f'/admin/worker_panel/{user_operario.id}',
        f'/admin/vehicle_panel/{v.id}',
        f'/admin/vehiculos/{v.id}/editar',
        f'/admin/company_panel/{company_subcontrata.id}',
        f'/admin/company/{company_subcontrata.id}/edit',
    ):
        r = authenticated_client.get(ruta)
        assert r.status_code < 500, f'{ruta} → {r.status_code}'


def test_pagina_404_legible_y_json_en_api(authenticated_client):
    """v2.0: el 404 es una página de la app (no la de Werkzeug) y la API responde JSON."""
    r = authenticated_client.get('/admin/esta-ruta-no-existe')
    assert r.status_code == 404
    assert 'No encontramos esta página' in r.get_data(as_text=True)
    r = authenticated_client.get('/api/v6/esta-ruta-no-existe')
    assert r.status_code == 404 and r.is_json and r.get_json()['ok'] is False
