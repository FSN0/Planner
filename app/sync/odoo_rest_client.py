"""Cliente para la API REST de Odoo (módulo ``ai_tools``, autenticación por token).

Expone ``execute_kw(db, uid, pwd, model, method, args, kwargs)`` con la misma
firma que ``xmlrpc.client.ServerProxy('/xmlrpc/2/object')`` para que el
adaptador pueda usarlo sin cambiar sus llamadas. ``db``, ``uid`` y ``pwd`` se
ignoran: la identidad la da el token.

La API limita ``search_read`` a 1000 registros por petición y trunca en
silencio, así que aquí se pagina hasta completar el ``limit`` pedido (o todo,
si no hay ``limit``).
"""
import json
import logging
import os
import socket
import time
from urllib import error, parse, request

logger = logging.getLogger(__name__)

API_PAGE_SIZE = 1000  # máximo que acepta el servidor por petición
_MAX_ROWS = 500000  # salvaguarda ante bucles infinitos de paginación
_RETRIES = 2
_RETRY_HTTP_CODES = {502, 503, 504}


class OdooApiError(Exception):
    def __init__(self, message, *, error_type=None, status_code=None):
        super().__init__(message)
        self.error_type = error_type
        self.status_code = status_code


class OdooRestClient:
    def __init__(self, base_url, token, timeout=None):
        self.base_url = (base_url or '').strip().rstrip('/')
        self.token = (token or '').strip()
        if timeout is None:
            timeout = float(os.environ.get('ODOO_RPC_TIMEOUT', '180'))
        self.timeout = timeout

    # ------------------------------------------------------------------ HTTP
    def _request(self, method, path, *, body=None, params=None):
        url = f'{self.base_url}/{path.lstrip("/")}'
        if params:
            url = f'{url}?{parse.urlencode(params)}'
        data = None
        headers = {
            'Authorization': f'Bearer {self.token}',
            'Accept': 'application/json',
        }
        if body is not None:
            data = json.dumps(body, default=str).encode('utf-8')
            headers['Content-Type'] = 'application/json'

        last_exc = None
        for attempt in range(_RETRIES + 1):
            req = request.Request(url, data=data, headers=headers, method=method)
            try:
                with request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read().decode('utf-8', errors='replace')
                    status = getattr(resp, 'status', 200)
                break
            except error.HTTPError as exc:
                raw = exc.read().decode('utf-8', errors='replace')
                status = exc.code
                if status in _RETRY_HTTP_CODES and attempt < _RETRIES:
                    last_exc = exc
                    time.sleep(1 + attempt * 2)
                    continue
                break
            except (error.URLError, socket.timeout, TimeoutError, ConnectionError) as exc:
                last_exc = exc
                if attempt < _RETRIES:
                    time.sleep(1 + attempt * 2)
                    continue
                raise OdooApiError(f'Sin conexión con la API de Odoo: {exc}') from exc
        else:  # pragma: no cover - el bucle siempre sale por break o raise
            raise OdooApiError(f'Sin conexión con la API de Odoo: {last_exc}')

        try:
            payload = json.loads(raw or '{}')
        except ValueError:
            raise OdooApiError(
                f'Respuesta no JSON de la API de Odoo (HTTP {status}): {raw[:300]}',
                status_code=status,
            )
        if not isinstance(payload, dict) or not payload.get('ok'):
            err = (payload or {}).get('error') if isinstance(payload, dict) else None
            err = err or {}
            raise OdooApiError(
                f"API Odoo [{err.get('type') or status}]: {err.get('message') or raw[:300]}",
                error_type=err.get('type'),
                status_code=status,
            )
        return payload.get('result')

    def _post(self, path, body):
        return self._request('POST', path, body=body)

    def _get(self, path, params=None):
        return self._request('GET', path, params=params)

    # ------------------------------------------------------------ Endpoints
    def ping(self):
        return self._get('ping')

    def search_read(self, model, domain=None, fields=None, offset=0, limit=None,
                    order=None, context=None):
        offset = int(offset or 0)
        wanted = int(limit) if limit else None

        if wanted is None or wanted > API_PAGE_SIZE:
            # Primero una página con el orden pedido (o el por defecto del
            # modelo, igual que XML-RPC). Si cabe entera, es el resultado.
            body = {
                'model': model, 'domain': domain or [],
                'limit': API_PAGE_SIZE, 'offset': offset,
            }
            if order:
                body['order'] = order
            if fields:
                body['fields'] = list(fields)
            if context:
                body['context'] = context
            result = self._post('search_read', body) or {}
            first = result.get('records') or []
            if len(first) < API_PAGE_SIZE:
                return first

        # Hay que paginar: orden estable para no repetir ni saltar registros.
        if not order:
            order = 'id asc'
        elif 'id' not in [p.strip().split(' ')[0] for p in order.split(',')]:
            order = f'{order}, id asc'

        rows = []
        while True:
            page = API_PAGE_SIZE
            if wanted is not None:
                page = min(page, wanted - len(rows))
                if page <= 0:
                    break
            body = {
                'model': model,
                'domain': domain or [],
                'limit': page,
                'offset': offset,
                'order': order,
            }
            if fields:
                body['fields'] = list(fields)
            if context:
                body['context'] = context
            result = self._post('search_read', body) or {}
            chunk = result.get('records') or []
            rows.extend(chunk)
            total = result.get('count')
            offset += len(chunk)
            if len(chunk) < page:
                break
            if isinstance(total, int) and offset >= total:
                break
            if len(rows) >= _MAX_ROWS:
                logger.warning('[Odoo API] search_read %s cortado en %s filas', model, len(rows))
                break
        return rows

    def search(self, model, domain=None, offset=0, limit=None, order=None, context=None):
        rows = self.search_read(model, domain, ['id'], offset=offset, limit=limit,
                                order=order, context=context)
        return [r['id'] for r in rows]

    def read(self, model, ids, fields=None, context=None):
        ids = [int(i) for i in (ids or [])]
        if not ids:
            return []
        out = []
        for i in range(0, len(ids), API_PAGE_SIZE):
            body = {'model': model, 'ids': ids[i:i + API_PAGE_SIZE]}
            if fields:
                body['fields'] = list(fields)
            if context:
                body['context'] = context
            out.extend(self._post('read', body) or [])
        return out

    def search_count(self, model, domain=None, context=None):
        body = {'model': model, 'domain': domain or []}
        if context:
            body['context'] = context
        return int(self._post('search_count', body) or 0)

    def fields_get(self, model, attributes=None):
        params = {'model': model}
        if attributes:
            params['attributes'] = json.dumps(list(attributes))
        return self._get('fields', params) or {}

    def write(self, model, ids, values, context=None):
        body = {'model': model, 'ids': [int(i) for i in ids], 'values': values}
        if context:
            body['context'] = context
        self._post('write', body)
        return True

    # ------------------------------------------- Compatibilidad con XML-RPC
    def execute_kw(self, _db, _uid, _pwd, model, method, args=None, kwargs=None):
        args = list(args or [])
        kw = dict(kwargs or {})
        ctx = kw.get('context')

        if method == 'search_read':
            domain = args[0] if args else kw.get('domain', [])
            fields = args[1] if len(args) > 1 else kw.get('fields')
            return self.search_read(
                model, domain, fields,
                offset=kw.get('offset', 0), limit=kw.get('limit'),
                order=kw.get('order'), context=ctx,
            )
        if method == 'search':
            domain = args[0] if args else kw.get('domain', [])
            return self.search(model, domain, offset=kw.get('offset', 0),
                               limit=kw.get('limit'), order=kw.get('order'), context=ctx)
        if method == 'read':
            ids = args[0] if args else kw.get('ids', [])
            fields = args[1] if len(args) > 1 else kw.get('fields')
            return self.read(model, ids, fields, context=ctx)
        if method == 'search_count':
            domain = args[0] if args else kw.get('domain', [])
            return self.search_count(model, domain, context=ctx)
        if method == 'fields_get':
            attributes = kw.get('attributes') or (args[1] if len(args) > 1 else None)
            return self.fields_get(model, attributes)
        if method == 'write':
            ids, values = args[0], args[1]
            return self.write(model, ids, values, context=ctx)
        raise OdooApiError(f'Método {method!r} no soportado por el cliente REST de Odoo')
