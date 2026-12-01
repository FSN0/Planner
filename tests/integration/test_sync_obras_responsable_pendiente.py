"""Sync automática de obras: un responsable sin emparejar ya no bloquea la obra entera."""
from sqlalchemy import text


def test_obra_con_encargado_sin_resolver_se_crea_y_queda_pendiente(app, session, tenant_soltec, user_jefe, obra_activa, monkeypatch):
    from flask import g
    from app.models import Obra, SyncLog
    from app.services import sync_runner_service

    session.execute(text(f'SET search_path TO {tenant_soltec.schema_name}, public'))
    jefe_id, obra_id, obra_codigo = user_jefe.id, obra_activa.id, obra_activa.codigo
    diff = {
        'nuevas': [{
            'odoo_id': 880001, 'codigo': 'G99/001', 'nombre': 'Obra con encargado raro', 'cliente': 'Cliente',
            'fecha_inicio': '2026-08-06', 'estado': 'En Curso',
            'jefe_obra_id': jefe_id, 'warn_jefe': False,
            'encargado_id': None, 'warn_encargado': True, 'enc_odoo_raw': 'FULANO DESCONOCIDO',
        }],
        'actualizadas': [{
            'odoo_id': 880002, 'local_id': obra_id, 'codigo': obra_codigo or 'OA',
            'nombre': 'Nombre nuevo desde Odoo', 'cliente': '', 'estado': None,
            'jefe_obra_id': None, 'warn_jefe': True, 'jefe_odoo_raw': 'JEFE DESCONOCIDO',
            'encargado_id': None, 'warn_encargado': False,
        }],
        'sin_cambios': [], 'finalizadas': [], 'validadas_manual': [],
    }

    class FakeAdapter:
        def get_diff_obras(self):
            return diff

    with app.test_request_context('/', base_url='http://soltec.localhost:5000'):
        g.current_tenant = tenant_soltec
        session.execute(text(f'SET search_path TO {tenant_soltec.schema_name}, public'))
        jefe_antes = Obra.query.get(obra_id).jefe_obra_id
        monkeypatch.setattr(sync_runner_service, 'get_sync_adapter', lambda: FakeAdapter())
        res = sync_runner_service.run_auto_sync_obras()

        nueva = Obra.query.filter(Obra.external_ids['odoo'].astext == '880001').first()
        assert nueva is not None, 'la obra ya no se salta por el encargado'
        assert nueva.jefe_obra_id == jefe_id
        assert nueva.encargado_id is None

        existente = Obra.query.get(obra_id)
        assert existente.nombre == 'Nombre nuevo desde Odoo'
        assert existente.jefe_obra_id == jefe_antes, 'un jefe sin emparejar no borra el que había'

        log = SyncLog.query.filter_by(tipo='Obras').order_by(SyncLog.id.desc()).first()
        assert 'FULANO DESCONOCIDO' in log.detalles and 'JEFE DESCONOCIDO' in log.detalles
        assert log.estado == 'parcial'
        assert res['nuevos'] == 1 and res['actualizados'] == 1
