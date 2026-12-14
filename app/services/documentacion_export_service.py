"""Exportar en un ZIP la documentación de una persona.

Dentro va una carpeta con su nombre y un fichero por documento, renombrado con
el nombre del requisito (no con el que puso quien lo subió), para que todas las
carpetas queden iguales. Se exporta lo que haya en ese momento: validado, por
validar o rechazado. Lo que falta sale en el índice.
"""
from __future__ import annotations

import os
import re
import tempfile
import unicodedata
import zipfile
from datetime import datetime

from app.models import DocumentoAporte, User
from app.services.documentacion_service import filas_persona, ruta_aporte, slots_de

_ESTADO_APORTE = {
    'validado': 'Validado',
    'subido': 'Por validar',
    'rechazado': 'Rechazado',
}
_ESTADO_FILA = {
    'ok': 'Validado',
    'por_caducar': 'Caduca pronto',
    'pendiente_validar': 'Por validar',
    'rechazado': 'Rechazado',
    'falta': 'Falta',
    'caducado': 'Caducado',
    'opcional_vacio': 'Opcional, sin entregar',
}
_MAX_NOMBRE = 120


def _limpio(texto: str) -> str:
    """Nombre válido en Windows, macOS y Linux. Conserva tildes y eñes."""
    texto = unicodedata.normalize('NFC', str(texto or ''))
    texto = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', '-', texto)
    texto = re.sub(r'\s+', ' ', texto).strip(' .-')
    return texto[:_MAX_NOMBRE].rstrip(' .-') or 'documento'


def nombre_persona(user: User) -> str:
    apellidos = (user.lastname or '').strip()
    nombre = (user.name or '').strip()
    completo = f'{apellidos}, {nombre}' if apellidos else nombre
    return _limpio(completo or f'Persona {user.id}')


def nombre_carpeta(user: User) -> str:
    base = f'{nombre_persona(user)} - Documentación'
    dni = (user.dni or '').strip().upper()
    if dni and not dni.startswith('PEND-'):
        base = f'{base} ({dni})'
    return _limpio(base)


def nombre_zip(user: User) -> str:
    return f'{nombre_carpeta(user)}.zip'


def _orden_tipos(user: User) -> list:
    """Tipos de la persona en el orden de la ficha (fase 1, fase 2, resto)."""
    filas = filas_persona(user)

    def clave(f):
        fase = int(f['tipo'].fase_contratacion or 0)
        return (fase if fase else 9, int(f['tipo'].orden or 100), f['tipo'].nombre or '')

    return sorted(filas, key=clave)


def _ext(aporte: DocumentoAporte, path: str) -> str:
    ext = os.path.splitext(aporte.archivo_path or path)[1].lower()
    return ext if ext and len(ext) <= 6 else ''


def construir_zip(user: User) -> tuple[str, int]:
    """Crea el ZIP en un fichero temporal. Devuelve (ruta, nº de ficheros).

    Quien llama debe borrar la ruta cuando acabe de enviarla.
    """
    carpeta = nombre_carpeta(user)
    filas = _orden_tipos(user)
    vigentes = (
        DocumentoAporte.query
        .filter_by(user_id=user.id, vigente=True)
        .order_by(DocumentoAporte.tipo_id, DocumentoAporte.slot, DocumentoAporte.id)
        .all()
    )
    por_tipo: dict[int, list[DocumentoAporte]] = {}
    for ap in vigentes:
        por_tipo.setdefault(ap.tipo_id, []).append(ap)

    # Tipos con fichero que ya no están en la lista de la persona (p. ej. quitados
    # después de subirlos): también se exportan, al final.
    tipos_en_filas = {f['tipo'].id for f in filas}
    sueltos = [ap.tipo for ap in vigentes if ap.tipo_id not in tipos_en_filas and ap.tipo]
    vistos = set()
    tipos = [f['tipo'] for f in filas]
    for t in sueltos:
        if t.id not in vistos:
            vistos.add(t.id)
            tipos.append(t)
    estado_fila = {f['tipo'].id: f.get('estado') for f in filas}

    fd, ruta = tempfile.mkstemp(prefix='doc_export_', suffix='.zip')
    os.close(fd)
    usados: set[str] = set()
    indice = [
        f'Documentación de {nombre_persona(user)}',
        f'DNI/NIE: {user.dni}' if user.dni and not str(user.dni).startswith('PEND-') else 'DNI/NIE: sin indicar',
        f'Exportado el {datetime.now().strftime("%d/%m/%Y %H:%M")}',
        '',
    ]
    n = 0
    try:
        with zipfile.ZipFile(ruta, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            for pos, tipo in enumerate(tipos, start=1):
                aportes = por_tipo.get(tipo.id) or []
                nombres_slot = {s['codigo']: s['nombre'] for s in slots_de(tipo)}
                linea_estado = _ESTADO_FILA.get(estado_fila.get(tipo.id) or '', '')
                if not aportes:
                    indice.append(f'{pos:02d}. {tipo.nombre}: {linea_estado or "Sin fichero"}')
                    continue
                for ap in aportes:
                    path = ruta_aporte(ap)
                    etiqueta = tipo.nombre
                    slot = (ap.slot or '').strip()
                    if slot:
                        etiqueta = f'{etiqueta} - {nombres_slot.get(slot, slot)}'
                    estado = _ESTADO_APORTE.get(ap.estado, ap.estado or '')
                    if not path:
                        indice.append(f'{pos:02d}. {etiqueta}: {estado}, pero el fichero no se encuentra')
                        continue
                    base = _limpio(f'{pos:02d} - {etiqueta}')
                    if ap.estado == 'rechazado':
                        base = _limpio(f'{base} (RECHAZADO)')
                    ext = _ext(ap, path)
                    nombre = f'{base}{ext}'
                    k = 2
                    while nombre.lower() in usados:
                        nombre = f'{base} ({k}){ext}'
                        k += 1
                    usados.add(nombre.lower())
                    zf.write(path, arcname=f'{carpeta}/{nombre}')
                    n += 1
                    extra = f', caduca el {ap.caduca_el.strftime("%d/%m/%Y")}' if ap.caduca_el else ''
                    indice.append(f'{pos:02d}. {etiqueta}: {estado}{extra} -> {nombre}')
            indice.append('')
            indice.append(f'{n} fichero(s).')
            zf.writestr(f'{carpeta}/00 - Índice.txt', '\r\n'.join(indice) + '\r\n')
    except Exception:
        try:
            os.remove(ruta)
        except OSError:
            pass
        raise
    return ruta, n
