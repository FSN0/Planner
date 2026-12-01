"""Avisos diarios de flota: «probablemente libres» y «varios vehículos en una obra»."""
from datetime import date, datetime, time

from sqlalchemy import text


def _schema(session, tenant):
    session.execute(text(f'SET search_path TO {tenant.schema_name}, public'))


def test_probablemente_libres_y_varios_por_obra(app, session, tenant_soltec, user_operario, user_jefe, obra_activa):
    from flask import g
    from app.models import Asignacion, AsignacionVehiculo, Festivo, RegistroFichaje, Vehiculo
    from app.services.vehicle_daily_insights_service import (
        obras_con_varios_vehiculos,
        vehiculos_sin_fichaje_ayer,
    )

    hoy = date(2026, 12, 1)       # martes
    ayer = date(2026, 11, 30)     # lunes
    with app.test_request_context('/', base_url='http://soltec.localhost:5000'):
        g.current_tenant = tenant_soltec
        _schema(session, tenant_soltec)
        Festivo.query.filter(Festivo.fecha.in_([hoy, ayer])).delete(synchronize_session=False)
        op_id, jefe_id, obra_id = user_operario.id, user_jefe.id, obra_activa.id
        v1 = Vehiculo(nombre='Furgo 1', matricula='INS-0001', active=True)
        v2 = Vehiculo(nombre='Furgo 2', matricula='INS-0002', active=True)
        session.add_all([v1, v2])
        session.flush()
        # Ayer: operario con v1 NO fichó; jefe con v2 sí fichó.
        session.add_all([
            AsignacionVehiculo(vehiculo_id=v1.id, user_id=op_id, fecha=ayer),
            AsignacionVehiculo(vehiculo_id=v2.id, user_id=jefe_id, fecha=ayer),
            RegistroFichaje(user_id=jefe_id, fecha=ayer, obra_real_id=obra_id,
                            check_in=datetime.combine(ayer, time(7, 0)), estado='Correcto'),
        ])
        # Hoy: los dos coches en la misma obra.
        session.add_all([
            AsignacionVehiculo(vehiculo_id=v1.id, user_id=op_id, fecha=hoy),
            AsignacionVehiculo(vehiculo_id=v2.id, user_id=jefe_id, fecha=hoy),
            Asignacion(user_id=op_id, obra_id=obra_id, fecha=hoy),
            Asignacion(user_id=jefe_id, obra_id=obra_id, fecha=hoy),
        ])
        session.commit()

        prob = vehiculos_sin_fichaje_ayer(hoy)
        assert prob['fecha'] == ayer
        ids = [i['vehiculo_id'] for i in prob['lista']]
        assert v1.id in ids and v2.id not in ids
        item = next(i for i in prob['lista'] if i['vehiculo_id'] == v1.id)
        assert item['asignado_hoy'] is True

        varios = obras_con_varios_vehiculos(hoy)
        fila = next(o for o in varios if o['obra_id'] == obra_id)
        assert {v['vehiculo_id'] for v in fila['vehiculos']} == {v1.id, v2.id}


def test_sin_fichajes_ese_dia_no_deduce_nada(app, session, tenant_soltec, user_operario):
    from flask import g
    from app.models import AsignacionVehiculo, RegistroFichaje, Vehiculo
    from app.services.vehicle_daily_insights_service import vehiculos_sin_fichaje_ayer

    hoy = date(2026, 12, 9)
    ayer = date(2026, 12, 7)  # lunes; el martes 8 es festivo nacional
    with app.test_request_context('/', base_url='http://soltec.localhost:5000'):
        g.current_tenant = tenant_soltec
        _schema(session, tenant_soltec)
        RegistroFichaje.query.filter(RegistroFichaje.fecha.in_([ayer, date(2026, 12, 8)])).delete(synchronize_session=False)
        v = Vehiculo(nombre='Furgo 3', matricula='INS-0003', active=True)
        session.add(v)
        session.flush()
        session.add(AsignacionVehiculo(vehiculo_id=v.id, user_id=user_operario.id, fecha=date(2026, 12, 8)))
        session.commit()
        assert vehiculos_sin_fichaje_ayer(hoy)['lista'] == []
