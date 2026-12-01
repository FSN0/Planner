"""Fichaje en un proyecto de Odoo que el planner aún no tiene → se traen las obras antes."""
from datetime import timedelta

from sqlalchemy import text


def _ctx(app, session, tenant):
    from flask import g
    ctx = app.test_request_context('/', base_url='http://soltec.localhost:5000')
    ctx.push()
    g.current_tenant = tenant
    session.execute(text(f'SET search_path TO {tenant.schema_name}, public'))
    return ctx


def test_trae_obras_si_falta_y_respeta_la_espera(app, session, tenant_soltec, obra_activa, monkeypatch):
    from app.models import Obra, SyncLog
    from app.services import sync_runner_service, sync_service
    from app.utils.timezone_utils import utc_now

    ctx = _ctx(app, session, tenant_soltec)
    try:
        llamadas = []
        monkeypatch.setattr(sync_runner_service, 'run_auto_sync_obras', lambda modo='': llamadas.append(modo))
        SyncLog.query.filter(SyncLog.tipo == 'Obras').delete()
        session.commit()

        # Obra conocida: no se sincroniza nada.
        conocida = Obra.query.get(obra_activa.id)
        ext = dict(conocida.external_ids or {})
        ext['odoo'] = '990001'
        conocida.external_ids = ext
        session.commit()
        sync_service._traer_obras_nuevas_si_faltan([{'obra_external_id': 990001}])
        assert llamadas == []

        # Proyecto desconocido: se lanza la sync de obras.
        sync_service._traer_obras_nuevas_si_faltan([{'obra_external_id': 990002}])
        assert len(llamadas) == 1

        # Con una sync de obras de hace 5 min, se espera.
        session.add(SyncLog(fecha=utc_now() - timedelta(minutes=5), tipo='Obras', modo='Automático',
                            nuevos=0, actualizados=0, finalizados=0, errores=0, detalles='x'))
        session.commit()
        sync_service._traer_obras_nuevas_si_faltan([{'obra_external_id': 990002}])
        assert len(llamadas) == 1
    finally:
        ctx.pop()
