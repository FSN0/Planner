import xmlrpc.client
import logging
import os
import re
from app import db
from app.models import Obra, User, Company, Vehiculo
from app.sync.adapters.base import BaseSyncAdapter
from app.sync.odoo_rest_client import OdooApiError, OdooRestClient
from app.services.config_service import get_tenant_config
from app.services.odoo_employee_metadata import (
    department_label_from_odoo_m2o,
    import_fields_for_user,
    is_odoo_partner_link,
)

logger = logging.getLogger(__name__)

# Sin timeout, una conexión que Odoo/la red corta en silencio deja la llamada
# colgada para siempre y bloquea el worker de Celery (concurrency=1).
ODOO_RPC_TIMEOUT = float(os.environ.get('ODOO_RPC_TIMEOUT', '180'))


class _TimeoutTransport(xmlrpc.client.Transport):
    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = ODOO_RPC_TIMEOUT
        return conn


class _TimeoutSafeTransport(xmlrpc.client.SafeTransport):
    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = ODOO_RPC_TIMEOUT
        return conn


def _server_proxy(url):
    transport = _TimeoutSafeTransport() if url.lower().startswith('https') else _TimeoutTransport()
    return xmlrpc.client.ServerProxy(url, transport=transport)


def _omitido_import_context(local_user):
    ctx = import_fields_for_user(local_user)
    return {
        'departamento_importacion': ctx['departamento_importacion'],
        'departamento_registrado': ctx['departamento_registrado'],
        'import_source': ctx['import_source'],
        'import_source_label': ctx['import_source_label'],
        'odoo_model': ctx['odoo_model'],
        'odoo_vinculo': ctx['odoo_vinculo'],
    }


def get_odoo_api_token():
    return (
        get_tenant_config('odoo_api_token', desencriptar=True,
                          default=os.environ.get('ODOO_API_TOKEN', '')) or ''
    ).strip()


def get_odoo_connection_mode():
    """'api' (token, por defecto) o 'xmlrpc' (usuario/contraseña, respaldo)."""
    mode = (get_tenant_config('odoo_connection_mode', default='api') or 'api').strip()
    return 'xmlrpc' if mode == 'xmlrpc' else 'api'


def get_odoo_api_url(base_url=''):
    api_url = (
        get_tenant_config('odoo_api_url', default=os.environ.get('ODOO_API_URL', '')) or ''
    ).strip().rstrip('/')
    if not api_url and (base_url or '').startswith('http'):
        api_url = f"{base_url.rstrip('/')}/ai_tools/api/v1"
    return api_url



# Tenants que son solo una empresa de un Odoo multiempresa (p. ej. Aplomo dentro
# del Odoo de Soltec): config `odoo_company_ids` = "24" o "24,25". Toda búsqueda
# de estos modelos se limita a esas empresas. La API REST de Odoo ignora
# `allowed_company_ids` en el contexto, por eso se añade al dominio.
CAMPO_EMPRESA_POR_MODELO = {
    'hr.employee': 'company_id',
    'bim.project': 'company_id',
    'hr.attendance': 'employee_id.company_id',
    'partner.attendance': 'company_id',
    'partner.attendance.contract': 'company_id',
    'hr.leave': 'employee_company_id',
    'fleet.vehicle': 'company_id',
    'fleet.vehicle.odometer': 'vehicle_id.company_id',
    'tms.shipment': 'company_id',
    'res.partner': 'company_id',
}
_METODOS_CON_DOMINIO = ('search_read', 'search', 'search_count')


def _ids_de_config(clave: str) -> list[int]:
    raw = get_tenant_config(clave, default='') or ''
    if isinstance(raw, (list, tuple)):
        partes = raw
    else:
        partes = re.split(r'[\s,;]+', str(raw))
    ids = []
    for p in partes:
        try:
            n = int(str(p).strip())
        except (TypeError, ValueError):
            continue
        if n > 0 and n not in ids:
            ids.append(n)
    return ids


def get_odoo_company_ids() -> list[int]:
    """Empresas de Odoo que trae este tenant (vacío = todas)."""
    return _ids_de_config('odoo_company_ids')


def get_odoo_company_exclude_ids() -> list[int]:
    """Empresas de Odoo que este tenant NO trae (p. ej. Soltec excluye Aplomo)."""
    return _ids_de_config('odoo_company_exclude_ids')


class _SoloEmpresas:
    """Envuelve el cliente de Odoo y añade el filtro de empresa a las búsquedas."""

    def __init__(self, inner, company_ids, tenant_id=None, *, excluir=()):
        self._inner = inner
        self.company_ids = list(company_ids or [])
        self.excluir = [i for i in (excluir or []) if i not in self.company_ids]
        self._tenant_id = tenant_id
        self._campos = {}

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def _campo(self, model, cred):
        campo = CAMPO_EMPRESA_POR_MODELO.get(model)
        if not campo:
            return None
        if model not in self._campos:
            raiz = campo.split('.')[0]
            try:
                fg = self._inner.execute_kw(*cred, model, 'fields_get', [], {'attributes': ['type']}) or {}
            except Exception:
                fg = None
            # Si no se puede saber, se filtra igual: mejor no traer nada que traer de otra empresa.
            self._campos[model] = campo if (fg is None or raiz in fg) else None
            if fg is not None and raiz not in fg:
                logger.warning('[Odoo Adapter - Tenant %s] %s no tiene %s: sin filtro de empresa',
                               self._tenant_id, model, raiz)
        return self._campos[model]

    def execute_kw(self, db_name, uid, pwd, model, method, args=None, kwargs=None):
        args = list(args or [])
        kwargs = dict(kwargs or {})
        campo = self._campo(model, (db_name, uid, pwd)) if method in _METODOS_CON_DOMINIO else None
        if campo:
            hojas = []
            if self.company_ids:
                hojas.append([campo, 'in', self.company_ids])
            if self.excluir:
                # En Odoo, «not in» deja pasar también lo que no tiene empresa.
                hojas.append([campo, 'not in', self.excluir])
            if args:
                args[0] = list(args[0] or []) + hojas
            elif 'domain' in kwargs:
                kwargs['domain'] = list(kwargs['domain'] or []) + hojas
            else:
                args = [hojas]
        return self._inner.execute_kw(db_name, uid, pwd, model, method, args, kwargs)


class Adapter(BaseSyncAdapter):
    def __init__(self, tenant_id: int):
        super().__init__(tenant_id)
        
        self.url = (get_tenant_config('odoo_url', default=os.environ.get('ODOO_URL', '')) or '').strip()
        self.db_name = (get_tenant_config('odoo_db', default=os.environ.get('ODOO_DB', '')) or '').strip()
        self.user = (get_tenant_config('odoo_user', default=os.environ.get('ODOO_USER', '')) or '').strip()
        self.pwd = (get_tenant_config('odoo_password', desencriptar=True, default=os.environ.get('ODOO_PASSWORD', '')) or '').strip()

        self._emp_resolve_cache = {}

        # Conexión preferente: API REST con token (módulo ai_tools de Odoo).
        # Si no hay token, o el tenant fuerza 'xmlrpc', se usa usuario/contraseña.
        api_token = get_odoo_api_token()
        if api_token and get_odoo_connection_mode() != 'xmlrpc':
            self._init_rest_api(api_token)
            self._aplicar_filtro_empresas()
            return

        if not self.url or not self.url.startswith('http'):
            raise ValueError(
                "No hay ODOO_URL configurada para este inquilino. "
                "Guarda la URL en Integración Odoo (debe empezar por https://)."
            )

        self.connection_mode = 'xmlrpc'
        try:
            self.common = _server_proxy(f'{self.url}/xmlrpc/2/common')
            self.uid = self.common.authenticate(self.db_name, self.user, self.pwd, {})
            if not self.uid:
                raise ValueError("Credenciales de Odoo incorrectas para este inquilino.")
            self.models = _server_proxy(f'{self.url}/xmlrpc/2/object')
            self._emp_resolve_cache = {}
        except Exception as e:
            if "Credenciales de Odoo" in str(e):
                raise e
            raise ValueError(f"No se pudo establecer conexión XML-RPC: {str(e)}")
        self._aplicar_filtro_empresas()

    def _aplicar_filtro_empresas(self):
        self.odoo_company_ids = get_odoo_company_ids()
        self.odoo_company_exclude_ids = get_odoo_company_exclude_ids()
        if self.odoo_company_ids or self.odoo_company_exclude_ids:
            self.models = _SoloEmpresas(self.models, self.odoo_company_ids, self.tenant_id,
                                        excluir=self.odoo_company_exclude_ids)
            logger.info('[Odoo Adapter - Tenant %s] Empresas de Odoo: solo %s, sin %s',
                        self.tenant_id, self.odoo_company_ids or 'todas',
                        self.odoo_company_exclude_ids or 'ninguna')

    def _init_rest_api(self, api_token):
        api_url = get_odoo_api_url(self.url)
        if not api_url.startswith('http'):
            raise ValueError(
                "Hay token de la API de Odoo pero no hay URL. "
                "Configura ODOO_API_URL (https://.../ai_tools/api/v1)."
            )
        if api_url.startswith('http://'):
            # El servidor redirige http→https (301) y la redirección perdería el POST.
            api_url = 'https://' + api_url[len('http://'):]

        self.connection_mode = 'rest_api'
        self.models = OdooRestClient(api_url, api_token, timeout=ODOO_RPC_TIMEOUT)
        self.common = None
        self.pwd = ''
        try:
            info = self.models.ping() or {}
        except OdooApiError as e:
            if e.status_code in (401, 403):
                raise ValueError("Token de la API de Odoo incorrecto o revocado para este inquilino.")
            raise ValueError(f"No se pudo establecer conexión con la API de Odoo: {e}")
        user = info.get('user') or {}
        self.uid = user.get('id') or 0
        logger.info(
            "[Odoo Adapter - Tenant %s] Conectado por API REST (%s) como %s, acceso=%s",
            self.tenant_id, api_url, user.get('login') or user.get('name'), info.get('access_mode'),
        )

    def get_fichajes_diarios(self, fecha_str=None) -> list:
        import logging
        logger = logging.getLogger(__name__)
        from datetime import date
        
        if not fecha_str:
            fecha_str = date.today().strftime('%Y-%m-%d')
            
        domain = [('check_in', 'ilike', f'{fecha_str}%')]
        fichajes_estandarizados = []
        base_fields_int = ['employee_id', 'project_id', 'write_uid', 'check_in', 'check_out', 'note']
        base_fields_ext = ['partner_id', 'project_id', 'write_uid', 'check_in', 'check_out', 'note']

        # --- FICHAJES INTERNOS ---
        try:
            att_fields, metric_map, estado_field = self._attendance_read_fields(
                'hr.attendance', base_fields_int
            )
            att_int = self.models.execute_kw(
                self.db_name, self.uid, self.pwd, 
                'hr.attendance', 'search_read', 
                [domain], 
                {'fields': att_fields}
            )
            
            # Seguro contra respuestas malformadas de Odoo (típico de XML-RPC cuando falla)
            if not isinstance(att_int, list):
                logger.error(f"🚨 [Odoo Adapter - Tenant {self.tenant_id}] hr.attendance no devolvió una lista.")
                raise ConnectionError("Respuesta inválida de Odoo para fichajes internos.")

            for a in att_int:
                if a.get('employee_id'):
                    self._append_attendance_fichaje(
                        fichajes_estandarizados,
                        a,
                        actor_field='employee_id',
                        origen_modelo='hr.attendance',
                        fecha_str=fecha_str,
                        metric_map=metric_map,
                        estado_field=estado_field,
                    )
        except Exception as e:
            logger.error(f"🚨 [Odoo Adapter - Tenant {self.tenant_id}] CRÍTICO: Fallo de red en hr.attendance. Error: {str(e)}")
            raise e  # <- CRÍTICO: Lanzamos el error hacia arriba para abortar la sincronización de este tenant

        # --- FICHAJES SUBCONTRATAS ---
        try:
            att_fields_ext, metric_map_ext, estado_field_ext = self._attendance_read_fields(
                'partner.attendance', base_fields_ext
            )
            att_ext = self.models.execute_kw(
                self.db_name, self.uid, self.pwd, 
                'partner.attendance', 'search_read', 
                [domain], 
                {'fields': att_fields_ext}
            )
            
            if not isinstance(att_ext, list):
                logger.error(f"🚨 [Odoo Adapter - Tenant {self.tenant_id}] partner.attendance no devolvió una lista.")
                raise ConnectionError("Respuesta inválida de Odoo para fichajes de subcontratas.")

            for a in att_ext:
                if a.get('partner_id'):
                    self._append_attendance_fichaje(
                        fichajes_estandarizados,
                        a,
                        actor_field='partner_id',
                        origen_modelo='partner.attendance',
                        fecha_str=fecha_str,
                        metric_map=metric_map_ext,
                        estado_field=estado_field_ext,
                    )
        except Exception as e:
            logger.error(f"🚨 [Odoo Adapter - Tenant {self.tenant_id}] CRÍTICO: Fallo de red en partner.attendance. Error: {str(e)}")
            raise e  # <- CRÍTICO: Lanzamos el error hacia arriba

        return fichajes_estandarizados

    def _attendance_metric_field_map(self, model_name):
        """Resuelve nombres técnicos de UD, MOD, Total HH y MOE en Odoo."""
        cache = getattr(self, '_attendance_metric_cache', None)
        if cache is None:
            self._attendance_metric_cache = {}
            cache = self._attendance_metric_cache
        if model_name in cache:
            return cache[model_name]

        available = self._odoo_fields_get(model_name) or {}

        def _pick(*names, labels=()):
            labels_norm = {str(l).strip().lower() for l in labels}
            for name in names:
                if name in available:
                    return name
            for fname, meta in available.items():
                label = (meta.get('string') or '').strip().lower()
                if label in labels_norm:
                    return fname
            return None

        mapping = {
            'odoo_ud': _pick('ud', 'x_studio_ud', 'x_ud', labels=('ud', 'u d')),
            'odoo_mod': _pick('mod', 'x_studio_mod', 'x_mod', labels=('mod',)),
            'odoo_total_hh': _pick(
                'total_hh', 'total_h_h', 'x_studio_total_hh', 'x_studio_total_h_h',
                labels=('total hh', 'total h h', 'total_hh', 'total h.h'),
            ),
            'odoo_moe': _pick('moe', 'x_studio_moe', 'x_moe', labels=('moe', 'm o e')),
        }
        cache[model_name] = mapping
        return mapping

    def _estado_fichaje_field(self, model_name: str):
        """Campo cuyo desplegable parece borrador / validado / facturado.

        En Soltec el statusbar vive en partner.attendance.state (subcontratas).
        hr.attendance de internos no lo tiene.
        """
        import logging
        logger = logging.getLogger(__name__)
        cache = getattr(self, '_estado_fichaje_cache', None)
        if cache is None:
            cache = {}
            self._estado_fichaje_cache = cache
        if model_name in cache:
            return cache[model_name]

        # Fijo y conocido: partner.attendance.state
        if model_name == 'partner.attendance':
            available = self._odoo_fields_get(model_name) or {}
            if 'state' in available:
                logger.info('Odoo partner.attendance: campo estado fichaje = state')
                cache[model_name] = 'state'
                return 'state'
            # Por si Studio lo renombró
            for alt in ('x_studio_state', 'x_estado', 'estado', 'status'):
                if alt in available:
                    logger.info('Odoo partner.attendance: campo estado fichaje = %s', alt)
                    cache[model_name] = alt
                    return alt

        from app.services.compliance_rules import (
            campo_estado_parece_fichaje,
            normalizar_estado_odoo,
            score_campo_estado_fichaje,
        )
        available = self._odoo_fields_get(model_name) or {}
        priority = (
            'state',
            'x_studio_state',
            'x_studio_estado',
            'x_studio_status',
            'x_estado_fichaje',
            'x_estado',
            'estado_fichaje',
            'estado',
            'status',
            'x_status',
        )

        best_name = None
        best_score = -1
        for name, meta in available.items():
            if not isinstance(meta, dict):
                continue
            label = (meta.get('string') or '').strip().lower()
            tipo = (meta.get('type') or '').lower()
            label_ok = label in (
                'estado', 'status', 'state', 'estado fichaje',
                'estado del fichaje', 'statusbar', 'estado odoo',
            )
            if label_ok and tipo in ('selection', 'char', 'text', ''):
                score = max(score_campo_estado_fichaje(name, meta), 2)
            elif not campo_estado_parece_fichaje(name, meta):
                continue
            else:
                score = score_campo_estado_fichaje(name, meta)
            boost = 0
            if name in priority:
                boost = 10 - priority.index(name)
            total = score * 100 + boost
            if total > best_score:
                best_score = total
                best_name = name

        if not best_name:
            for name in priority:
                meta = available.get(name)
                if not isinstance(meta, dict):
                    continue
                tipo = (meta.get('type') or '').lower()
                if tipo and tipo not in ('selection', 'char', 'text'):
                    continue
                best_name = name
                break

        if not best_name:
            sel_fields = [
                n for n, m in available.items()
                if isinstance(m, dict) and (m.get('type') or '') == 'selection'
            ][:25]
            if sel_fields:
                try:
                    rows = self.models.execute_kw(
                        self.db_name, self.uid, self.pwd,
                        model_name, 'search_read',
                        [[]],
                        {'fields': sel_fields, 'limit': 8, 'order': 'id desc'},
                    ) or []
                    hits = {}
                    for row in rows:
                        for fname in sel_fields:
                            got = normalizar_estado_odoo(row.get(fname))
                            if got:
                                hits.setdefault(fname, set()).add(got)
                    ranked = sorted(
                        ((len(states), name) for name, states in hits.items()),
                        reverse=True,
                    )
                    if ranked and ranked[0][0] >= 1:
                        best_name = ranked[0][1]
                except Exception as exc:
                    logger.debug(
                        'Odoo %s: no se pudo muestrear selection para estado: %s',
                        model_name, exc,
                    )

        if best_name:
            logger.info('Odoo %s: campo estado fichaje = %s', model_name, best_name)
        elif model_name == 'hr.attendance':
            # Esperado en Soltec: el statusbar solo está en partner.attendance
            logger.debug(
                'Odoo hr.attendance: sin campo estado (normal; solo partner.attendance.state)'
            )
        else:
            sel_names = sorted(
                n for n, m in available.items()
                if isinstance(m, dict) and (m.get('type') or '') == 'selection'
            )
            logger.warning(
                'Odoo %s: no se encontró campo estado draft/validated/invoiced. selections=%s',
                model_name, sel_names[:30],
            )
        cache[model_name] = best_name
        return best_name

    def _attendance_read_fields(self, model_name, base_fields):
        metric_map = self._attendance_metric_field_map(model_name)
        fields = list(base_fields)
        for odoo_field in metric_map.values():
            if odoo_field and odoo_field not in fields:
                fields.append(odoo_field)
        estado_field = self._estado_fichaje_field(model_name)
        if estado_field and estado_field not in fields:
            fields.append(estado_field)
        return fields, metric_map, estado_field

    def _odoo_numeric(self, raw):
        if raw in (None, False, ''):
            return None
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None

    def _extract_attendance_metrics(self, row, metric_map):
        metrics = {}
        for target_key, odoo_field in (metric_map or {}).items():
            if not odoo_field:
                metrics[target_key] = None
                continue
            metrics[target_key] = self._odoo_numeric(row.get(odoo_field))
        return metrics

    def _append_attendance_fichaje(
        self,
        dest,
        row,
        *,
        actor_field,
        origen_modelo,
        fecha_str,
        metric_map,
        estado_field=None,
    ):
        actor = row.get(actor_field)
        if not actor:
            return
        obra_id = row.get('project_id')[0] if row.get('project_id') else None
        modificado_por = row.get('write_uid')[1] if row.get('write_uid') else 'RRHH Odoo'
        item = {
            'registro_external_id': str(row['id']),
            'origen_modelo': origen_modelo,
            'empleado_external_id': str(actor[0]),
            'obra_external_id': str(obra_id) if obra_id else None,
            'fecha': fecha_str,
            'check_in': row.get('check_in'),
            'check_out': row.get('check_out'),
            'autor': modificado_por,
            'note': row.get('note') if row.get('note') not in (False, None, '') else None,
        }
        item.update(self._extract_attendance_metrics(row, metric_map))
        if estado_field:
            from app.services.compliance_rules import normalizar_estado_odoo
            raw = row.get(estado_field)
            item['estado_odoo'] = normalizar_estado_odoo(raw)
            if item['estado_odoo'] is None and raw not in (None, False, ''):
                import logging
                logging.getLogger(__name__).warning(
                    'estado_odoo no normalizado en %s.%s=%r',
                    origen_modelo, estado_field, raw,
                )
            elif origen_modelo == 'partner.attendance' and item.get('estado_odoo'):
                import logging
                logging.getLogger(__name__).debug(
                    'partner.attendance id=%s state=%r → %s',
                    row.get('id'), raw, item['estado_odoo'],
                )
        dest.append(item)

    def get_leaves(self, date_from=None, date_to=None) -> list:
        """Sincroniza hr.leave (todos los tipos: vacaciones, bajas, puentes, permisos…)."""
        import logging
        from datetime import date, timedelta

        logger = logging.getLogger(__name__)
        if not date_from:
            date_from = (date.today() - timedelta(days=30)).isoformat()
        if not date_to:
            date_to = (date.today() + timedelta(days=400)).isoformat()

        # Solo ausencias validadas en Odoo (aprobadas). Borradores/confirm no interesan.
        domain = [
            ('state', '=', 'validate'),
            '|',
            '&',
            ('request_date_from', '<=', date_to),
            ('request_date_to', '>=', date_from),
            '&',
            ('date_from', '<=', f'{date_to} 23:59:59'),
            ('date_to', '>=', f'{date_from} 00:00:00'),
        ]
        fields = [
            'id', 'name', 'state', 'employee_id', 'holiday_status_id',
            'request_date_from', 'request_date_to', 'date_from', 'date_to',
            'number_of_days', 'create_date', 'write_date',
        ]
        state_map = {
            'validate': 'aprobada',
        }

        try:
            rows = self.models.execute_kw(
                self.db_name, self.uid, self.pwd,
                'hr.leave', 'search_read',
                [domain],
                {'fields': fields, 'limit': 5000},
            )
        except Exception as e:
            logger.error(
                f"[Odoo Adapter - Tenant {self.tenant_id}] Fallo hr.leave: {e}"
            )
            raise

        if not isinstance(rows, list):
            raise ConnectionError("Respuesta inválida de Odoo para hr.leave.")

        leaves = []
        for row in rows:
            emp = row.get('employee_id')
            if not emp:
                continue
            htype = row.get('holiday_status_id')
            tipo_name = htype[1] if isinstance(htype, (list, tuple)) else (htype or 'Ausencia')
            tipo_id = str(htype[0]) if isinstance(htype, (list, tuple)) else None

            fecha_inicio = row.get('request_date_from')
            fecha_fin = row.get('request_date_to')
            if not fecha_inicio and row.get('date_from'):
                fecha_inicio = str(row['date_from'])[:10]
            if not fecha_fin and row.get('date_to'):
                fecha_fin = str(row['date_to'])[:10]
            if not fecha_inicio or not fecha_fin:
                continue

            leaves.append({
                'external_id': str(row['id']),
                'empleado_external_id': str(emp[0]),
                'tipo': tipo_name,
                'tipo_external_id': tipo_id,
                'estado': state_map.get(row.get('state'), 'aprobada'),
                'fecha_inicio': fecha_inicio,
                'fecha_fin': fecha_fin,
                'dias': row.get('number_of_days'),
                'descripcion': row.get('name') or None,
                'odoo_create_date': self._odoo_text(row.get('create_date')) or None,
                'odoo_write_date': self._odoo_text(row.get('write_date')) or None,
            })
        return leaves

    def _odoo_text(self, value):
        """Odoo XML-RPC usa False para char/date vacíos; no son strings."""
        if value in (None, False):
            return ''
        return str(value).strip()

    def _odoo_date(self, value):
        text = self._odoo_text(value)
        return text[:10] if text else None

    def _bim_state_ids_by_keyword(self, *keywords):
        """Resuelve ids de bim.project.state cuyo name hace ilike a alguno de los keywords."""
        found = {}
        for kw in keywords:
            try:
                rows = self.models.execute_kw(
                    self.db_name, self.uid, self.pwd,
                    'bim.project.state', 'search_read',
                    [[('name', 'ilike', kw)]],
                    {'fields': ['id', 'name'], 'limit': 10},
                )
            except Exception as exc:
                logger.warning(
                    "[Odoo Adapter - Tenant %s] bim.project.state (%s): %s",
                    self.tenant_id, kw, exc,
                )
                continue
            if not isinstance(rows, list):
                continue
            for row in rows:
                rid = row.get('id')
                if rid is None:
                    continue
                found[int(rid)] = self._odoo_text(row.get('name'))
        return found

    def _bim_activos_domain(self):
        """Proyectos en Ejecución o Garantía (activos), más PRE-Contratado y
        Contratado (aún sin arrancar: previsión de personal)."""
        from app.services.obra_estado_service import odoo_state_es_previo_inicio

        # Histórico Soltec: state_id 6 ≈ Ejecución
        states = self._bim_state_ids_by_keyword('Ejecuci', 'Garant')
        if not states:
            states = {6: 'Ejecución'}
            logger.warning(
                "[Odoo Adapter - Tenant %s] Usando state_id=6 (fallback Ejecución)",
                self.tenant_id,
            )
        previos = {
            sid: name
            for sid, name in self._bim_state_ids_by_keyword('contrat').items()
            if odoo_state_es_previo_inicio(name)
        }
        states.update(previos)
        self._bim_state_name_by_id = states
        ids = list(states.keys())
        if len(ids) == 1:
            return [['state_id', '=', ids[0]], ['active', '=', True]]
        return [['state_id', 'in', ids], ['active', '=', True]]

    def _bim_ejecucion_domain(self):
        """Compat: dominio de obras activas Odoo (ejecución + garantía)."""
        return self._bim_activos_domain()

    def get_diff_obras(self):
        from app.services.obra_estado_service import (
            map_odoo_bim_state_name,
            obra_estado_cerrado,
            obra_estado_previo_inicio,
        )

        wanted = [
            'id', 'name', 'nombre', 'customer_id', 'date_ini', 'state_id',
            'nexecution_manager', 'encargado_obra', 'x_studio_encargado',
        ]
        available = self._odoo_fields_get('bim.project') or {}
        fields = [f for f in wanted if f == 'id' or f in available] or ['id', 'name']
        domain = self._bim_activos_domain()
        state_names = getattr(self, '_bim_state_name_by_id', {}) or {}
        try:
            odoo_obras = self.models.execute_kw(
                self.db_name, self.uid, self.pwd,
                'bim.project', 'search_read',
                [domain],
                {'fields': fields},
            )
        except Exception as exc:
            logger.error(
                "[Odoo Adapter - Tenant %s] search_read bim.project falló: %s",
                self.tenant_id, exc,
            )
            raise

        if not isinstance(odoo_obras, list):
            raise ConnectionError("Respuesta inválida de Odoo para bim.project.")

        diff = {'nuevas': [], 'actualizadas': [], 'sin_cambios': [], 'finalizadas': [], 'validadas_manual': []}
        active_odoo_ids = []

        for obra in odoo_obras:
            active_odoo_ids.append(obra['id'])
            raw_name = self._odoo_text(obra.get('name'))
            match = re.match(r'^([A-Z0-9]+/[0-9]+)', raw_name)
            if match:
                codigo_limpio = match.group(1)
            else:
                codigo_limpio = (raw_name.split(' ')[0] if raw_name else f"ODOO-{obra['id']}")[:20]

            nombre_limpio = self._odoo_text(obra.get('nombre')) or raw_name or codigo_limpio
            _, cliente_name = self._m2o_id_name(obra.get('customer_id'))
            cliente_name = self._odoo_text(cliente_name)

            jefe_field = obra.get('nexecution_manager')
            enc_field = obra.get('x_studio_encargado') or obra.get('encargado_obra')
            enc_as_partner = not bool(obra.get('x_studio_encargado'))
            jefe_id, warn_jefe = self._resolve_employee(jefe_field, as_partner=True)
            enc_id, warn_enc = self._resolve_employee(enc_field, as_partner=enc_as_partner)
            _, jefe_raw = self._m2o_id_name(jefe_field)
            _, enc_raw = self._m2o_id_name(enc_field)

            state_id_raw = obra.get('state_id')
            state_id = None
            state_name = ''
            if isinstance(state_id_raw, (list, tuple)) and state_id_raw:
                try:
                    state_id = int(state_id_raw[0])
                except (TypeError, ValueError):
                    state_id = None
                if len(state_id_raw) > 1:
                    state_name = self._odoo_text(state_id_raw[1])
            elif state_id_raw not in (None, False):
                try:
                    state_id = int(state_id_raw)
                except (TypeError, ValueError):
                    state_id = None
            if not state_name and state_id is not None:
                state_name = state_names.get(state_id, '')
            estado_local = map_odoo_bim_state_name(state_name)

            parsed_data = {
                'odoo_id': obra['id'],
                'codigo': codigo_limpio,
                'nombre': nombre_limpio,
                'cliente': cliente_name,
                'fecha_inicio': self._odoo_date(obra.get('date_ini')),
                'estado': estado_local,
                'odoo_state_name': state_name,
                'jefe_obra_id': jefe_id,
                'warn_jefe': warn_jefe,
                'encargado_id': enc_id,
                'warn_encargado': warn_enc,
                'jefe_odoo_raw': self._odoo_text(jefe_raw),
                'enc_odoo_raw': self._odoo_text(enc_raw),
                'cambios': {}
            }

            local_obra = Obra.query.filter(
                Obra.is_deleted.is_(False),
                (
                    (Obra.external_ids['odoo'].astext == str(obra['id'])) |
                    (Obra.codigo == codigo_limpio)
                ),
            ).first()

            if (
                local_obra
                and obra_estado_cerrado(local_obra.estado)
                and obra_estado_previo_inicio(estado_local)
            ):
                # Cerrada aquí y en Odoo vuelve a «contratado»: no la resucitamos
                # sola (podría ser un retroceso de stage en Odoo); queda tal cual.
                continue

            if local_obra:
                parsed_data['local_id'] = local_obra.id
                es_validacion_manual = False

                if warn_jefe and local_obra.jefe_obra_id:
                    warn_jefe = False
                    parsed_data['warn_jefe'] = False
                    jefe_id = local_obra.jefe_obra_id
                    parsed_data['jefe_obra_id'] = jefe_id
                    es_validacion_manual = True

                if warn_enc and local_obra.encargado_id:
                    warn_enc = False
                    parsed_data['warn_encargado'] = False
                    enc_id = local_obra.encargado_id
                    parsed_data['encargado_id'] = enc_id
                    es_validacion_manual = True

                if local_obra.nombre != parsed_data['nombre']: parsed_data['cambios']['Nombre'] = f"{local_obra.nombre} ➔ {parsed_data['nombre']}"
                if (local_obra.descripcion or '') != parsed_data['cliente']: parsed_data['cambios']['Cliente'] = f"{local_obra.descripcion} ➔ {parsed_data['cliente']}"
                local_fecha = str(local_obra.fecha_inicio) if local_obra.fecha_inicio else None
                if local_fecha != parsed_data['fecha_inicio']: parsed_data['cambios']['Fecha'] = f"{local_fecha} ➔ {parsed_data['fecha_inicio']}"
                if local_obra.jefe_obra_id != jefe_id and not warn_jefe: parsed_data['cambios']['Jefe Obra'] = "Actualizado desde Odoo"
                if local_obra.encargado_id != enc_id and not warn_enc: parsed_data['cambios']['Encargado'] = "Actualizado desde Odoo"
                if (local_obra.estado or '') != estado_local:
                    parsed_data['cambios']['Estado'] = f"{local_obra.estado} ➔ {estado_local}"

                ext_ids = local_obra.external_ids or {}
                if parsed_data['cambios'] or not ext_ids.get('odoo') or warn_jefe or warn_enc:
                    diff['actualizadas'].append(parsed_data)
                elif es_validacion_manual:
                    diff['validadas_manual'].append(parsed_data)
                else:
                    diff['sin_cambios'].append(parsed_data)
            else:
                diff['nuevas'].append(parsed_data)

        obras_locales_activas = Obra.query.filter(
            Obra.is_deleted.is_(False),
            Obra.external_ids.has_key('odoo'),
            Obra.estado != 'Finalizada',
        ).all()
        for local in obras_locales_activas:
            odoo_id_local = (local.external_ids or {}).get('odoo')
            if odoo_id_local in (None, '', False):
                continue
            try:
                odoo_id_int = int(odoo_id_local)
            except (TypeError, ValueError):
                continue
            if odoo_id_int not in active_odoo_ids:
                diff['finalizadas'].append({
                    'local_id': local.id,
                    'odoo_id': odoo_id_int,
                    'codigo': local.codigo,
                    'nombre': local.nombre,
                    'estado_anterior': local.estado
                })

        return diff
    
    def _odoo_read_active_map(self, model, ids, fields=None):
        """Lee registros aunque estén archivados. Devuelve {id: active_bool}."""
        ids = [int(i) for i in ids if i is not None]
        if not ids:
            return {}
        wanted = fields or ['id', 'active', 'name']
        try:
            rows = self.models.execute_kw(
                self.db_name, self.uid, self.pwd,
                model, 'search_read',
                [[['id', 'in', ids]]],
                {'fields': wanted, 'context': {'active_test': False}},
            ) or []
        except Exception as exc:
            logger.warning(
                "[Odoo Adapter - Tenant %s] No se pudo leer %s inactivos: %s",
                self.tenant_id, model, exc,
            )
            return {}
        out = {}
        for row in rows:
            rid = row.get('id')
            if rid is None:
                continue
            entry = {
                'active': bool(row.get('active', True)),
                'name': row.get('name') or '',
            }
            if 'department_id' in wanted:
                entry['department'] = department_label_from_odoo_m2o(
                    row.get('department_id'),
                )
            out[int(rid)] = entry
        return out

    def _users_with_odoo_link(self, *, externos=False):
        """Usuarios locales con external_ids.odoo (no soft-deleted).

        Internos: solo empresa propia (is_internal). Sin empresa no cuentan aquí
        (antes caían en internos por error y ensuciaban el preview).
        Externos: empresa no interna.
        """
        q = User.query.filter(
            User.is_deleted.is_(False),
            User.external_ids['odoo'].astext.isnot(None),
            User.external_ids['odoo'].astext != '',
        )
        users = q.all()
        result = []
        for u in users:
            is_interno = bool(u.company_rel and u.company_rel.is_internal)
            if externos:
                if u.company_rel and not u.company_rel.is_internal:
                    result.append(u)
            elif is_interno:
                result.append(u)
        return result

    def _append_desactivados_empleados(self, diff, seen_odoo_ids, seen_local_ids=None):
        """
        Baja solo si el vínculo Odoo apunta a un hr.employee archivado.
        Si no aparece en Odoo o sigue activo pero fuera del pull (p.ej. dpto),
        va a omitidos_decision para avisar — no baja silenciosa.

        Los vínculos por conciliación a contacto (res.partner) no entran aquí:
        no son empleados Odoo y no deben avisarse como «no encontrado».
        """
        seen_local_ids = seen_local_ids or set()
        desactivados = []
        omitidos_decision = list(diff.get('omitidos_decision') or [])
        candidatos = []
        for u in self._users_with_odoo_link(externos=False):
            if not u.active or u.id in seen_local_ids:
                continue
            if str(u.external_ids.get('odoo')) in seen_odoo_ids:
                continue
            # Conciliación a contacto Odoo: se trata como interno en la app,
            # pero el sync de hr.employee no le aplica.
            if is_odoo_partner_link(u):
                continue
            candidatos.append(u)
        odoo_ids = []
        for u in candidatos:
            try:
                odoo_ids.append(int(u.external_ids.get('odoo')))
            except (TypeError, ValueError):
                continue
        active_map = self._odoo_read_active_map(
            'hr.employee',
            odoo_ids,
            fields=['id', 'active', 'name', 'department_id'],
        )
        # IDs no hallados en hr.employee: pueden ser vínculos de conciliación a contacto.
        missing_ids = [oid for oid in odoo_ids if oid not in active_map]
        partner_map = self._odoo_read_active_map(
            'res.partner',
            missing_ids,
            fields=['id', 'active', 'name'],
        ) if missing_ids else {}
        for u in candidatos:
            try:
                oid = int(u.external_ids.get('odoo'))
            except (TypeError, ValueError):
                continue
            imp_ctx = _omitido_import_context(u)
            info = active_map.get(oid)
            if info is None:
                # Conciliación a contacto (aunque falte odoo_model en la ficha).
                if oid in partner_map:
                    continue
                omitidos_decision.append({
                    'odoo_id': oid,
                    'nombre': f'{u.name} {u.lastname or ""}'.strip(),
                    'departamento': imp_ctx['departamento_registrado'],
                    'motivo': 'No aparece en Odoo (hr.employee)',
                    'local_id': u.id,
                    'local_name': u.name,
                    'local_lastname': u.lastname or '',
                    'local_role': u.role,
                    'dni': u.dni,
                    'role_sugerido': None,
                    'tipo_aviso': 'no_encontrado',
                    **imp_ctx,
                })
                continue
            dep_odoo = info.get('department') or ''
            if info.get('active'):
                # Activo en Odoo pero fuera del filtro de departamentos → aviso, no baja.
                omitidos_decision.append({
                    'odoo_id': oid,
                    'nombre': f'{u.name} {u.lastname or ""}'.strip(),
                    'departamento': dep_odoo,
                    'motivo': (
                        f'Activo en Odoo (dpto «{dep_odoo or "sin departamento"}») '
                        'fuera del mapa de sync'
                    ),
                    'local_id': u.id,
                    'local_name': u.name,
                    'local_lastname': u.lastname or '',
                    'local_role': u.role,
                    'dni': u.dni,
                    'role_sugerido': None,
                    'tipo_aviso': 'fuera_filtro',
                    **imp_ctx,
                })
                continue
            desactivados.append({
                'odoo_id': oid,
                'local_id': u.id,
                'name': u.name,
                'lastname': u.lastname or '',
                'dni': u.dni,
                'email': u.email,
                'role': u.role,
                'motivo': 'inactivo_odoo',
                'cambios': {
                    'Estado': 'Activo ➔ Baja (Odoo)',
                },
            })
        diff['desactivados'] = desactivados
        diff['omitidos_decision'] = omitidos_decision

    def get_diff_empleados(self):
        fields = [
            'id', 'name', 'identification_id', 'work_email', 'job_title',
            'department_id', 'job_id', 'barcode', 'active',
        ]
        # Incluye archivados: «No importados» debe listar a todos los que
        # no se meten en SignaPlan, no solo el caso raro de sin DNI.
        try:
            odoo_emps = self.models.execute_kw(
                self.db_name, self.uid, self.pwd,
                'hr.employee', 'search_read',
                [[]],
                {'fields': fields, 'context': {'active_test': False}},
            )
        except Exception:
            fields = [
                'id', 'name', 'identification_id', 'work_email', 'job_title',
                'department_id', 'job_id', 'active',
            ]
            odoo_emps = self.models.execute_kw(
                self.db_name, self.uid, self.pwd,
                'hr.employee', 'search_read',
                [[]],
                {'fields': fields, 'context': {'active_test': False}},
            )

        diff = {
            'nuevos': [],
            'actualizados': [],
            'sin_cambios': [],
            'desactivados': [],
            'omitidos': [],
            'omitidos_decision': [],
        }
        seen_odoo_ids = set()
        seen_local_ids = set()

        from app.services.sync_config_service import (
            SyncConfigService,
            default_empleados_departamento_map,
            infer_odoo_department_role,
            resolve_departamento_role,
        )
        try:
            departamentos_map = SyncConfigService.get_empleados_departamento_map()
        except Exception:
            departamentos_map = default_empleados_departamento_map()

        from app.services.personal_conciliation_service import (
            find_user_by_any_odoo,
            odoo_ids_for_user,
        )

        def _local_for_emp(emp_id, dni_val):
            local_hit = find_user_by_any_odoo(emp_id, include_deleted=True)
            if local_hit and local_hit.is_deleted:
                local_hit = None
            if local_hit and is_odoo_partner_link(local_hit):
                local_hit = None
            if not local_hit and dni_val:
                local_hit = User.query.filter(
                    User.dni == dni_val, User.is_deleted.is_(False),
                ).first()
                if local_hit and is_odoo_partner_link(local_hit):
                    local_hit = None
            return local_hit

        def _append_omitido(emp, department, motivo, dni_val=''):
            diff['omitidos'].append({
                'odoo_id': emp['id'],
                'nombre': emp.get('name') or '',
                'departamento': department or 'sin departamento',
                'dni': dni_val or '',
                'motivo': motivo,
                'activo_odoo': bool(emp.get('active', True)),
            })

        for emp in odoo_emps:
            dni = emp.get('identification_id') or ''
            if dni in (False, None):
                dni = ''
            department = department_label_from_odoo_m2o(emp.get('department_id'))
            odoo_active = bool(emp.get('active', True))

            # Archivados: no se importan. Si no están en la app → «No importados».
            if not odoo_active:
                local_hit = _local_for_emp(emp['id'], dni)
                if local_hit and local_hit.active:
                    # Baja: la resuelve _append_desactivados_empleados
                    continue
                if local_hit:
                    continue
                _append_omitido(
                    emp, department,
                    'Inactivo/archivado en Odoo',
                    dni_val=dni,
                )
                continue

            if not dni:
                local_hit = _local_for_emp(emp['id'], '')
                if local_hit and local_hit.active:
                    seen_odoo_ids.add(str(emp['id']))
                    seen_local_ids.add(local_hit.id)
                    diff['omitidos_decision'].append({
                        'odoo_id': emp['id'],
                        'nombre': emp.get('name') or '',
                        'departamento': department or 'sin departamento',
                        'motivo': 'Sin DNI en Odoo',
                        'local_id': local_hit.id,
                        'local_name': local_hit.name,
                        'local_lastname': local_hit.lastname or '',
                        'local_role': local_hit.role,
                        'dni': local_hit.dni,
                        'role_sugerido': None,
                        'tipo_aviso': 'sin_dni',
                        **_omitido_import_context(local_hit),
                    })
                elif not local_hit:
                    _append_omitido(emp, department, 'Sin DNI en Odoo')
                continue

            role = resolve_departamento_role(department, departamentos_map)
            if not role:
                local_hit = _local_for_emp(emp['id'], dni)
                if local_hit and local_hit.active:
                    seen_odoo_ids.add(str(emp['id']))
                    seen_local_ids.add(local_hit.id)
                    diff['omitidos_decision'].append({
                        'odoo_id': emp['id'],
                        'nombre': emp.get('name') or '',
                        'departamento': department or 'sin departamento',
                        'motivo': (
                            f'Departamento Odoo actual no autorizado: '
                            f'«{department or "sin departamento"}»'
                        ),
                        'local_id': local_hit.id,
                        'local_name': local_hit.name,
                        'local_lastname': local_hit.lastname or '',
                        'local_role': local_hit.role,
                        'dni': dni,
                        'role_sugerido': infer_odoo_department_role(
                            department or 'sin departamento'
                        ),
                        'tipo_aviso': 'departamento',
                        **_omitido_import_context(local_hit),
                    })
                elif not local_hit:
                    _append_omitido(
                        emp, department,
                        f'Departamento no autorizado: «{department or "sin departamento"}»',
                        dni_val=dni,
                    )
                continue

            job_raw = emp.get('job_id')
            categoria = emp.get('job_title') or (job_raw[1] if job_raw else 'Sin definir')

            email = emp.get('work_email') or f"sin_email_{emp['id']}@local.tuappsaas.com"

            local_user = find_user_by_any_odoo(emp['id'], include_deleted=True)
            if local_user and local_user.is_deleted:
                local_user = None
            # Mismo ID numérico pero vínculo de conciliación a contacto: no es hr.employee.
            if local_user and is_odoo_partner_link(local_user):
                local_user = None
            if not local_user and dni:
                local_user = User.query.filter(User.dni == dni).first()
                if local_user and is_odoo_partner_link(local_user):
                    # Ficha interna conciliada a partner: no mezclar con sync de empleados.
                    local_user = None
            if not local_user and email:
                local_user = User.query.filter(User.email == email).first()
                if local_user and is_odoo_partner_link(local_user):
                    local_user = None

            parts = emp.get('name', '').split(' ', 1)
            name = parts[0]
            lastname = parts[1] if len(parts) > 1 else ''

            data = {
                'odoo_id': emp['id'],
                'name': name,
                'lastname': lastname,
                'dni': dni,
                'email': email,
                'role': role,
                'departamento': department,
                'categoria_profesional': categoria,
                'barcode': (emp.get('barcode') or '') if emp.get('barcode') not in (False, None) else '',
                'cambios': {},
                'bloqueos': []
            }
            seen_odoo_ids.add(str(emp['id']))

            if local_user:
                data.update(_omitido_import_context(local_user))
                data['local_id'] = local_user.id
                seen_local_ids.add(local_user.id)
                linked_oids = set(odoo_ids_for_user(local_user))
                for oid in linked_oids:
                    seen_odoo_ids.add(oid)
                stored_oid = str((local_user.external_ids or {}).get('odoo') or '')
                if stored_oid and stored_oid != str(emp['id']) and str(emp['id']) not in linked_oids:
                    data['cambios']['Id Odoo'] = f"{stored_oid} ➔ {emp['id']}"

                choque = User.query.filter(((User.dni == dni) | (User.email == email)), User.id != local_user.id).first()
                if choque:
                    motivo = "DNI" if choque.dni == dni else "Email"
                    valor = dni if choque.dni == dni else email
                    data['conflicto'] = {
                        'tipo': motivo,
                        'valor': valor,
                        'bloqueador': {'id': choque.id, 'nombre': f"{choque.name} {choque.lastname}"},
                        'actual': {'id': local_user.id, 'nombre': f"{local_user.name} {local_user.lastname}"}
                    }

                if local_user.name != name: data['cambios']['Nombre'] = f"{local_user.name} ➔ {name}"
                if (local_user.lastname or '') != lastname: data['cambios']['Apellidos'] = f"{local_user.lastname} ➔ {lastname}"
                if local_user.dni != dni: data['cambios']['DNI'] = f"{local_user.dni} ➔ {dni}"
                if local_user.email != email: data['cambios']['Email'] = f"{local_user.email} ➔ {email}"
                from app.services.user_role_sync_service import user_role_sync_locked
                role_sync_role = role
                odoo_field_roles = {'operario', 'jefe_obra'}
                if user_role_sync_locked(local_user):
                    role_sync_role = local_user.role
                elif local_user.role not in odoo_field_roles and role in odoo_field_roles:
                    # Laboral, admin, rrhh o un rol creado en SignaPlan:
                    # un departamento mapeado a operario/jefe no se lo quita.
                    role_sync_role = local_user.role
                elif local_user.role == 'jefe_obra' and role != 'admin':
                    # Un cambio de departamento en Odoo no le quita el rol de jefe aquí.
                    # Sí puede subir a admin si el departamento está mapeado así.
                    role_sync_role = local_user.role
                elif local_user.role != role:
                    data['cambios']['Rol'] = f"{local_user.role} ➔ {role}"
                data['role'] = role_sync_role
                if (local_user.categoria_profesional or '') != categoria:
                    data['cambios']['Categoría'] = f"{local_user.categoria_profesional or 'Ninguna'} ➔ {categoria}"
                if not local_user.active:
                    data['cambios']['Estado'] = 'Inactivo ➔ Activo (reincorporación)'

                # Búsqueda correcta en JSONB
                if data['cambios'] or not local_user.external_ids.get('odoo'):
                    diff['actualizados'].append(data)
                else:
                    diff['sin_cambios'].append(data)
            else:
                diff['nuevos'].append(data)

        # Activos fuera de mapa primero; archivados al final. Dentro, por dpto y nombre.
        diff['omitidos'].sort(key=lambda o: (
            0 if o.get('activo_odoo', True) else 1,
            (o.get('departamento') or '').lower(),
            (o.get('nombre') or '').lower(),
            o.get('odoo_id') or 0,
        ))

        self._append_desactivados_empleados(diff, seen_odoo_ids, seen_local_ids)
        return diff

    def _resolve_employee(self, odoo_field, as_partner=True):
        if not odoo_field:
            return None, False

        emp_id, emp_name = self._m2o_id_name(odoo_field)
        if not emp_id and not emp_name:
            return None, False

        cache = getattr(self, '_emp_resolve_cache', None)
        if cache is None:
            self._emp_resolve_cache = {}
            cache = self._emp_resolve_cache
        cache_key = (bool(as_partner), emp_id, emp_name)
        if cache_key in cache:
            return cache[cache_key]

        result = self._resolve_employee_uncached(emp_id, emp_name, as_partner=as_partner)
        cache[cache_key] = result
        return result

    def _resolve_employee_uncached(self, emp_id, emp_name, as_partner=True):
        """Resuelve M2O Odoo → User local.

        - as_partner=True: el campo es un res.partner (p.ej. nexecution_manager).
          Primero mira vínculo directo local.external_ids.odoo == partner_id
          (conciliación contacto↔plantilla); luego intenta hr.employee ligado.
        - as_partner=False: el campo es hr.employee (o user_id).
        """
        # 1) Vínculo directo por ID de partner/empleado ya conciliado en plantilla
        if emp_id:
            from app.services.personal_conciliation_service import find_user_by_any_odoo
            local_direct = find_user_by_any_odoo(emp_id)
            if local_direct:
                return local_direct.id, False

        emp_fields = getattr(self, '_hr_employee_fields', None)
        if emp_fields is None:
            emp_fields = self._odoo_fields_get('hr.employee') or {}
            self._hr_employee_fields = emp_fields

        # Consultas en cascada (no un OR gigante): address_id es la sede de la
        # empresa y mezclarlo en el dominio devolvía empleados aleatorios.
        candidate_domains = []
        if emp_id:
            if as_partner:
                # Solo contactos reales del empleado. related_partner_id en Soltec
                # responde basura a search_read y no se puede usar.
                for fname in ('work_contact_id', 'user_partner_id'):
                    if fname in emp_fields:
                        candidate_domains.append([(fname, '=', emp_id)])
            else:
                candidate_domains.append([('id', '=', emp_id)])
                if 'user_id' in emp_fields:
                    candidate_domains.append([('user_id', '=', emp_id)])
        if emp_name:
            candidate_domains.append([('name', '=', emp_name)])

        emps = []
        for domain in candidate_domains:
            try:
                emps = self.models.execute_kw(
                    self.db_name, self.uid, self.pwd,
                    'hr.employee', 'search_read',
                    [domain],
                    {'fields': ['id', 'identification_id', 'name'], 'limit': 1},
                )
            except Exception as exc:
                logger.warning(
                    "[Odoo Adapter - Tenant %s] hr.employee lookup falló domain=%s: %s",
                    self.tenant_id, domain, exc,
                )
                emps = []
            if emps:
                break

        if emps:
            dni = emps[0].get('identification_id') or None
            if dni in (False, ''):
                dni = None
            real_id = emps[0]['id']

            from app.services.personal_conciliation_service import find_user_by_any_odoo
            local_user = find_user_by_any_odoo(real_id)
            if not local_user and dni:
                local_user = User.query.filter(
                    User.is_deleted.is_(False),
                    User.dni == dni,
                ).first()

            if local_user:
                return local_user.id, False

        return None, True
    
    def _append_desactivados_subcontratas(self, diff, seen_odoo_ids, seen_local_ids=None):
        seen_local_ids = seen_local_ids or set()
        desactivados = []
        omitidos_decision = list((diff.get('empleados') or {}).get('omitidos_decision') or [])
        candidatos = [
            u for u in self._users_with_odoo_link(externos=True)
            if u.active
            and u.id not in seen_local_ids
            and str(u.external_ids.get('odoo')) not in seen_odoo_ids
        ]
        odoo_ids = []
        for u in candidatos:
            try:
                odoo_ids.append(int(u.external_ids.get('odoo')))
            except (TypeError, ValueError):
                continue
        active_map = self._odoo_read_active_map('res.partner', odoo_ids)
        for u in candidatos:
            try:
                oid = int(u.external_ids.get('odoo'))
            except (TypeError, ValueError):
                continue
            info = active_map.get(oid)
            if info is None:
                omitidos_decision.append({
                    'odoo_id': oid,
                    'name': u.name,
                    'lastname': u.lastname or '',
                    'dni': u.dni,
                    'email': u.email,
                    'local_id': u.id,
                    'motivo': 'No aparece en Odoo (res.partner)',
                    'tipo_aviso': 'no_encontrado',
                    'cambios': {},
                })
                continue
            if info.get('active'):
                omitidos_decision.append({
                    'odoo_id': oid,
                    'name': u.name,
                    'lastname': u.lastname or '',
                    'dni': u.dni,
                    'email': u.email,
                    'local_id': u.id,
                    'motivo': (
                        'Activo en Odoo pero fuera del sync de subcontratas '
                        '(empresa / etiqueta / contacto)'
                    ),
                    'tipo_aviso': 'fuera_filtro',
                    'cambios': {},
                })
                continue
            desactivados.append({
                'odoo_id': oid,
                'local_id': u.id,
                'name': u.name,
                'lastname': u.lastname or '',
                'dni': u.dni,
                'email': u.email,
                'role': u.role,
                'motivo': 'inactivo_odoo',
                'cambios': {
                    'Estado': 'Activo ➔ Baja (Odoo)',
                },
            })
        diff.setdefault('empleados', {})['desactivados'] = desactivados
        diff.setdefault('empleados', {})['omitidos_decision'] = omitidos_decision

    def _subcontrata_category_ids(self):
        """IDs de etiquetas res.partner.category de subcontrata (ES/EN/PT/FR)."""
        # Odoo a menudo guarda el name en inglés («Subcontractor»): NO contiene
        # «subcontrat» (subcontraCt vs subcontraT), así que había que ampliar.
        name_patterns = (
            'subcontrat',   # Subcontrata, Subcontratas, Subcontratista
            'subcontract',  # Subcontractor, Subcontractors
            'sous-trait',   # Sous-traitant
            'subempreit',   # Subempreiteira
        )
        domain = []
        if len(name_patterns) > 1:
            domain.extend(['|'] * (len(name_patterns) - 1))
        for pat in name_patterns:
            domain.append(('name', 'ilike', pat))
        try:
            ids = self.models.execute_kw(
                self.db_name, self.uid, self.pwd,
                'res.partner.category', 'search',
                [domain],
            ) or []
            if ids:
                try:
                    rows = self.models.execute_kw(
                        self.db_name, self.uid, self.pwd,
                        'res.partner.category', 'read',
                        [ids],
                        {'fields': ['id', 'name']},
                    ) or []
                    logger.info(
                        "[Odoo Adapter - Tenant %s] Categorías subcontrata: %s",
                        self.tenant_id,
                        ', '.join(f"{r.get('id')}={r.get('name')!r}" for r in rows),
                    )
                except Exception:
                    pass
            else:
                logger.warning(
                    "[Odoo Adapter - Tenant %s] Ninguna res.partner.category "
                    "coincide con %s — el pull de empresas saldrá vacío.",
                    self.tenant_id, name_patterns,
                )
            return ids
        except Exception as exc:
            logger.warning(
                "[Odoo Adapter - Tenant %s] No se pudieron leer categorías subcontrata: %s",
                self.tenant_id, exc,
            )
            return []

    def _admin_subcontrata_category_ids(self):
        """Etiqueta de contacto que abre el portal (admin + subcontrata)."""
        name_patterns = (
            'subcontrat',
            'subcontract',
            'sous-trait',
            'subempreit',
        )
        domain = ['&', ('name', 'ilike', 'admin')]
        domain.extend(['|'] * (len(name_patterns) - 1))
        for pat in name_patterns:
            domain.append(('name', 'ilike', pat))
        try:
            return self.models.execute_kw(
                self.db_name, self.uid, self.pwd,
                'res.partner.category', 'search',
                [domain],
            ) or []
        except Exception as exc:
            logger.warning(
                "[Odoo Adapter - Tenant %s] No se pudieron leer categorías admin subcontrata: %s",
                self.tenant_id, exc,
            )
            return []

    def _primary_admin_subcontrata_category_id(self):
        """ID estable de la categoría a escribir (menor id entre las que coinciden)."""
        ids = sorted(int(i) for i in (self._admin_subcontrata_category_ids() or []) if i)
        return ids[0] if ids else None

    def set_admin_subcontrata_category(self, partner_id: int, *, enabled: bool) -> None:
        """Añade o quita la etiqueta admin-subcontrata en res.partner (sin tocar el resto)."""
        pid = int(partner_id)
        admin_ids = set(int(i) for i in (self._admin_subcontrata_category_ids() or []) if i)
        if not admin_ids:
            raise ValueError(
                'En Odoo no hay ninguna etiqueta de contacto «admin» + «subcontrata». '
                'Créala antes de designar administradores desde Planner.'
            )
        if enabled:
            cat_id = self._primary_admin_subcontrata_category_id()
            if not cat_id:
                raise ValueError('No se pudo resolver la etiqueta admin subcontrata en Odoo.')
            # (4, id) = vincular sin borrar otras categorías.
            commands = [(4, int(cat_id))]
        else:
            # Quitar todas las que encajan por si hubo más de una.
            commands = [(3, int(cid)) for cid in sorted(admin_ids)]
        try:
            self.models.execute_kw(
                self.db_name, self.uid, self.pwd,
                'res.partner', 'write',
                [[pid], {'category_id': commands}],
            )
        except Exception as exc:
            logger.exception(
                "[Odoo Adapter - Tenant %s] write category_id partner=%s enabled=%s: %s",
                self.tenant_id, pid, enabled, exc,
            )
            raise ValueError(
                f'No se pudo actualizar la etiqueta en Odoo: {exc}'
            ) from exc
        logger.info(
            "[Odoo Adapter - Tenant %s] partner %s admin_subcontrata=%s (cats=%s)",
            self.tenant_id, pid, enabled, sorted(admin_ids),
        )

    @staticmethod
    def _category_id_set(raw) -> set:
        found = set()
        for item in raw or []:
            if isinstance(item, int):
                found.add(item)
            elif isinstance(item, (list, tuple)) and item:
                try:
                    found.add(int(item[0]))
                except (TypeError, ValueError):
                    continue
        return found

    @staticmethod
    def _dni_match_weak(dni) -> bool:
        """DNI no usable para emparejar (placeholder, EXT-*, basura)."""
        raw = (str(dni or '')).strip().upper()
        if not raw or len(raw) < 5:
            return True
        if raw.startswith('EXT-'):
            return True
        alnum = ''.join(ch for ch in raw if ch.isalnum())
        if len(alnum) < 5:
            return True
        # Placeholders tipo XXXXXXXXXXXXXXXX / 00000000
        if len(set(alnum)) == 1:
            return True
        return False

    @classmethod
    def _looks_like_company_vat(cls, raw: str) -> bool:
        """CIF sociedad (B12345678…), no DNI/NIE de persona."""
        s = (raw or '').strip().upper()
        if not s:
            return False
        first = s[0]
        # NIE: X/Y/Z + dígitos + letra
        if first in 'XYZ':
            return False
        # Sociedad ES: letra A–W (sin I,O,…) + 7–8 dígitos
        if first in 'ABCDEFGHJNPQRSUVW':
            body = ''.join(ch for ch in s[1:] if ch.isalnum())
            if body.isdigit() and 7 <= len(body) <= 9:
                return True
        return False

    @classmethod
    def _externo_dni_from_partner(cls, o_cont) -> str:
        """DNI del contacto: vat, o attendance_password (Altas), o EXT-{id}.

        Altas escribe el DNI en attendance_password y a menudo deja vat vacío;
        sin esto salían como EXT-* o chocaban por placeholders en vat.
        """
        odoo_id = o_cont.get('id')
        for key in ('vat', 'attendance_password', 'barcode'):
            raw = o_cont.get(key)
            if raw in (False, None, ''):
                continue
            s = str(raw).strip()
            if not s or cls._dni_match_weak(s) or cls._looks_like_company_vat(s):
                continue
            return s
        return f"EXT-{odoo_id}"

    def _find_local_externo(self, odoo_id, dni_seguro, email=None):
        """Resuelve externo local por Odoo ID o DNI (con sufijo), incl. archivados.

        No se usa el email: en Odoo los hijos de subcontrata suelen heredar el
        correo de la empresa y unificaría personas distintas.

        Por DNI solo si la ficha local no tiene otro Id Odoo distinto (si no,
        es otra persona con el mismo documento/placeholder → alta nueva).

        Si la ficha está unificada por conciliación (merged_into_user_id),
        devolvemos la ficha viva, no el fantasma archivado.
        """
        from app.services.personal_conciliation_service import (
            find_user_by_any_odoo,
            odoo_ids_for_user,
        )

        def _resolve(u):
            if not u:
                return None
            if u.is_deleted and (u.external_ids or {}).get('merged_into_user_id'):
                keep_id = (u.external_ids or {}).get('merged_into_user_id')
                try:
                    keep = User.query.get(int(keep_id))
                except (TypeError, ValueError):
                    keep = None
                if keep and not keep.is_deleted:
                    return keep
            return u

        def _dni_candidate_ok(u):
            resolved = _resolve(u)
            if not resolved:
                return None
            linked = set(odoo_ids_for_user(resolved))
            if linked and str(odoo_id) not in linked:
                return None
            return resolved

        local_user = find_user_by_any_odoo(odoo_id, include_deleted=True)
        if local_user:
            return _resolve(local_user)
        if dni_seguro and not self._dni_match_weak(dni_seguro):
            local_user = User.query.filter(User.dni == dni_seguro).first()
            hit = _dni_candidate_ok(local_user)
            if hit:
                return hit
            local_user = User.query.filter(
                User.dni == f"{dni_seguro}-EXT{odoo_id}"
            ).first()
            hit = _dni_candidate_ok(local_user)
            if hit:
                return hit
        return None

    @staticmethod
    def _synthetic_externo_email(odoo_id) -> str:
        return f"ext_{odoo_id}@subcontrata.local"

    @classmethod
    def _resolve_externo_email(cls, odoo_id, raw_email, parent_email=None) -> str:
        """Email local para el externo.

        Vacío o igual al de la empresa padre → sintético único por partner.
        Así no se choca ni se unifica por el correo compartido de la subcontrata.
        """
        email = ''
        if raw_email not in (False, None, ''):
            email = str(raw_email).strip()
        parent = ''
        if parent_email not in (False, None, ''):
            parent = str(parent_email).strip()
        if not email or (parent and email.lower() == parent.lower()):
            return cls._synthetic_externo_email(odoo_id)
        return email

    def _normalize_vat(self, raw):
        """Compara CIF/NIF sin ruido (espacios, guiones, prefijo ES, 'None')."""
        if raw in (False, None, ''):
            return ''
        s = str(raw).strip()
        if s.lower() in ('none', 'null', 'false', '—', '-', 'n/a'):
            return ''
        s = s.upper()
        s = ''.join(ch for ch in s if ch.isalnum())
        if s.startswith('ES') and len(s) > 2:
            s = s[2:]
        return s

    def get_diff_subcontratas(self):
        cat_ids = self._subcontrata_category_ids()
        # Empresa = etiqueta + (marca compañía O sin padre). Si olvidan
        # «Es una empresa» en Odoo pero etiquetan un partner raíz, igual entra.
        if cat_ids:
            domain_empresas = [
                ('category_id', 'in', cat_ids),
                '|',
                ('is_company', '=', True),
                ('parent_id', '=', False),
            ]
        else:
            domain_empresas = [
                '&',
                '|', '|', '|',
                ('category_id.name', 'ilike', 'subcontrat'),
                ('category_id.name', 'ilike', 'subcontract'),
                ('category_id.name', 'ilike', 'sous-trait'),
                ('category_id.name', 'ilike', 'subempreit'),
                '|',
                ('is_company', '=', True),
                ('parent_id', '=', False),
            ]
        try:
            odoo_empresas = self.models.execute_kw(
                self.db_name, self.uid, self.pwd,
                'res.partner', 'search_read',
                [domain_empresas],
                {
                    'fields': ['id', 'name', 'vat', 'email', 'category_id', 'is_company', 'parent_id'],
                    'limit': 10000,
                },
            )
        except Exception as exc:
            logger.error(
                "[Odoo Adapter - Tenant %s] search_read subcontratas falló: %s",
                self.tenant_id, exc,
            )
            raise

        if not isinstance(odoo_empresas, list):
            odoo_empresas = []

        logger.info(
            "[Odoo Adapter - Tenant %s] Subcontratas Odoo: %s empresas "
            "(category_ids=%s)",
            self.tenant_id, len(odoo_empresas), cat_ids,
        )

        diff = {
            'empresas': {
                'nuevas': [],
                'actualizadas': [],
                'sin_cambios': [],
                'rellenar_cif': [],
            },
            'empleados': {
                'nuevos': [],
                'actualizados': [],
                'desactivados': [],
                'omitidos_decision': [],
            },
            'meta': {
                'category_ids': list(cat_ids),
                'empresas_odoo': len(odoo_empresas),
            },
        }

        if not odoo_empresas:
            # Aun sin empresas en el pull, evaluar bajas de vinculados.
            self._append_desactivados_subcontratas(diff, set())
            return diff

        empresa_ids = [e['id'] for e in odoo_empresas]

        domain_contactos = [
            ('parent_id', 'in', empresa_ids),
            ('is_company', '=', False),
            ('active', '=', True)
        ]
        # attendance_password = DNI que escribe Altas; barcode por si existe.
        contact_fields_full = [
            'id', 'name', 'email', 'vat', 'function', 'parent_id',
            'category_id', 'attendance_password', 'barcode',
        ]
        contact_fields_basic = [
            'id', 'name', 'email', 'vat', 'function', 'parent_id', 'category_id',
        ]
        try:
            odoo_contactos = self.models.execute_kw(
                self.db_name, self.uid, self.pwd,
                'res.partner', 'search_read',
                [domain_contactos],
                {'fields': contact_fields_full, 'limit': 10000},
            ) or []
        except Exception as exc:
            logger.warning(
                "[Odoo Adapter - Tenant %s] contactos con attendance_password falló (%s); "
                "reintento sin ese campo.",
                self.tenant_id, exc,
            )
            odoo_contactos = self.models.execute_kw(
                self.db_name, self.uid, self.pwd,
                'res.partner', 'search_read',
                [domain_contactos],
                {'fields': contact_fields_basic, 'limit': 10000},
            ) or []

        seen_odoo_ids = set()
        seen_local_ids = set()
        parent_email_by_id = {}
        for o_emp in odoo_empresas:
            raw_pe = o_emp.get('email')
            if raw_pe not in (False, None, ''):
                parent_email_by_id[o_emp['id']] = str(raw_pe).strip()

        for o_emp in odoo_empresas:
            local_comp = Company.query.filter(Company.external_ids['odoo'].astext == str(o_emp['id'])).first()
            if not local_comp:
                local_comp = Company.query.filter(Company.nombre == o_emp['name']).first()
            vat = o_emp.get('vat') or ''
            if vat in (False, None):
                vat = ''
            vat = str(vat).strip()
            if not local_comp and vat:
                # Match por NIF normalizado (local puede tener ES/espacios).
                vat_norm = self._normalize_vat(vat)
                if vat_norm:
                    for cand in Company.query.filter(Company.nif.isnot(None)).all():
                        if self._normalize_vat(cand.nif) == vat_norm:
                            local_comp = cand
                            break

            data_emp = {
                'odoo_id': o_emp['id'],
                'nombre': o_emp['name'],
                'cif': vat,
                'cambios': {}
            }

            if local_comp:
                data_emp['local_id'] = local_comp.id
                if local_comp.nombre != o_emp['name']:
                    data_emp['cambios']['Nombre'] = f"{local_comp.nombre} ➔ {o_emp['name']}"
                local_vat_norm = self._normalize_vat(local_comp.nif)
                odoo_vat_norm = self._normalize_vat(vat)
                # Solo ruido visible si AMBOS tienen CIF y discrepan.
                # Rellenar vacío/None desde Odoo va a rellenar_cif (no satura la lista).
                if odoo_vat_norm and local_vat_norm and local_vat_norm != odoo_vat_norm:
                    data_emp['cambios']['CIF'] = f"{local_comp.nif or '—'} ➔ {vat}"
                if not getattr(local_comp, 'active', True):
                    data_emp['cambios']['Estado'] = 'Inactiva ➔ Activa (reincorporación)'
                needs_cif_fill = bool(odoo_vat_norm and not local_vat_norm)
                if data_emp['cambios'] or not (local_comp.external_ids or {}).get('odoo'):
                    diff['empresas']['actualizadas'].append(data_emp)
                elif needs_cif_fill:
                    diff['empresas']['rellenar_cif'].append(data_emp)
                else:
                    diff['empresas']['sin_cambios'].append(data_emp)
            else:
                diff['empresas']['nuevas'].append(data_emp)

        admin_cat_ids = set(self._admin_subcontrata_category_ids() or [])

        for o_cont in odoo_contactos:
            odoo_company_id = o_cont.get('parent_id')[0] if o_cont.get('parent_id') else None
            dni_seguro = self._externo_dni_from_partner(o_cont)

            raw_email = o_cont.get('email')
            parent_email = parent_email_by_id.get(odoo_company_id) if odoo_company_id else None
            email = self._resolve_externo_email(o_cont['id'], raw_email, parent_email)
            role = 'operario'
            if admin_cat_ids and (self._category_id_set(o_cont.get('category_id')) & admin_cat_ids):
                role = 'admin_subcontrata'

            from app.services.personal_conciliation_service import odoo_ids_for_user
            # Solo Odoo ID / DNI fuerte: el email de empresa no identifica al operario.
            local_user = self._find_local_externo(o_cont['id'], dni_seguro, email)

            parts = (o_cont.get('name') or '').split(' ', 1)
            name = parts[0]
            lastname = parts[1] if len(parts) > 1 else ''

            data_cont = {
                'odoo_id': o_cont['id'],
                'name': name,
                'lastname': lastname,
                'dni': dni_seguro,
                'email': email,
                'role': role,
                'categoria_profesional': o_cont.get('function') or 'Externo',
                'odoo_company_id': odoo_company_id,
                'cambios': {}
            }
            seen_odoo_ids.add(str(o_cont['id']))

            if local_user:
                data_cont['local_id'] = local_user.id
                seen_local_ids.add(local_user.id)
                linked_oids = set(odoo_ids_for_user(local_user))
                for oid in linked_oids:
                    seen_odoo_ids.add(oid)
                stored_oid = str((local_user.external_ids or {}).get('odoo') or '')
                if stored_oid and stored_oid != str(o_cont['id']) and str(o_cont['id']) not in linked_oids:
                    data_cont['cambios']['Id Odoo'] = f"{stored_oid} ➔ {o_cont['id']}"
                if local_user.name != name:
                    data_cont['cambios']['Nombre'] = f"{local_user.name} -> {name}"

                dni_local = local_user.dni
                dni_con_sufijo = f"{dni_seguro}-EXT{o_cont['id']}"

                if dni_local != dni_seguro and dni_local != dni_con_sufijo:
                    data_cont['cambios']['DNI'] = f"{dni_local} -> {dni_seguro}"

                # Extracción segura de la compañía desde JSONB
                local_odoo_company = int(local_user.company_rel.external_ids.get('odoo')) if local_user.company_rel and local_user.company_rel.external_ids and local_user.company_rel.external_ids.get('odoo') else None

                if local_odoo_company != odoo_company_id:
                    data_cont['cambios']['Empresa'] = "Auto-corrección de empresa huérfana"

                if local_user.is_deleted or not local_user.active:
                    data_cont['cambios']['Estado'] = 'Inactivo ➔ Activo (reincorporación)'
                if local_user.role in ('operario', 'admin_subcontrata') and local_user.role != role:
                    data_cont['cambios']['Rol'] = f'{local_user.role} ➔ {role}'

                if data_cont['cambios'] or not (local_user.external_ids or {}).get('odoo'):
                    diff['empleados']['actualizados'].append(data_cont)
            else:
                diff['empleados']['nuevos'].append(data_cont)

        self._append_desactivados_subcontratas(diff, seen_odoo_ids, seen_local_ids)
        return diff

    def search_people_by_dni(self, dni: str) -> list:
        """Busca en Odoo por DNI/NIF (identification_id / vat) y por código de asistencia (barcode)."""
        raw = (dni or '').strip()
        if len(raw) < 3:
            return []

        variants = []
        for v in (raw, raw.upper(), raw.replace(' ', ''), raw.upper().replace(' ', '')):
            if v and v not in variants:
                variants.append(v)

        results = []
        seen = set()
        emp_fields = ['id', 'name', 'identification_id', 'work_email', 'active', 'department_id', 'barcode']

        def _or_leaves(field, ops_variants, op='=ilike'):
            leaves = [[field, op, v] for v in ops_variants]
            if len(leaves) == 1:
                return leaves
            return ['|'] * (len(leaves) - 1) + leaves

        def _emp_domain_id_or_barcode(ops_variants, op='=ilike'):
            # (identification_id OR barcode) for each variant set
            id_part = _or_leaves('identification_id', ops_variants, op=op)
            bar_part = _or_leaves('barcode', ops_variants, op=op)
            return ['|'] + id_part + bar_part

        def _partner_domain(ops_variants, op='=ilike'):
            vat_part = _or_leaves('vat', ops_variants, op=op)
            try_bar = _or_leaves('barcode', ops_variants, op=op)
            identity = ['|'] + vat_part + try_bar
            return [['is_company', '=', False]] + identity

        def _read_emps(domain):
            try:
                return self.models.execute_kw(
                    self.db_name, self.uid, self.pwd,
                    'hr.employee', 'search_read', [domain],
                    {'fields': emp_fields, 'limit': 40},
                ) or []
            except Exception:
                # sin campo barcode
                try:
                    return self.models.execute_kw(
                        self.db_name, self.uid, self.pwd,
                        'hr.employee', 'search_read',
                        [_or_leaves('identification_id', variants)],
                        {
                            'fields': ['id', 'name', 'identification_id', 'work_email', 'active', 'department_id'],
                            'limit': 40,
                        },
                    ) or []
                except Exception:
                    return []

        emps = _read_emps(_emp_domain_id_or_barcode(variants))
        if not emps:
            wild = [f'%{v}%' for v in variants]
            emps = _read_emps(_emp_domain_id_or_barcode(wild, op='ilike'))

        for emp in emps:
            key = ('employee', emp['id'])
            if key in seen:
                continue
            seen.add(key)
            dep = emp.get('department_id')
            dep_name = dep[1] if isinstance(dep, (list, tuple)) and len(dep) > 1 else ''
            bar = emp.get('barcode')
            if bar in (False, None):
                bar = ''
            results.append({
                'odoo_id': emp['id'],
                'source': 'employee',
                'source_label': 'Empleado HR',
                'name': emp.get('name') or '',
                'dni': emp.get('identification_id') or '',
                'barcode': bar or '',
                'email': emp.get('work_email') or '',
                'company_name': dep_name or '',
                'active': bool(emp.get('active', True)),
            })

        def _read_partners(domain):
            try:
                return self.models.execute_kw(
                    self.db_name, self.uid, self.pwd,
                    'res.partner', 'search_read', [domain],
                    {
                        'fields': ['id', 'name', 'vat', 'email', 'active', 'parent_id', 'function', 'barcode'],
                        'limit': 40,
                    },
                ) or []
            except Exception:
                try:
                    return self.models.execute_kw(
                        self.db_name, self.uid, self.pwd,
                        'res.partner', 'search_read',
                        [[['is_company', '=', False]] + _or_leaves('vat', variants)],
                        {
                            'fields': ['id', 'name', 'vat', 'email', 'active', 'parent_id', 'function'],
                            'limit': 40,
                        },
                    ) or []
                except Exception:
                    return []

        partners = _read_partners(_partner_domain(variants))
        if not partners:
            wild = [f'%{v}%' for v in variants]
            partners = _read_partners(_partner_domain(wild, op='ilike'))

        for p in partners:
            key = ('partner', p['id'])
            if key in seen:
                continue
            seen.add(key)
            parent = p.get('parent_id')
            parent_name = parent[1] if isinstance(parent, (list, tuple)) and len(parent) > 1 else ''
            bar = p.get('barcode')
            if bar in (False, None):
                bar = ''
            results.append({
                'odoo_id': p['id'],
                'source': 'partner',
                'source_label': 'Contacto / subcontrata',
                'name': p.get('name') or '',
                'dni': p.get('vat') or '',
                'barcode': bar or '',
                'email': p.get('email') or '',
                'company_name': parent_name or (p.get('function') or ''),
                'active': bool(p.get('active', True)),
            })

        return results

    def search_people_by_name(self, name: str) -> list:
        """Busca empleados HR y contactos por nombre (ilike, todos los tokens)."""
        import re

        raw = (name or '').strip()
        if len(raw) < 3:
            return []

        tokens = [t for t in re.split(r'\s+', raw) if len(t) >= 2]
        if not tokens:
            tokens = [raw]

        # Lista de hojas = AND implícito en Odoo.
        name_leaves = [['name', 'ilike', f'%{tok}%'] for tok in tokens]
        name_domain = list(name_leaves)

        results = []
        seen = set()
        emp_fields = ['id', 'name', 'identification_id', 'work_email', 'active', 'department_id', 'barcode']

        def _read_emps(domain):
            try:
                return self.models.execute_kw(
                    self.db_name, self.uid, self.pwd,
                    'hr.employee', 'search_read', [domain],
                    {'fields': emp_fields, 'limit': 50},
                ) or []
            except Exception:
                try:
                    return self.models.execute_kw(
                        self.db_name, self.uid, self.pwd,
                        'hr.employee', 'search_read', [domain],
                        {
                            'fields': [
                                'id', 'name', 'identification_id',
                                'work_email', 'active', 'department_id',
                            ],
                            'limit': 50,
                        },
                    ) or []
                except Exception:
                    return []

        for emp in _read_emps(name_domain):
            key = ('employee', emp['id'])
            if key in seen:
                continue
            seen.add(key)
            dep = emp.get('department_id')
            dep_name = dep[1] if isinstance(dep, (list, tuple)) and len(dep) > 1 else ''
            bar = emp.get('barcode')
            if bar in (False, None):
                bar = ''
            results.append({
                'odoo_id': emp['id'],
                'source': 'employee',
                'source_label': 'Empleado HR',
                'name': emp.get('name') or '',
                'dni': emp.get('identification_id') or '',
                'barcode': bar or '',
                'email': emp.get('work_email') or '',
                'company_name': dep_name or '',
                'active': bool(emp.get('active', True)),
                'matched_by': 'name',
            })

        partner_domain = [['is_company', '=', False]] + name_leaves

        def _read_partners(domain):
            try:
                return self.models.execute_kw(
                    self.db_name, self.uid, self.pwd,
                    'res.partner', 'search_read', [domain],
                    {
                        'fields': [
                            'id', 'name', 'vat', 'email', 'active',
                            'parent_id', 'function', 'barcode',
                        ],
                        'limit': 50,
                    },
                ) or []
            except Exception:
                try:
                    return self.models.execute_kw(
                        self.db_name, self.uid, self.pwd,
                        'res.partner', 'search_read',
                        [[['is_company', '=', False]] + name_leaves],
                        {
                            'fields': [
                                'id', 'name', 'vat', 'email', 'active',
                                'parent_id', 'function',
                            ],
                            'limit': 50,
                        },
                    ) or []
                except Exception:
                    return []

        for p in _read_partners(partner_domain):
            key = ('partner', p['id'])
            if key in seen:
                continue
            seen.add(key)
            parent = p.get('parent_id')
            parent_name = parent[1] if isinstance(parent, (list, tuple)) and len(parent) > 1 else ''
            bar = p.get('barcode')
            if bar in (False, None):
                bar = ''
            results.append({
                'odoo_id': p['id'],
                'source': 'partner',
                'source_label': 'Contacto / subcontrata',
                'name': p.get('name') or '',
                'dni': p.get('vat') or '',
                'barcode': bar or '',
                'email': p.get('email') or '',
                'company_name': parent_name or (p.get('function') or ''),
                'active': bool(p.get('active', True)),
                'matched_by': 'name',
            })

        # Más relevantes primero: nombre más corto / empieza por el query
        needle = raw.lower()
        results.sort(key=lambda r: (
            0 if (r.get('name') or '').lower().startswith(needle) else 1,
            len(r.get('name') or ''),
            (r.get('name') or '').lower(),
        ))
        return results

    def fetch_barcodes_for_ids(self, employee_ids=None, partner_ids=None) -> dict:
        """Devuelve {(employee|partner, id_str): barcode}."""
        out = {}
        employee_ids = [int(x) for x in (employee_ids or []) if x]
        partner_ids = [int(x) for x in (partner_ids or []) if x]

        if employee_ids:
            try:
                rows = self.models.execute_kw(
                    self.db_name, self.uid, self.pwd,
                    'hr.employee', 'read',
                    [employee_ids],
                    {'fields': ['id', 'barcode']},
                ) or []
                for r in rows:
                    bar = r.get('barcode')
                    if bar in (False, None, ''):
                        continue
                    out[('employee', str(r['id']))] = str(bar).strip()
            except Exception:
                logger = logging.getLogger(__name__)
                logger.debug('fetch_barcodes employees no disponible', exc_info=True)

        if partner_ids:
            try:
                rows = self.models.execute_kw(
                    self.db_name, self.uid, self.pwd,
                    'res.partner', 'read',
                    [partner_ids],
                    {'fields': ['id', 'barcode']},
                ) or []
                for r in rows:
                    bar = r.get('barcode')
                    if bar in (False, None, ''):
                        continue
                    out[('partner', str(r['id']))] = str(bar).strip()
            except Exception:
                logger = logging.getLogger(__name__)
                logger.debug('fetch_barcodes partners no disponible', exc_info=True)

        return out

    # ------------------------------------------------------------------
    # Flota / odómetros (Odoo Fleet)
    # ------------------------------------------------------------------

    def _odoo_model_exists(self, model_name: str) -> bool:
        try:
            count = self.models.execute_kw(
                self.db_name, self.uid, self.pwd,
                'ir.model', 'search_count', [[('model', '=', model_name)]],
            )
            return bool(count)
        except Exception:
            return False

    def _odoo_fields_get(self, model_name: str) -> dict:
        try:
            return self.models.execute_kw(
                self.db_name, self.uid, self.pwd,
                model_name, 'fields_get', [],
                {'attributes': ['string', 'type', 'relation', 'selection']},
            ) or {}
        except Exception:
            return {}

    def _m2o_id_name(self, val):
        if isinstance(val, (list, tuple)) and len(val) >= 2:
            raw_id, raw_name = val[0], val[1]
            return (
                None if raw_id in (False, None) else raw_id,
                None if raw_name in (False, None) else raw_name,
            )
        return None, None

    def _norm_matricula(self, val):
        """Compara matrículas ignorando espacios, guiones y mayúsculas."""
        if not val:
            return ''
        return ''.join(c for c in str(val).upper() if c.isalnum())

    def _fleet_vehicle_search_read(self, fields, domain, *, include_archived=False):
        opts = {
            'fields': list(fields),
            'limit': 10000,
        }
        if include_archived:
            opts['context'] = {'active_test': False}
        return self.models.execute_kw(
            self.db_name, self.uid, self.pwd,
            'fleet.vehicle', 'search_read',
            [domain],
            opts,
        ) or []

    def get_diff_vehiculos(self):
        """Diff fleet.vehicle ↔ Vehiculo local (external_ids['odoo']).

        Incluye archivados: si el context active_test se pierde en XML-RPC,
        hacemos una segunda lectura explícita active=False. Matrículas se
        comparan normalizadas (9431XXX == 9431-XXX).
        """
        import logging
        logger = logging.getLogger(__name__)
        empty = {'nuevos': [], 'actualizados': [], 'sin_cambios': [], 'error': None}

        if not self._odoo_model_exists('fleet.vehicle'):
            empty['error'] = 'Modelo fleet.vehicle no disponible en Odoo (¿módulo Fleet instalado?).'
            logger.warning(f"[Odoo Adapter - Tenant {self.tenant_id}] {empty['error']}")
            return empty

        available = self._odoo_fields_get('fleet.vehicle') or {}
        # Campos estándar Fleet; brand_id puede ser related o ausente según versión.
        wanted = ['id', 'name', 'license_plate', 'model_id', 'brand_id', 'active', 'driver_id']
        if available:
            fields = [f for f in wanted if f in available]
            # active es crítico: sin él todo parece activo y el preview no ve cambios.
            if 'active' in available and 'active' not in fields:
                fields.append('active')
            if 'license_plate' in available and 'license_plate' not in fields:
                fields.append('license_plate')
            if not fields:
                fields = ['id', 'name']
        else:
            # fields_get falló: pedir lo habitual; si Odoo rechaza, reintentamos abajo.
            fields = list(wanted)

        try:
            # 1) Activos (comportamiento por defecto Odoo)
            odoo_vehicles = list(self._fleet_vehicle_search_read(fields, []))
            # 2) Archivados explícitos (no depende de que el context viaje bien)
            try:
                archived = self._fleet_vehicle_search_read(
                    fields, [['active', '=', False]], include_archived=True,
                )
            except Exception:
                archived = self._fleet_vehicle_search_read(
                    fields, [], include_archived=True,
                )
            by_id = {int(v['id']): v for v in odoo_vehicles if v.get('id') is not None}
            for row in archived or []:
                rid = row.get('id')
                if rid is None:
                    continue
                rid = int(rid)
                # La lectura archivada manda sobre active
                prev = by_id.get(rid)
                if prev is None:
                    by_id[rid] = row
                else:
                    prev['active'] = bool(row.get('active', False))
                    by_id[rid] = prev
            odoo_vehicles = list(by_id.values())
        except Exception as e:
            # Reintento mínimo si pedimos campos de más
            try:
                fields = ['id', 'name', 'license_plate', 'active']
                odoo_vehicles = list(self._fleet_vehicle_search_read(
                    fields, [], include_archived=True,
                ))
                archived = self._fleet_vehicle_search_read(
                    fields, [['active', '=', False]], include_archived=True,
                )
                by_id = {int(v['id']): v for v in odoo_vehicles if v.get('id') is not None}
                for row in archived or []:
                    rid = row.get('id')
                    if rid is None:
                        continue
                    by_id[int(rid)] = row
                odoo_vehicles = list(by_id.values())
            except Exception as e2:
                empty['error'] = f'Error leyendo fleet.vehicle: {e2}'
                logger.error(f"[Odoo Adapter - Tenant {self.tenant_id}] {empty['error']}")
                return empty

        if not isinstance(odoo_vehicles, list):
            empty['error'] = 'Respuesta inválida de Odoo para fleet.vehicle.'
            return empty

        # Fuente de verdad del flag active (aunque search_read lo omita)
        try:
            active_map = self._odoo_read_active_map(
                'fleet.vehicle',
                [v['id'] for v in odoo_vehicles if v.get('id') is not None],
            )
            for v in odoo_vehicles:
                info = active_map.get(int(v['id'])) if v.get('id') is not None else None
                if info is not None and 'active' in info:
                    v['active'] = bool(info['active'])
        except Exception as exc:
            logger.warning(
                "[Odoo Adapter - Tenant %s] active_map flota: %s",
                self.tenant_id, exc,
            )

        # Cache marca desde fleet.vehicle.model si no hay brand_id en vehicle
        model_brand_cache = {}
        need_model_brand = 'brand_id' not in fields and 'model_id' in fields
        if need_model_brand and self._odoo_model_exists('fleet.vehicle.model'):
            model_fields = self._odoo_fields_get('fleet.vehicle.model')
            brand_field = 'brand_id' if 'brand_id' in model_fields else None
            if brand_field:
                model_ids = sorted({
                    self._m2o_id_name(v.get('model_id'))[0]
                    for v in odoo_vehicles if v.get('model_id')
                } - {None})
                if model_ids:
                    try:
                        models_rows = self.models.execute_kw(
                            self.db_name, self.uid, self.pwd,
                            'fleet.vehicle.model', 'search_read',
                            [[('id', 'in', model_ids)]],
                            {'fields': ['id', brand_field]},
                        )
                        for row in models_rows or []:
                            _, bname = self._m2o_id_name(row.get(brand_field))
                            model_brand_cache[row['id']] = bname or ''
                    except Exception as e:
                        logger.warning(
                            f"[Odoo Adapter - Tenant {self.tenant_id}] "
                            f"No se pudo resolver marca vía model: {e}"
                        )

        # Índice local por matrícula normalizada (huérfanos sin link Odoo)
        locals_by_plate = {}
        for loc in Vehiculo.query.all():
            key = self._norm_matricula(loc.matricula)
            if key and key not in locals_by_plate:
                locals_by_plate[key] = loc

        diff = {'nuevos': [], 'actualizados': [], 'sin_cambios': [], 'error': None}
        seen_odoo_ids = set()

        for veh in odoo_vehicles:
            seen_odoo_ids.add(str(veh['id']))
            model_id, modelo_name = self._m2o_id_name(veh.get('model_id'))
            marca = ''
            if 'brand_id' in fields:
                _, marca = self._m2o_id_name(veh.get('brand_id'))
                marca = marca or ''
            elif model_id and model_id in model_brand_cache:
                marca = model_brand_cache[model_id]

            driver_partner_id, driver_name = self._m2o_id_name(veh.get('driver_id'))
            matricula = (veh.get('license_plate') or '') if isinstance(veh.get('license_plate'), str) else ''
            matricula = matricula.strip() or None
            nombre = (veh.get('name') or matricula or f"Vehículo {veh['id']}").strip()
            # Sin campo active en la fila → no asumir True (archivados quedarían vivos).
            if 'active' in veh:
                active = bool(veh.get('active'))
            else:
                active = True

            data = {
                'odoo_id': veh['id'],
                'nombre': nombre,
                'matricula': matricula,
                'marca': marca or None,
                'modelo': (modelo_name or None),
                'active': active,
                'driver_partner_id': driver_partner_id,
                'driver_name': driver_name,
                'cambios': {},
            }

            local = Vehiculo.query.filter(
                Vehiculo.external_ids['odoo'].astext == str(veh['id'])
            ).first()
            if not local and matricula:
                local = locals_by_plate.get(self._norm_matricula(matricula))
                if not local:
                    local = Vehiculo.query.filter(Vehiculo.matricula == matricula).first()

            if local:
                data['local_id'] = local.id
                if (local.nombre or '') != nombre:
                    data['cambios']['Nombre'] = f"{local.nombre} ➔ {nombre}"
                if self._norm_matricula(local.matricula) != self._norm_matricula(matricula):
                    if (local.matricula or '') != (matricula or ''):
                        data['cambios']['Matrícula'] = f"{local.matricula or '—'} ➔ {matricula or '—'}"
                if (local.marca or '') != (marca or ''):
                    data['cambios']['Marca'] = f"{local.marca or '—'} ➔ {marca or '—'}"
                if (local.modelo or '') != (modelo_name or ''):
                    data['cambios']['Modelo'] = f"{local.modelo or '—'} ➔ {modelo_name or '—'}"
                if bool(local.active) != bool(active):
                    data['cambios']['Activo'] = f"{local.active} ➔ {active}"

                if data['cambios'] or not (local.external_ids or {}).get('odoo'):
                    diff['actualizados'].append(data)
                else:
                    diff['sin_cambios'].append(data)
            else:
                # También los archivados: entran en SignaPlan como inactivos
                # (visibles en flota con filtro, no asignables).
                if not active:
                    data['cambios']['Activo'] = 'nuevo archivado en Odoo ➔ inactivo'
                diff['nuevos'].append(data)

        # Enlazados locales cuyo id Odoo ya no existe (borrado, no solo archivo).
        local_odoo_vehicles = Vehiculo.query.filter(
            Vehiculo.external_ids.has_key('odoo'),
            Vehiculo.external_ids['odoo'].astext.isnot(None),
            Vehiculo.external_ids['odoo'].astext != '',
        ).all()
        for local in local_odoo_vehicles:
            odoo_id = str((local.external_ids or {}).get('odoo') or '').strip()
            if not odoo_id or odoo_id in seen_odoo_ids:
                continue
            if not bool(local.active):
                continue
            diff['actualizados'].append({
                'local_id': local.id,
                'odoo_id': int(odoo_id) if odoo_id.isdigit() else odoo_id,
                'nombre': local.nombre,
                'matricula': local.matricula,
                'marca': local.marca,
                'modelo': local.modelo,
                'active': False,
                'driver_partner_id': local.odoo_driver_partner_id,
                'driver_name': local.odoo_driver_name,
                'cambios': {
                    'Activo': f"{local.active} ➔ False",
                },
            })

        return diff

    def get_odometros_diarios(self, fecha=None, fecha_hasta=None):
        """Lee fleet.vehicle.odometer; fields_get para nombres de campo variables."""
        import logging
        from datetime import date as date_cls

        logger = logging.getLogger(__name__)

        if not fecha:
            fecha = date_cls.today().strftime('%Y-%m-%d')
        if not fecha_hasta:
            fecha_hasta = fecha

        if not self._odoo_model_exists('fleet.vehicle.odometer'):
            logger.warning(
                f"[Odoo Adapter - Tenant {self.tenant_id}] "
                "fleet.vehicle.odometer no disponible."
            )
            return []

        available = self._odoo_fields_get('fleet.vehicle.odometer')
        if not available:
            return []

        # Campos comunes según versión / customizaciones Soltec
        vehicle_field = next(
            (c for c in ('vehicle_id', 'fleet_vehicle_id', 'vehiculo_id') if c in available),
            None,
        )
        value_field = next(
            (c for c in ('value', 'odometer', 'km', 'kilometros') if c in available),
            None,
        )
        date_field = next(
            (c for c in ('date', 'odometer_date', 'fecha') if c in available),
            None,
        )
        driver_field = next(
            (
                c for c in (
                    'driver_id', 'partner_id', 'employee_id',
                    'create_uid', 'user_id',
                ) if c in available
            ),
            None,
        )

        if not vehicle_field or not value_field or not date_field:
            logger.error(
                f"[Odoo Adapter - Tenant {self.tenant_id}] "
                f"odómetro: faltan campos obligatorios "
                f"(vehicle={vehicle_field}, value={value_field}, date={date_field}). "
                f"Disponibles: {sorted(available.keys())}"
            )
            return []

        fields = [vehicle_field, value_field, date_field]
        if driver_field:
            fields.append(driver_field)

        domain = [
            (date_field, '>=', fecha),
            (date_field, '<=', fecha_hasta),
        ]

        try:
            rows = self.models.execute_kw(
                self.db_name, self.uid, self.pwd,
                'fleet.vehicle.odometer', 'search_read',
                [domain],
                {'fields': fields, 'order': f'{date_field} asc, id asc', 'limit': 10000},
            )
        except Exception as e:
            logger.error(
                f"[Odoo Adapter - Tenant {self.tenant_id}] "
                f"Error leyendo fleet.vehicle.odometer: {e}"
            )
            return []

        if not isinstance(rows, list):
            return []

        result = []
        for row in rows:
            veh_id, _ = self._m2o_id_name(row.get(vehicle_field))
            if veh_id is None and isinstance(row.get(vehicle_field), int):
                veh_id = row.get(vehicle_field)
            if not veh_id:
                continue

            raw_date = row.get(date_field)
            if not raw_date:
                continue
            date_str = str(raw_date)[:10]

            raw_val = row.get(value_field)
            try:
                value = float(raw_val) if raw_val not in (False, None, '') else None
            except (TypeError, ValueError):
                value = None

            driver_partner_id, driver_name = None, None
            if driver_field:
                driver_partner_id, driver_name = self._m2o_id_name(row.get(driver_field))
                # create_uid / user_id son res.users; el nombre sigue siendo útil
                if driver_field in ('create_uid', 'user_id') and driver_partner_id:
                    # Conservamos el id de user Odoo solo como referencia débil
                    pass

            result.append({
                'odoo_vehicle_id': int(veh_id),
                'date': date_str,
                'value': value,
                'driver_partner_id': int(driver_partner_id) if driver_partner_id else None,
                'driver_name': driver_name,
            })

        return result

    def get_viajes_diarios(self, fecha=None, fecha_hasta=None):
        """
        Viajes Soltec: tms.shipment confirmed.
        Día de uso = date_start..date_end (fallback: date de registro).
        """
        import logging
        from datetime import date as date_cls, datetime as dt_cls

        logger = logging.getLogger(__name__)

        if not fecha:
            fecha = date_cls.today().strftime('%Y-%m-%d')
        if not fecha_hasta:
            fecha_hasta = fecha

        model = 'tms.shipment'
        try:
            from app.models import ConfiguracionGlobal
            conf = ConfiguracionGlobal.query.filter_by(clave='odoo_viaje_model').first()
            if conf and (conf.valor or '').strip():
                model = conf.valor.strip()
        except Exception:
            pass

        if not self._odoo_model_exists(model):
            logger.error(
                f"[Odoo Adapter - Tenant {self.tenant_id}] "
                f"Modelo de viajes '{model}' no existe."
            )
            self.last_viajes_error = f"Modelo de viajes '{model}' no existe en Odoo."
            return []

        available = self._odoo_fields_get(model) or {}

        def _has(*names):
            for n in names:
                if n in available:
                    return n
            return None

        f_vehicle = _has('bim_transport_equipment_id', 'vehicle_id', 'equipo_id')
        f_date = _has('date')
        f_start = _has('date_start', 'fecha_inicio')
        f_end = _has('date_end', 'fecha_fin')
        f_km0 = _has('begin_kilometers', 'km_start', 'km_inicial')
        f_km1 = _has('end_kilometers', 'km_end', 'km_final')
        f_driver = _has('driver_id')
        f_qty = _has('qty')
        f_previsto = _has('km_previsto')
        f_desvio = _has('desvio')
        f_state = _has('state')
        f_name = _has('name')
        f_origin = _has('bim_project_origin_id')
        f_dest = _has('bim_project_destination_id')
        f_nota = _has('x_studio_nota', 'nota')
        f_reviewed = _has('reviewed')

        if not f_vehicle:
            logger.error(
                f"[Odoo Adapter - Tenant {self.tenant_id}] "
                f"{model}: falta equipo/vehículo. Campos: {sorted(available.keys())}"
            )
            return []

        fields = ['id', f_vehicle]
        for f in (
            f_date, f_start, f_end, f_km0, f_km1, f_driver, f_qty,
            f_previsto, f_desvio, f_state, f_name, f_origin, f_dest, f_nota, f_reviewed,
        ):
            if f and f not in fields:
                fields.append(f)

        # Dominio SIMPLE y correcto (notación polaca Odoo):
        # confirmed AND (
        #   date_start en rango
        #   OR (date_end cubre el rango)
        #   OR date registro en rango  ← catch-up
        # )
        leafs = []
        if f_start:
            leafs.append('&')
            leafs.append((f_start, '>=', fecha))
            leafs.append((f_start, '<=', fecha_hasta))
        if f_start and f_end:
            leafs.append('&')
            leafs.append('&')
            leafs.append((f_end, '!=', False))
            leafs.append((f_end, '>=', fecha))
            leafs.append((f_start, '<=', fecha_hasta))
        if f_date:
            leafs.append('&')
            leafs.append((f_date, '>=', f'{fecha} 00:00:00'))
            leafs.append((f_date, '<=', f'{fecha_hasta} 23:59:59'))

        n_branches = (1 if f_start else 0) + (1 if (f_start and f_end) else 0) + (1 if f_date else 0)
        if n_branches == 0:
            domain = [('state', '=', 'confirmed')] if f_state else []
        else:
            ors = ['|'] * (n_branches - 1) if n_branches > 1 else []
            domain = ors + leafs
            if f_state:
                domain = ['&', ('state', '=', 'confirmed')] + domain

        # Paginado: no depender de un único search_read enorme
        rows = []
        offset = 0
        page = 2000
        try:
            while True:
                chunk = self.models.execute_kw(
                    self.db_name, self.uid, self.pwd,
                    model, 'search_read',
                    [domain],
                    {
                        'fields': fields,
                        'order': 'id asc',
                        'limit': page,
                        'offset': offset,
                    },
                )
                if not isinstance(chunk, list) or not chunk:
                    break
                rows.extend(chunk)
                if len(chunk) < page:
                    break
                offset += page
                if offset > 100000:
                    break
        except Exception as e:
            logger.error(
                f"[Odoo Adapter - Tenant {self.tenant_id}] "
                f"Error leyendo {model}: {e} domain={domain}"
            )
            # Distinguir «Odoo falló» de «0 viajes»: quien sincroniza no debe borrar nada.
            self.last_viajes_error = f"Error leyendo viajes de Odoo: {e}"
            return []

        def _as_date(raw):
            if not raw or raw is False:
                return None
            s = str(raw).strip()[:10]
            try:
                dt_cls.strptime(s, '%Y-%m-%d')
                return s
            except ValueError:
                return None

        def _as_float(raw):
            try:
                return float(raw) if raw not in (False, None, '') else None
            except (TypeError, ValueError):
                return None

        def _m2o_label(raw):
            return self._m2o_id_name(raw)

        result = []
        for row in rows:
            if f_state and row.get(f_state) not in (None, False, 'confirmed'):
                continue

            veh_id, veh_name = _m2o_label(row.get(f_vehicle))
            if not veh_id:
                continue

            d_reg = _as_date(row.get(f_date)) if f_date else None
            d_start = _as_date(row.get(f_start)) if f_start else None
            d_end = _as_date(row.get(f_end)) if f_end else None
            # Día de uso real: ficha; si falta, fecha de registro
            if not d_start:
                d_start = d_reg
            if not d_end:
                d_end = d_start
            if not d_start:
                continue
            if d_end < d_start:
                d_start, d_end = d_end, d_start

            driver_partner_id, driver_name = (None, None)
            if f_driver:
                driver_partner_id, driver_name = _m2o_label(row.get(f_driver))

            origin_id, origin_name = (None, None)
            dest_id, dest_name = (None, None)
            if f_origin:
                origin_id, origin_name = _m2o_label(row.get(f_origin))
            if f_dest:
                dest_id, dest_name = _m2o_label(row.get(f_dest))

            km_start = _as_float(row.get(f_km0)) if f_km0 else None
            km_end = _as_float(row.get(f_km1)) if f_km1 else None
            qty = _as_float(row.get(f_qty)) if f_qty else None
            if qty is None and km_start is not None and km_end is not None:
                qty = km_end - km_start

            result.append({
                'odoo_vehicle_id': int(veh_id),
                'odoo_vehicle_name': veh_name,
                'odoo_viaje_id': int(row['id']) if row.get('id') else None,
                'code': row.get(f_name) if f_name else None,
                'state': row.get(f_state) if f_state else None,
                'date_registro': d_reg or d_end,
                'date_start': d_start,
                'date_end': d_end,
                'km_start': km_start,
                'km_end': km_end,
                'qty_km': qty,
                'km_previsto': _as_float(row.get(f_previsto)) if f_previsto else None,
                'desvio': _as_float(row.get(f_desvio)) if f_desvio else None,
                'driver_partner_id': int(driver_partner_id) if driver_partner_id else None,
                'driver_name': driver_name,
                'obra_origen': origin_name,
                'obra_destino': dest_name,
                'obra_origen_id': int(origin_id) if origin_id else None,
                'obra_destino_id': int(dest_id) if dest_id else None,
                'nota': row.get(f_nota) if f_nota else None,
                'reviewed': bool(row.get(f_reviewed)) if f_reviewed else None,
                'source_model': model,
            })

        # Diagnóstico de fechas (para cazar el colapso a pocos días)
        starts = [r['date_start'] for r in result]
        unique_starts = sorted(set(starts))
        logger.info(
            f"[Odoo Adapter - Tenant {self.tenant_id}] "
            f"viajes ({model}): {len(result)} rows, "
            f"date_start unicos={len(unique_starts)}, "
            f"min={unique_starts[0] if unique_starts else None}, "
            f"max={unique_starts[-1] if unique_starts else None}, "
            f"domain={domain}"
        )

        # Si date_start viene colapsado (p.ej. computed=hoy para todos),
        # el día de uso real pasa a ser la fecha de registro del viaje.
        if len(result) >= 200 and len(unique_starts) <= 5:
            logger.warning(
                f"[Odoo Adapter - Tenant {self.tenant_id}] "
                f"date_start colapsado ({len(unique_starts)} únicos / {len(result)} viajes). "
                f"Usando date (registro) como día de uso."
            )
            for r in result:
                d = r.get('date_registro') or r['date_start']
                r['date_start'] = d
                r['date_end'] = d
                r['_fecha_desde_registro'] = True

        return result

    # ------------------------------------------------------------------
    # Contratos de asistencia (tarifa €/h empresa + obra)
    # ------------------------------------------------------------------

    def _contrato_line_model(self):
        """(campo One2many, modelo línea) en partner.attendance.contract."""
        meta = self._odoo_fields_get('partner.attendance.contract') or {}
        for fname in (
            'lines_ids', 'line_ids', 'operator_line_ids',
            'employee_line_ids', 'worker_line_ids',
        ):
            rel = (meta.get(fname) or {}).get('relation')
            if rel:
                return fname, rel
        for fname, fmeta in meta.items():
            if not isinstance(fmeta, dict):
                continue
            if fmeta.get('type') != 'one2many':
                continue
            rel = fmeta.get('relation') or ''
            name = (fname or '').lower()
            if rel and ('line' in name or 'line' in rel.lower()):
                return fname, rel
        return None, None

    def get_attendance_contract_rates(
        self, *, partner_id, project_id, on_date=None,
        date_from=None, date_to=None,
    ):
        """Tarifa vigente de partner.attendance.contract para empresa+obra.

        Líneas por operario permiten override personal del hourly_rate base.
        `lines` indexa por id Odoo del operario (partner y/o employee).

        Con `date_from`+`date_to` busca un contrato que solape ese rango
        (p. ej. el mes de certificación), no solo el vigente «hoy».
        """
        if not partner_id or not project_id:
            return None
        if not self._odoo_model_exists('partner.attendance.contract'):
            return None

        from datetime import date as _date
        d_from = (str(date_from)[:10] if date_from else None) or None
        d_to = (str(date_to)[:10] if date_to else None) or None
        if d_from and d_to:
            cache_key = (int(partner_id), int(project_id), f'{d_from}:{d_to}')
            domain = [
                ('partner_id', '=', int(partner_id)),
                ('project_id', '=', int(project_id)),
                ('date_start', '<=', d_to),
                '|', ('date_end', '=', False), ('date_end', '>=', d_from),
            ]
        else:
            fecha = (on_date or _date.today().isoformat())[:10]
            cache_key = (int(partner_id), int(project_id), fecha)
            domain = [
                ('partner_id', '=', int(partner_id)),
                ('project_id', '=', int(project_id)),
                ('date_start', '<=', fecha),
                '|', ('date_end', '=', False), ('date_end', '>=', fecha),
            ]
        cache = getattr(self, '_contract_rate_cache', None)
        if cache is None:
            cache = {}
            self._contract_rate_cache = cache
        if cache_key in cache:
            return cache[cache_key]
        line_field, line_model = self._contrato_line_model()
        contract_fields = [
            'id', 'name', 'hourly_rate',
            'date_start', 'date_end', 'state',
        ]
        if line_field:
            contract_fields.append(line_field)
        try:
            rows = self.models.execute_kw(
                self.db_name, self.uid, self.pwd,
                'partner.attendance.contract', 'search_read',
                [domain],
                {
                    'fields': contract_fields,
                    'order': 'date_start desc, id desc',
                    'limit': 20,
                },
            ) or []
        except Exception as exc:
            logger.warning(
                '[Odoo Adapter - Tenant %s] contratos asistencia: %s',
                self.tenant_id, exc,
            )
            cache[cache_key] = None
            return None

        if not rows:
            cache[cache_key] = None
            return None

        preferred = {
            'open', 'running', 'active', 'confirmed', 'progress',
            'en_curso', 'activo', 'confirmado',
        }
        chosen = None
        for row in rows:
            state = str(row.get('state') or '').strip().lower()
            if not state or state in preferred:
                chosen = row
                break
        if chosen is None:
            chosen = rows[0]

        lines_map = {}
        line_ids = chosen.get(line_field) if line_field else None
        line_ids = line_ids or []
        if line_model and line_ids:
            try:
                line_meta = self._odoo_fields_get(line_model) or {}
                person_field = None
                for cand in (
                    'partner_id', 'employee_id', 'operator_id',
                    'worker_id', 'user_id', 'operario_id',
                ):
                    if cand in line_meta:
                        person_field = cand
                        break
                rate_field = None
                for cand in (
                    'hourly_rate', 'cost_hour', 'price_unit',
                    'amount', 'rate', 'precio_hora',
                ):
                    if cand in line_meta:
                        rate_field = cand
                        break
                if person_field and rate_field:
                    line_rows = self.models.execute_kw(
                        self.db_name, self.uid, self.pwd,
                        line_model, 'read',
                        [line_ids, [person_field, rate_field]],
                    ) or []
                    for line in line_rows:
                        op_id, _ = self._m2o_id_name(line.get(person_field))
                        rate = line.get(rate_field)
                        if op_id and rate not in (None, False):
                            try:
                                lines_map[int(op_id)] = float(rate)
                            except (TypeError, ValueError):
                                pass
            except Exception as exc:
                logger.warning(
                    '[Odoo Adapter - Tenant %s] líneas contrato asistencia: %s',
                    self.tenant_id, exc,
                )

        base = chosen.get('hourly_rate')
        try:
            base_f = float(base) if base not in (None, False) else 0.0
        except (TypeError, ValueError):
            base_f = 0.0

        payload = {
            'contract_id': chosen.get('id'),
            'name': (chosen.get('name') or '').strip() or f"#{chosen.get('id')}",
            'hourly_rate': base_f,
            'lines': lines_map,
            'date_start': chosen.get('date_start') or None,
            'date_end': chosen.get('date_end') or None,
            'state': chosen.get('state') or '',
        }
        cache[cache_key] = payload
        return payload

    def list_attendance_contracts(self, partner_id, project_id):
        """Lista vigencias de partner.attendance.contract para empresa+obra."""
        if not partner_id or not project_id:
            return []
        if not self._odoo_model_exists('partner.attendance.contract'):
            return []
        cache = getattr(self, '_contract_list_cache', None)
        if cache is None:
            cache = {}
            self._contract_list_cache = cache
        cache_key = (int(partner_id), int(project_id))
        if cache_key in cache:
            return cache[cache_key]
        try:
            rows = self.models.execute_kw(
                self.db_name, self.uid, self.pwd,
                'partner.attendance.contract', 'search_read',
                [[
                    ('partner_id', '=', int(partner_id)),
                    ('project_id', '=', int(project_id)),
                ]],
                {
                    'fields': ['id', 'date_start', 'date_end', 'state'],
                    'order': 'date_start asc, id asc',
                    'limit': 80,
                },
            ) or []
        except Exception as exc:
            logger.warning(
                '[Odoo Adapter - Tenant %s] listar contratos asistencia: %s',
                self.tenant_id, exc,
            )
            cache[cache_key] = []
            return []
        preferred = {
            'open', 'running', 'active', 'confirmed', 'progress',
            'en_curso', 'activo', 'confirmado',
        }
        out = []
        for row in rows:
            state = str(row.get('state') or '').strip().lower()
            if state and state not in preferred:
                # Cancelados / borradores Odoo: no cuentan para el calendario.
                if state in ('cancel', 'cancelled', 'canceled', 'draft', 'borrador', 'done', 'closed', 'cerrado'):
                    continue
            out.append({
                'contract_id': row.get('id'),
                'date_start': row.get('date_start') or None,
                'date_end': row.get('date_end') or None,
                'state': row.get('state') or '',
            })
        cache[cache_key] = out
        return out
