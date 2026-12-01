"""set_tenant_config: upsert atómico (antes, dos altas simultáneas de la misma clave daban 500)."""
from sqlalchemy import text


def test_set_tenant_config_crea_actualiza_y_no_choca(app, session, tenant_soltec):
    from flask import g

    from app.models import ConfiguracionGlobal
    from app.services.config_service import get_tenant_config, set_tenant_config

    with app.test_request_context('/', base_url='http://soltec.localhost:5000'):
        g.current_tenant = tenant_soltec
        session.execute(text(f'SET search_path TO {tenant_soltec.schema_name}, public'))
        ConfiguracionGlobal.query.filter_by(clave='test_upsert').delete()
        session.commit()

        set_tenant_config('test_upsert', 'uno')
        assert get_tenant_config('test_upsert') == 'uno'

        # Simula la otra petición: la fila ya existe aunque esta sesión no la haya leído.
        session.execute(text("UPDATE configuracion_global SET valor = 'otro' WHERE clave = 'test_upsert'"))
        session.commit()
        set_tenant_config('test_upsert', 'dos')
        set_tenant_config('test_upsert', 'dos')
        assert get_tenant_config('test_upsert') == 'dos'
        assert ConfiguracionGlobal.query.filter_by(clave='test_upsert').count() == 1

        set_tenant_config('test_upsert_cifrado', 'secreto', encriptar=True)
        assert get_tenant_config('test_upsert_cifrado', desencriptar=True) == 'secreto'
