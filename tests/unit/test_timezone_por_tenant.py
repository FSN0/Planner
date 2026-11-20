"""La zona horaria se cachea por tenant, no una sola vez por proceso."""
from unittest import mock

import pytest

from app.utils import timezone_utils as tz

pytestmark = pytest.mark.unit


class _Conf:
    def __init__(self, valor):
        self.valor = valor


def test_cache_por_esquema():
    tz.invalidate_app_timezone_cache()
    zonas = {'tenant_a': 'Europe/Paris', 'tenant_b': 'Atlantic/Canary'}
    actual = {'schema': 'tenant_a'}

    def fake_query_first():
        return _Conf(zonas[actual['schema']])

    with mock.patch.object(tz, '_current_schema_key', side_effect=lambda: actual['schema']), \
         mock.patch('app.models.ConfiguracionGlobal') as cg:
        cg.query.filter_by.return_value.first.side_effect = fake_query_first
        assert tz.get_app_timezone() == 'Europe/Paris'
        actual['schema'] = 'tenant_b'
        assert tz.get_app_timezone() == 'Atlantic/Canary'
        actual['schema'] = 'tenant_a'
        assert tz.get_app_timezone() == 'Europe/Paris'
    tz.invalidate_app_timezone_cache()
