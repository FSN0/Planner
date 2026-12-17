"""Navegador real: un jefe de obra pide personal «Cualquiera» desde el calendario de la obra.

Necesita Playwright + Chromium (imagen saas-test-e2e). Sin ellos, se salta.
"""
import threading
from datetime import timedelta

import pytest
from sqlalchemy import text

pw = pytest.importorskip('playwright.sync_api')

from app.models import Asignacion, Solicitud  # noqa: E402
from app.utils.timezone_utils import today_local  # noqa: E402

PUERTO = 5055


@pytest.fixture
def servidor(app):
    from werkzeug.serving import make_server
    srv = make_server('127.0.0.1', PUERTO, app, threaded=True)
    hilo = threading.Thread(target=srv.serve_forever, daemon=True)
    hilo.start()
    yield f'http://soltec.localhost:{PUERTO}'
    srv.shutdown()


@pytest.fixture
def pagina(servidor):
    with pw.sync_playwright() as p:
        nav = p.chromium.launch()
        ctx = nav.new_context(viewport={'width': 1400, 'height': 1000}, locale='es-ES')
        page = ctx.new_page()
        page.errores = []
        page.on('pageerror', lambda e: page.errores.append(str(e)))
        page.set_default_timeout(15000)
        yield page
        nav.close()


def _entrar_como_jefe(page, base, email='jefe@test.com', clave='jefe123'):
    page.goto(f'{base}/auth/login')
    page.fill('input[name="login"]', email)
    page.fill('input[name="secret"]', clave)
    page.click('form[method="POST"] button[type="submit"]')
    page.wait_for_load_state('networkidle')


def _abrir_panel_dia(page, base, obra_id, dia):
    page.goto(f'{base}/admin/obra_panel/{obra_id}')
    page.wait_for_function('typeof obraCalendarInstance !== "undefined" && obraCalendarInstance && obraCalendarInstance.calendar')
    page.evaluate(f"obraCalendarInstance.calendar.gotoDate('{dia}')")
    page.click(f'#obra-panel-calendar td.fc-day[data-date="{dia}"]')
    page.wait_for_selector('.univ-worker-row .select2-selection', state='visible')


def _elegir(page, fila, texto_busqueda, texto_opcion):
    filas = page.locator('.univ-worker-row')
    filas.nth(fila).locator('.select2-selection').click()
    page.locator('.select2-container--open .select2-search__field').fill(texto_busqueda)
    page.locator('.select2-results__option', has_text=texto_opcion).first.click()


def _anadir_fila(page):
    page.click('[id$="-add-worker"]')
    page.wait_for_function("document.querySelectorAll('.univ-worker-row').length >= 2")
    page.wait_for_timeout(300)  # select2 de la fila nueva se monta con setTimeout


def _guardar(page, nombre='guardado'):
    page.click('[id$="-save"]')
    page.wait_for_timeout(2500)
    page.screenshot(path=f'/shots/e2e_{nombre}_tras_guardar.png', full_page=True)
    # Tras guardar no debe quedar el borrador «NUEVA ASIGNACIÓN» en el calendario.
    assert page.evaluate("obraCalendarInstance.calendar.getEventById('ghost_block') === null")


def _laborable():
    d = today_local() + timedelta(days=2)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d.isoformat()


def _sp(session, tenant):
    session.execute(text(f'SET search_path TO {tenant.schema_name}'))


def test_dos_filas_cualquiera_piden_dos_personas(pagina, servidor, session, tenant_soltec,
                                                  obra_activa, user_jefe, user_admin):
    _sp(session, tenant_soltec)
    obra_id = obra_activa.id
    session.commit()
    dia = _laborable()
    _entrar_como_jefe(pagina, servidor)
    _abrir_panel_dia(pagina, servidor, obra_id, dia)

    _elegir(pagina, 0, 'cual', 'CUALQUIERA')
    _anadir_fila(pagina)
    _elegir(pagina, 1, 'cual', 'CUALQUIERA')  # antes no salía en la 2ª fila
    cantidad = pagina.locator('[id$="-quantity"]')
    assert cantidad.is_visible()
    assert cantidad.input_value() == '2'
    pagina.screenshot(path='/shots/e2e_dos_cualquiera.png', full_page=True)
    _guardar(pagina, 'dos_cualquiera')

    session.expire_all()
    _sp(session, tenant_soltec)
    sols = Solicitud.query.filter_by(obra_id=obra_id).all()
    assert len(sols) == 1, [(s.tipo, s.empleado_id, s.cantidad_solicitada) for s in sols]
    assert sols[0].empleado_id is None and sols[0].cantidad_solicitada == 2
    assert pagina.errores == []


def test_juan_mas_cualquiera(pagina, servidor, session, tenant_soltec, obra_activa,
                             user_jefe, user_admin, user_operario):
    _sp(session, tenant_soltec)
    obra_id, juan_id = obra_activa.id, user_operario.id
    session.commit()
    dia = _laborable()
    _entrar_como_jefe(pagina, servidor)
    _abrir_panel_dia(pagina, servidor, obra_id, dia)

    _elegir(pagina, 0, 'juan', 'Juan')
    _anadir_fila(pagina)
    _elegir(pagina, 1, 'cual', 'CUALQUIERA')
    assert pagina.locator('[id$="-quantity"]').input_value() == '1'
    pagina.screenshot(path='/shots/e2e_juan_cualquiera.png', full_page=True)
    _guardar(pagina, 'juan_cualquiera')

    session.expire_all()
    _sp(session, tenant_soltec)
    sols = Solicitud.query.filter_by(obra_id=obra_id).all()
    genericas = [s for s in sols if s.empleado_id is None]
    de_juan = [s for s in sols if s.empleado_id == juan_id]
    asign_juan = Asignacion.query.filter_by(obra_id=obra_id, user_id=juan_id).count()
    assert len(genericas) == 1 and genericas[0].cantidad_solicitada == 1, sols
    # Juan: solicitud o asignación directa, según el modo del jefe; pero no se pierde.
    assert de_juan or asign_juan, 'Juan no se ha pedido ni asignado'
    print('Juan ->', 'solicitud' if de_juan else 'asignación directa')
    assert pagina.errores == []


def test_admin_asigna_directo_a_una_persona(pagina, servidor, session, tenant_soltec, obra_activa,
                                            user_jefe, user_admin, user_operario):
    _sp(session, tenant_soltec)
    obra_id, juan_id = obra_activa.id, user_operario.id
    session.commit()
    dia = _laborable()
    _entrar_como_jefe(pagina, servidor, 'admin@test.com', 'admin123')
    _abrir_panel_dia(pagina, servidor, obra_id, dia)
    _elegir(pagina, 0, 'juan', 'Juan')
    assert not pagina.locator('[id$="-quantity"]').is_visible()
    _guardar(pagina, 'admin_directo')

    session.expire_all()
    _sp(session, tenant_soltec)
    assert Asignacion.query.filter_by(obra_id=obra_id, user_id=juan_id).count() >= 1
    assert Solicitud.query.filter_by(obra_id=obra_id).count() == 0
    assert pagina.errores == []
