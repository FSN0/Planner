"""v2.0 — Ausencias: borrar con conflictos y alcance de «mis ausencias»."""
from datetime import date, timedelta

import pytest
from sqlalchemy import text

from app.models import AusenciaConflicto, AusenciaPlanificada


def _ausencia(session, user_id, estado='aprobada'):
    d = date.today() + timedelta(days=10)
    a = AusenciaPlanificada(user_id=user_id, fecha_inicio=d, fecha_fin=d,
                            tipo='Vacaciones', estado=estado, origen='manual')
    session.add(a)
    session.flush()
    return a


def test_borrar_ausencia_con_conflicto(authenticated_client, tenant_soltec, session,
                                       user_admin, user_operario, obra_activa):
    session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
    a = _ausencia(session, user_operario.id)
    session.add(AusenciaConflicto(user_id=user_operario.id, fecha=a.fecha_inicio,
                                  obra_id=obra_activa.id, ausencia_id=a.id))
    session.commit()
    aid = a.id

    from app.services.leave_service import delete_manual_leave
    assert delete_manual_leave(aid, user_admin) is True

    session.expire_all()
    session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
    assert session.query(AusenciaPlanificada).get(aid) is None
    assert session.query(AusenciaConflicto).filter_by(ausencia_id=aid).count() == 0


def test_operario_no_cancela_ausencia_ajena(tenant_soltec, session, user_operario, user_jefe):
    session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
    ajena = _ausencia(session, user_jefe.id, estado='pendiente')
    session.commit()

    from app.services.leave_service import delete_manual_leave
    with pytest.raises(ValueError):
        delete_manual_leave(ajena.id, user_operario)


def test_solicitante_cancela_su_solicitud_de_vehiculo(tenant_soltec, session, user_jefe, user_operario):
    """v2.0: quien pide un coche puede retirar su solicitud abierta (como en personal)."""
    from datetime import date as _d, timedelta as _td
    from app.models import SolicitudVehiculo, Vehiculo
    from app.services.vehicle_solicitud_service import VehicleSolicitudService

    session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
    v = Vehiculo(nombre='Coche solicitud', matricula='1111SOL', active=True)
    session.add(v); session.flush()
    d = _d.today() + _td(days=5)
    sol = SolicitudVehiculo(accion='ASIGNAR', requested_by_id=user_jefe.id, empleado_id=user_operario.id,
                            vehiculo_id=v.id, fecha_inicio=d, fecha_fin=d, estado='PENDIENTE')
    session.add(sol); session.commit()

    with pytest.raises(ValueError):
        VehicleSolicitudService.cancelar_por_autor(sol, user_operario)
    VehicleSolicitudService.cancelar_por_autor(sol, user_jefe)
    assert sol.estado == 'CANCELADA'


def test_agenda_operario_muestra_obra_y_ausencia(tenant_soltec, session, user_operario, obra_activa, app):
    """v2.0: bloque «Hoy y próximos días» del calendario del operario."""
    from app.models import Asignacion
    from app.services.empleado_agenda_service import agenda_proximos_dias
    from app.utils.timezone_utils import today_local

    session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
    hoy = today_local()
    session.add(Asignacion(user_id=user_operario.id, obra_id=obra_activa.id, fecha=hoy))
    _ausencia(session, user_operario.id)  # dentro de 10 días: fuera de la ventana de 7
    session.commit()

    agenda = agenda_proximos_dias(user_operario)
    assert agenda and agenda[0]['es_hoy']
    assert agenda[0]['obras'][0]['nombre'] == obra_activa.nombre
    assert all(not d['ausencia'] for d in agenda)


def test_mini_agenda_obras_y_personas(tenant_soltec, session, user_operario, obra_activa, app):
    """v2.0: tiras «próximos días» de Obras/Personal/Tablero."""
    from app.models import Asignacion
    from app.services.mini_agenda_service import agenda_personas, dias_cabecera, ocupacion_obras
    from app.utils.timezone_utils import today_local

    session.execute(text(f"SET search_path TO {tenant_soltec.schema_name}"))
    hoy = today_local()
    session.add(Asignacion(user_id=user_operario.id, obra_id=obra_activa.id, fecha=hoy))
    a = _ausencia(session, user_operario.id)
    a.fecha_inicio = a.fecha_fin = hoy + timedelta(days=1)
    session.commit()

    dias = dias_cabecera(n=10)
    assert len(dias) == 10 and dias[0]['es_hoy']
    assert ocupacion_obras([obra_activa.id], dias)[obra_activa.id][hoy] == 1
    ag = agenda_personas([user_operario.id], dias)[user_operario.id]
    assert ag[hoy][0] == 'obra'
    assert ag[hoy + timedelta(days=1)][0] == 'ausente'
