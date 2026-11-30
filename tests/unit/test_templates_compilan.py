"""v2.0 — Todas las plantillas compilan (sintaxis Jinja).

Atrapa errores como `{{ _(\\'Texto\\') }}` o bloques mal cerrados antes de que
una pantalla dé error 500 en producción.
"""
import os

from jinja2 import Environment, FileSystemLoader

TEMPLATES = os.path.join(os.path.dirname(__file__), '..', '..', 'app', 'templates')


class _CualquierFiltro(dict):
    """Los filtros propios de la app (limpio, miles, format_dt…) se registran al crear la app;
    aquí solo se comprueba la sintaxis, así que cualquier nombre vale."""

    def __contains__(self, key):
        return True

    def __missing__(self, key):
        return lambda v, *a, **k: v

    def get(self, key, default=None):
        return self[key]


def test_todas_las_plantillas_compilan():
    env = Environment(loader=FileSystemLoader(TEMPLATES), extensions=['jinja2.ext.do', 'jinja2.ext.loopcontrols'])
    env.filters = _CualquierFiltro(env.filters)
    env.tests = _CualquierFiltro(env.tests)
    malos = []
    for root, _dirs, files in os.walk(TEMPLATES):
        for f in files:
            if not f.endswith(('.html', '.txt', '.xml', '.j2')):
                continue
            rel = os.path.relpath(os.path.join(root, f), TEMPLATES).replace(os.sep, '/')
            try:
                env.get_template(rel)
            except Exception as exc:  # noqa: BLE001
                malos.append(f'{rel}: {type(exc).__name__}: {exc}')
    assert not malos, '\n'.join(malos)
