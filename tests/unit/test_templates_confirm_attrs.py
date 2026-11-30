"""
v2.0 — Regresión: `{{ x|tojson }}` dentro de un atributo HTML entre comillas
dobles (onclick="...", onsubmit="...") rompe el atributo, porque tojson emite
comillas dobles. El navegador descarta el manejador y, en los formularios con
confirmación, se enviaban SIN preguntar (eliminar usuario, entrar como, etc.).

Dentro de esos atributos hay que usar `|tojson|forceescape`.
"""
import glob
import os
import re

TEMPLATES = os.path.join(os.path.dirname(__file__), '..', '..', 'app', 'templates')
ATTR = re.compile(r'on[a-z]+="([^"]*)"', re.S)
TOJSON_SIN_ESCAPAR = re.compile(r'\|tojson(?!\|forceescape)\s*\}\}')


def test_tojson_en_atributos_de_evento_esta_escapado():
    malos = []
    for path in glob.glob(os.path.join(TEMPLATES, '**', '*.html'), recursive=True):
        with open(path, encoding='utf-8') as fh:
            html = fh.read()
        for m in ATTR.finditer(html):
            if TOJSON_SIN_ESCAPAR.search(m.group(1)):
                linea = html.count('\n', 0, m.start()) + 1
                malos.append(f'{os.path.relpath(path, TEMPLATES)}:{linea}')
    assert not malos, 'tojson sin |forceescape en atributo on*="": ' + ', '.join(malos)


# Variables con texto libre (nombres, etiquetas) entre comillas simples dentro de
# on*="": un apóstrofo en el dato («D'Angelo») rompe el JavaScript.
TEXTO_LIBRE_ENTRE_COMILLAS = re.compile(
    r"'[^']*\{\{\s*[\w.]*(name|lastname|nombre|label|apellidos)\b[^}]*\}\}[^']*'")


def test_texto_libre_en_atributos_de_evento_va_por_tojson():
    malos = []
    for path in glob.glob(os.path.join(TEMPLATES, '**', '*.html'), recursive=True):
        with open(path, encoding='utf-8') as fh:
            html = fh.read()
        for m in ATTR.finditer(html):
            if TEXTO_LIBRE_ENTRE_COMILLAS.search(m.group(1)):
                linea = html.count('\n', 0, m.start()) + 1
                malos.append(f'{os.path.relpath(path, TEMPLATES)}:{linea}')
    assert not malos, 'texto libre entre comillas simples en on*="": ' + ', '.join(malos)
