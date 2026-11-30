"""Mensajes de error para el usuario (sin volcar excepciones técnicas en pantalla)."""
from __future__ import annotations

# Errores «de negocio»: su texto está pensado para el usuario (validaciones, permisos).
_NEGOCIO = (ValueError, PermissionError, LookupError)

GENERICO = 'No se pudo completar la acción. Inténtalo de nuevo; si se repite, avisa a soporte.'


def mensaje_error_usuario(exc: BaseException, contexto: str = '') -> str:
    """
    Texto para mostrar al usuario. Las validaciones se muestran tal cual; los fallos
    técnicos (SQL, red…) se registran con su traza y el usuario ve un mensaje claro.
    """
    if isinstance(exc, _NEGOCIO) and str(exc).strip():
        return str(exc)
    try:
        from flask import current_app
        current_app.logger.exception('Error en %s: %s', contexto or 'acción', exc)
    except Exception:
        pass
    try:
        from app.services.i18n_service import translate
        return translate(GENERICO)
    except Exception:
        return GENERICO
