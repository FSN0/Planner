"""Envío de SMS (de momento solo LabsMobile) con la configuración del tenant.

Claves en ConfiguracionGlobal:
- sms_modo: 'labsmobile' (envía de verdad) | 'simulado' (no envía; para pruebas)
- sms_labsmobile_url: endpoint de envío (POST JSON). Por defecto la API JSON
  clásica (https://api.labsmobile.com/json/send, usuario + token); también
  admite la REST (…/api/rest/sms).
- sms_labsmobile_usuario: usuario de la cuenta (si está vacío se usa X-Api-Key)
- sms_labsmobile_token: contraseña de API o API key (cifrada)
- sms_remitente: remitente alfanumérico (máx. 11 caracteres)

LabsMobile solo acepta llamadas desde IPs dadas de alta en su panel: hay que
registrar la IP pública del servidor.
"""
from __future__ import annotations

import base64
import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from urllib import error, request

from app.services.config_service import get_tenant_config, set_tenant_config

logger = logging.getLogger(__name__)

URL_POR_DEFECTO = 'https://api.labsmobile.com/json/send'
MODOS = ('labsmobile', 'simulado')
TIMEOUT = 20


class SmsError(Exception):
    pass


@dataclass
class SmsConfig:
    modo: str
    url: str
    usuario: str
    token: str
    remitente: str

    @property
    def configurado(self) -> bool:
        if self.modo == 'simulado':
            return True
        return self.modo == 'labsmobile' and bool(self.url and self.token)


@dataclass
class SmsEnviado:
    id: str | None
    simulado: bool
    destino: str


def remitente_valido(texto: str) -> str:
    limpio = unicodedata.normalize('NFKD', texto or '').encode('ascii', 'ignore').decode()
    limpio = re.sub(r'[^A-Za-z0-9]', '', limpio)
    return limpio[:11]


def get_config() -> SmsConfig:
    modo = (get_tenant_config('sms_modo', default='') or '').strip()
    return SmsConfig(
        modo=modo if modo in MODOS else '',
        url=(get_tenant_config('sms_labsmobile_url', default='') or URL_POR_DEFECTO).strip(),
        usuario=(get_tenant_config('sms_labsmobile_usuario', default='') or '').strip(),
        token=(get_tenant_config('sms_labsmobile_token', desencriptar=True, default='') or '').strip(),
        remitente=remitente_valido(get_tenant_config('sms_remitente', default='') or ''),
    )


def save_config(*, modo: str, url: str, usuario: str, token: str | None, remitente: str) -> None:
    modo = modo if modo in MODOS else ''
    set_tenant_config('sms_modo', modo)
    set_tenant_config('sms_labsmobile_url', (url or '').strip() or URL_POR_DEFECTO)
    set_tenant_config('sms_labsmobile_usuario', (usuario or '').strip())
    if token:  # vacío = no cambiar
        set_tenant_config('sms_labsmobile_token', token.strip(), encriptar=True)
    set_tenant_config('sms_remitente', remitente_valido(remitente))


def normalizar_telefono(raw: str, prefijo: str = '34') -> str:
    """Formato internacional sin '+': 34600111222. Lanza SmsError si no vale."""
    digitos = re.sub(r'\D', '', raw or '')
    if (raw or '').strip().startswith('+'):
        numero = digitos
    elif digitos.startswith('00'):
        numero = digitos[2:]
    elif len(digitos) == 9:
        numero = prefijo + digitos
    else:
        numero = digitos
    if not 10 <= len(numero) <= 15:
        raise SmsError('El teléfono no es válido. Revisa el número en la ficha.')
    if numero.startswith('34') and (len(numero) != 11 or numero[2] not in '67'):
        raise SmsError('Para el código hace falta un móvil español (empieza por 6 o 7).')
    return numero


def enmascarar(numero: str) -> str:
    n = re.sub(r'\D', '', numero or '')
    if len(n) < 6:
        return '***'
    return f'+{n[:2]} *** *** {n[-3:]}'


def _a_gsm(texto: str) -> str:
    """Quita tildes para que el SMS quepa en un mensaje GSM de 160 caracteres."""
    return unicodedata.normalize('NFKD', texto).encode('ascii', 'ignore').decode()


def enviar(telefono: str, mensaje: str, *, cfg: SmsConfig | None = None) -> SmsEnviado:
    cfg = cfg or get_config()
    destino = normalizar_telefono(telefono)
    texto = _a_gsm(mensaje)[:160]
    if not cfg.configurado:
        raise SmsError('El envío de SMS no está configurado. Un administrador debe hacerlo en Ajustes de firma.')
    if cfg.modo == 'simulado':
        logger.warning('[SMS simulado] a %s: %s', enmascarar(destino), texto)
        return SmsEnviado(id=None, simulado=True, destino=destino)

    if _es_api_rest(cfg.url):
        body = {'to': [destino], 'message': texto}
        if cfg.remitente:
            body['from'] = cfg.remitente
    else:
        # API JSON clásica (api.labsmobile.com/json/send): usuario + token.
        body = {'message': texto, 'recipient': [{'msisdn': destino}]}
        if cfg.remitente:
            body['tpoa'] = cfg.remitente
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
    if cfg.usuario:
        cred = base64.b64encode(f'{cfg.usuario}:{cfg.token}'.encode()).decode()
        headers['Authorization'] = f'Basic {cred}'
    else:
        headers['X-Api-Key'] = cfg.token
    req = request.Request(cfg.url, data=json.dumps(body).encode(), headers=headers, method='POST')
    try:
        with request.urlopen(req, timeout=TIMEOUT) as resp:
            status = resp.status
            raw = resp.read().decode('utf-8', 'replace')
    except error.HTTPError as exc:
        status = exc.code
        raw = exc.read().decode('utf-8', 'replace')
    except Exception as exc:
        logger.warning('SMS: sin conexión con el proveedor: %s', exc)
        raise SmsError('No se ha podido conectar con el proveedor de SMS. Inténtalo en un momento.') from exc
    return _interpretar(status, raw, destino)


def _es_api_rest(url: str) -> bool:
    return '/api/rest/' in (url or '')


def _interpretar(status: int, raw: str, destino: str) -> SmsEnviado:
    try:
        data = json.loads(raw or '{}')
    except ValueError:
        data = {}
    # API REST: 202 con result[].accepted
    for item in (data.get('result') or []) if isinstance(data, dict) else []:
        if isinstance(item, dict) and item.get('accepted'):
            return SmsEnviado(id=str(item.get('id') or '') or None, simulado=False, destino=destino)
    # API JSON clásica: {"code": "0", "subid": ...}
    if isinstance(data, dict) and str(data.get('code', '')).strip() == '0':
        return SmsEnviado(id=str(data.get('subid') or '') or None, simulado=False, destino=destino)
    detalle = ''
    if isinstance(data, dict):
        err = data.get('error') if isinstance(data.get('error'), dict) else {}
        detalle = err.get('description') or data.get('message') or ''
        for item in data.get('result') or []:
            if isinstance(item, dict) and isinstance(item.get('error'), dict):
                detalle = item['error'].get('description') or detalle
    logger.warning('SMS rechazado (HTTP %s): %s', status, (raw or '')[:300])
    if status in (401, 403):
        raise SmsError('El proveedor de SMS ha rechazado las credenciales o la IP del servidor.')
    raise SmsError(f'El proveedor de SMS no ha aceptado el envío{": " + detalle if detalle else ""}.')
