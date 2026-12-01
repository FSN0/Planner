"""Una sesión o cookie "recordarme" de un tenant no debe servir en otro.

Todos los subdominios firman con la misma SECRET_KEY, así que el aislamiento
depende de que el id de Flask-Login y la sesión lleven el tenant y se validen.
"""
from contextlib import contextmanager

import pytest
from flask import g, session as flask_session
from flask_login import current_user
from sqlalchemy import text

from app.models import load_user

pytestmark = [pytest.mark.integration, pytest.mark.multitenant, pytest.mark.auth]


def _sp(session, tenant):
    session.execute(text(f'SET search_path TO {tenant.schema_name}, public'))


@contextmanager
def _ctx(app, tenant):
    # El fixture `app` deja un app context abierto: la petición reutiliza su
    # `g`, así que hay que retirar current_tenant al salir o la limpieza del
    # fixture del tenant lo arrastra.
    with app.test_request_context('/', headers={'Host': f'{tenant.subdominio}.localhost:5000'}):
        try:
            yield
        finally:
            g.pop('current_tenant', None)
            g.pop('_login_user', None)


def test_get_id_lleva_el_tenant(app, session, tenant_soltec, user_admin):
    _sp(session, tenant_soltec)
    tid, uid = tenant_soltec.id, user_admin.id
    with _ctx(app, tenant_soltec):
        app.preprocess_request()
        session.execute(text(f'SET search_path TO {tenant_soltec.schema_name}'))
        assert user_admin.get_id() == f'{tid}:{uid}'


def test_remember_de_otro_tenant_no_carga_usuario(app, session, tenant_soltec, tenant_acme, user_admin):
    _sp(session, tenant_soltec)
    tid, uid = tenant_soltec.id, user_admin.id
    with _ctx(app, tenant_acme):
        app.preprocess_request()
        # Sin sesión (solo cookie remember_token): id con el tenant de soltec.
        assert load_user(f'{tid}:{uid}') is None


def test_remember_formato_antiguo_sin_sesion_no_carga(app, session, tenant_soltec, user_admin):
    _sp(session, tenant_soltec)
    uid = user_admin.id
    with _ctx(app, tenant_soltec):
        app.preprocess_request()
        assert 'tenant_id' not in flask_session
        assert load_user(str(uid)) is None


def test_formato_antiguo_con_sesion_del_mismo_tenant_sigue_valiendo(app, session, tenant_soltec, user_admin):
    _sp(session, tenant_soltec)
    tid, uid = tenant_soltec.id, user_admin.id
    with _ctx(app, tenant_soltec):
        flask_session['tenant_id'] = tid
        app.preprocess_request()
        session.execute(text(f'SET search_path TO {tenant_soltec.schema_name}'))
        user = load_user(str(uid))
        assert user is not None and user.id == uid


def test_id_con_tenant_correcto_carga(app, session, tenant_soltec, user_admin):
    _sp(session, tenant_soltec)
    tid, uid = tenant_soltec.id, user_admin.id
    with _ctx(app, tenant_soltec):
        app.preprocess_request()
        session.execute(text(f'SET search_path TO {tenant_soltec.schema_name}'))
        user = load_user(f'{tid}:{uid}')
        assert user is not None and user.id == uid


def test_sesion_de_otro_tenant_se_descarta(app, session, tenant_soltec, tenant_acme):
    _sp(session, tenant_soltec)
    tid = tenant_soltec.id
    with _ctx(app, tenant_acme):
        flask_session['tenant_id'] = tid
        flask_session['tour_admin_user_id'] = 1
        flask_session['impersonator_user_id'] = 1
        app.preprocess_request()
        assert 'tour_admin_user_id' not in flask_session
        assert 'impersonator_user_id' not in flask_session
        assert 'tenant_id' not in flask_session


def test_tour_volver_admin_sin_tenant_en_sesion_no_inicia_sesion(app, session, tenant_soltec, user_admin):
    from app.auth.routes import tour_volver_admin

    _sp(session, tenant_soltec)
    uid = user_admin.id
    with _ctx(app, tenant_soltec):
        app.preprocess_request()
        session.execute(text(f'SET search_path TO {tenant_soltec.schema_name}'))
        flask_session['tour_admin_user_id'] = uid  # sin tenant_id
        resp = tour_volver_admin()
        assert '/auth/login' in resp.headers['Location']
        assert not current_user.is_authenticated


def test_tour_volver_admin_mismo_tenant_restaura_admin(app, session, tenant_soltec, user_admin):
    from app.auth.routes import tour_volver_admin

    _sp(session, tenant_soltec)
    tid, uid = tenant_soltec.id, user_admin.id
    with _ctx(app, tenant_soltec):
        flask_session['tenant_id'] = tid
        flask_session['tour_admin_user_id'] = uid
        app.preprocess_request()
        session.execute(text(f'SET search_path TO {tenant_soltec.schema_name}'))
        resp = tour_volver_admin()
        assert '/auth/login' not in resp.headers['Location']
        assert current_user.is_authenticated and current_user.id == uid
