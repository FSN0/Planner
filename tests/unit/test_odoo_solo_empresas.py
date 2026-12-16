"""Tenant limitado a una empresa de un Odoo multiempresa (p. ej. Aplomo)."""
from app.sync.adapters.odoo_soltec import _SoloEmpresas


class _Falso:
    def __init__(self, sin_campo=()):
        self.llamadas = []
        self.sin_campo = set(sin_campo)

    def execute_kw(self, db, uid, pwd, model, method, args=None, kwargs=None):
        self.llamadas.append((model, method, args, kwargs))
        if method == 'fields_get':
            return {} if model in self.sin_campo else {'company_id': {}, 'employee_id': {},
                                                       'employee_company_id': {}, 'vehicle_id': {}}
        return []


def _dominio(falso, model):
    return [c for c in falso.llamadas if c[0] == model and c[1] != 'fields_get'][-1][2][0]


def test_filtra_busquedas_por_empresa():
    f = _Falso()
    m = _SoloEmpresas(f, [24])
    m.execute_kw('db', 1, 'x', 'hr.employee', 'search_read', [[('active', '=', True)]], {'fields': ['id']})
    assert _dominio(f, 'hr.employee') == [('active', '=', True), ['company_id', 'in', [24]]]
    m.execute_kw('db', 1, 'x', 'hr.attendance', 'search_read', [[('check_in', 'ilike', '2026%')]], {})
    assert _dominio(f, 'hr.attendance')[-1] == ['employee_id.company_id', 'in', [24]]
    m.execute_kw('db', 1, 'x', 'hr.leave', 'search_count', [['|', ('a', '=', 1), ('b', '=', 2)]], {})
    assert _dominio(f, 'hr.leave') == ['|', ('a', '=', 1), ('b', '=', 2), ['employee_company_id', 'in', [24]]]
    m.execute_kw('db', 1, 'x', 'fleet.vehicle.odometer', 'search', [[]], {})
    assert _dominio(f, 'fleet.vehicle.odometer') == [['vehicle_id.company_id', 'in', [24]]]


def test_sin_dominio_en_args_y_lecturas_por_id():
    f = _Falso()
    m = _SoloEmpresas(f, [24, 25])
    m.execute_kw('db', 1, 'x', 'bim.project', 'search_read', [], {'fields': ['id']})
    assert _dominio(f, 'bim.project') == [['company_id', 'in', [24, 25]]]
    m.execute_kw('db', 1, 'x', 'hr.employee', 'read', [[5]], {'fields': ['id']})
    assert f.llamadas[-1][2] == [[5]]  # read por id: sin tocar


def test_modelo_sin_mapa_o_sin_campo_no_se_toca():
    f = _Falso(sin_campo={'partner.attendance.contract'})
    m = _SoloEmpresas(f, [24])
    m.execute_kw('db', 1, 'x', 'res.partner.category', 'search_read', [[('name', 'ilike', 'sub')]], {})
    assert f.llamadas[-1][2] == [[('name', 'ilike', 'sub')]]
    m.execute_kw('db', 1, 'x', 'partner.attendance.contract', 'search_read', [[]], {})
    assert f.llamadas[-1][2] == [[]]


def test_si_no_se_puede_saber_el_campo_filtra_igual():
    class Roto(_Falso):
        def execute_kw(self, db, uid, pwd, model, method, args=None, kwargs=None):
            if method == 'fields_get':
                raise RuntimeError('caído')
            return super().execute_kw(db, uid, pwd, model, method, args, kwargs)
    f = Roto()
    m = _SoloEmpresas(f, [24])
    m.execute_kw('db', 1, 'x', 'hr.employee', 'search_read', [[]], {})
    assert _dominio(f, 'hr.employee') == [['company_id', 'in', [24]]]


def test_config_de_ids(app, monkeypatch):
    from app.sync.adapters import odoo_soltec
    for raw, esperado in (('24', [24]), ('24, 25;x 24', [24, 25]), ('', []), (None, [])):
        monkeypatch.setattr(odoo_soltec, 'get_tenant_config', lambda *a, _r=raw, **k: _r)
        assert odoo_soltec.get_odoo_company_ids() == esperado


def test_excluir_una_empresa():
    f = _Falso()
    m = _SoloEmpresas(f, [], excluir=[24])
    m.execute_kw('db', 1, 'x', 'hr.employee', 'search_read', [[('active', '=', True)]], {})
    assert _dominio(f, 'hr.employee') == [('active', '=', True), ['company_id', 'not in', [24]]]
    m.execute_kw('db', 1, 'x', 'hr.attendance', 'search_read', [[]], {})
    assert _dominio(f, 'hr.attendance') == [['employee_id.company_id', 'not in', [24]]]


def test_incluir_y_excluir_a_la_vez():
    f = _Falso()
    m = _SoloEmpresas(f, [1, 23], excluir=[24, 23])
    m.execute_kw('db', 1, 'x', 'bim.project', 'search', [[]], {})
    assert _dominio(f, 'bim.project') == [['company_id', 'in', [1, 23]], ['company_id', 'not in', [24]]]
