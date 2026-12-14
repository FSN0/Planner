# app/models.py
from . import db, login_manager
from flask_login import UserMixin
from datetime import datetime, date, timezone
import hashlib
import random
from sqlalchemy.dialects.postgresql import JSONB


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)



# --- CONSTANTES DE ROLES ---
ROLE_OPERARIO = 'operario'
ROLE_JEFE = 'jefe_obra'
ROLE_RRHH = 'rrhh'
ROLE_ADMIN = 'admin'
ROLE_LABORAL = 'laboral'
# Admin de una subcontrata: portal de su empresa y, si se quiere, también operario.
ROLE_ADMIN_SUBCONTRATA = 'admin_subcontrata'
# RRHH = mismos permisos que laboral (hasta definir un ACL propio).
ROLES_LABORAL_LIKE = (ROLE_LABORAL, ROLE_RRHH)
# No se pueden renombrar ni borrar (comportamiento de la app).
ROLES_SYSTEM_LOCKED = frozenset({ROLE_ADMIN, ROLE_JEFE, ROLE_OPERARIO, ROLE_ADMIN_SUBCONTRATA})
# Roles de fábrica (siempre sembrados); laboral/rrhh sí se pueden renombrar.
ROLES_BUILTIN = (
    ROLE_ADMIN,
    ROLE_JEFE,
    ROLE_LABORAL,
    ROLE_RRHH,
    ROLE_OPERARIO,
    ROLE_ADMIN_SUBCONTRATA,
)
# Oficina: ocultos del cuadrante salvo que alguien les encienda el interruptor.
ROLES_OCULTOS_CUADRANTE = frozenset({ROLE_ADMIN, ROLE_JEFE, ROLE_LABORAL, ROLE_RRHH})
from sqlalchemy import event

# Esta función se dispara cada vez que SQLAlchemy hace una consulta
@event.listens_for(db.Model, 'before_insert', propagate=True)
def before_insert(mapper, connection, target):
    # Esto asegura que si estamos en un tenant, no intente insertar en public
    pass
class Tenant(db.Model):
    """
    Representa a cada cliente/empresa que contrata el SaaS.
    Este modelo reside estrictamente en el esquema 'public'.
    """
    __tablename__ = 'tenants'
    __table_args__ = {'schema': 'public'}  # Fuerza a que esta tabla viva siempre fuera de los esquemas aislados

    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(100), nullable=False)
    subdominio = db.Column(db.String(50), unique=True, nullable=False)  # Ej: 'soltec', 'acme'
    custom_domain = db.Column(db.String(255), unique=True, nullable=True)  # Ej: 'planner.empresa.com'
    schema_name = db.Column(db.String(50), unique=True, nullable=False) # Ej: 'tenant_soltec', 'tenant_acme'
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    # Soft-off: al desactivar se rellena; a +30 días se puede borrar el schema.
    deactivated_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    modulos_activos = db.Column(db.JSON, nullable=False, server_default='{}')

    # Freemium: free hasta N trabajadores; paid sin límite (salvo trato a medida).
    plan = db.Column(db.String(20), nullable=False, server_default='free')
    limite_empleados = db.Column(db.Integer, nullable=True)

    # Facturación: exempt = premium sin pasarela (demos, Soltec, cortesías).
    # stripe_* se rellenarán cuando exista cuenta Stripe real.
    billing_exempt = db.Column(db.Boolean, nullable=False, server_default='false', default=False)
    stripe_customer_id = db.Column(db.String(120), nullable=True)
    stripe_subscription_id = db.Column(db.String(120), nullable=True)

    # Consentimiento legal del alta autoservicio (versiones publicadas en /legal).
    legal_aceptado_at = db.Column(db.DateTime, nullable=True)
    legal_privacidad_version = db.Column(db.String(32), nullable=True)
    legal_condiciones_version = db.Column(db.String(32), nullable=True)

    # Opt-in LSSI/RGPD a comunicaciones comerciales (casilla aparte, no premarcada).
    marketing_consent_at = db.Column(db.DateTime, nullable=True)
    marketing_consent_ip = db.Column(db.String(64), nullable=True)
    marketing_consent_source = db.Column(db.String(40), nullable=True)

    def __repr__(self):
        return f'<Tenant {self.nombre} - Subdominio: {self.subdominio}>'


class SignupReservation(db.Model):
    """
    Alta pública pendiente de confirmar el correo.
    El tenant (schema) no existe hasta pulsar confirmar: así un email falso
    no deja un espacio usable ni quema el subdominio para siempre.
    """
    __tablename__ = 'signup_reservations'
    __table_args__ = (
        db.Index(
            'uq_signup_reservations_subdominio_live',
            'subdominio',
            unique=True,
            postgresql_where=db.text(
                "status IN ('pending', 'provisioning', 'ready')"
            ),
        ),
        db.Index('ix_signup_reservations_admin_email', 'admin_email'),
        {'schema': 'public'},
    )

    STATUS_PENDING = 'pending'
    STATUS_PROVISIONING = 'provisioning'
    STATUS_READY = 'ready'
    STATUS_FAILED = 'failed'
    STATUS_EXPIRED = 'expired'

    id = db.Column(db.Integer, primary_key=True)
    subdominio = db.Column(db.String(50), nullable=False)
    nombre_empresa = db.Column(db.String(100), nullable=False)
    admin_email = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    locale = db.Column(db.String(8), nullable=True)
    legal_privacidad_version = db.Column(db.String(32), nullable=True)
    legal_condiciones_version = db.Column(db.String(32), nullable=True)
    marketing_consent_at = db.Column(db.DateTime, nullable=True)
    marketing_consent_ip = db.Column(db.String(64), nullable=True)
    marketing_consent_source = db.Column(db.String(40), nullable=True)
    status = db.Column(
        db.String(20), nullable=False, default=STATUS_PENDING, server_default='pending'
    )
    tenant_id = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    expires_at = db.Column(db.DateTime, nullable=False)
    error_message = db.Column(db.String(255), nullable=True)

    def __repr__(self):
        return f'<SignupReservation {self.subdominio} {self.status}>'


class MarketingLead(db.Model):
    """
    Lead de marketing (contacto o alta con opt-in).
    Solo se usa marketing_consent=True para envíos comerciales.
    """
    __tablename__ = 'marketing_leads'
    __table_args__ = (
        db.Index('ix_marketing_leads_email', 'email'),
        db.Index('ix_marketing_leads_consent', 'marketing_consent', 'created_at'),
        {'schema': 'public'},
    )

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), nullable=False)
    nombre = db.Column(db.String(120), nullable=True)
    empresa = db.Column(db.String(160), nullable=True)
    source = db.Column(db.String(40), nullable=False)
    locale = db.Column(db.String(8), nullable=True)
    mensaje = db.Column(db.Text, nullable=True)
    marketing_consent = db.Column(db.Boolean, nullable=False, default=False, server_default='false')
    marketing_consent_at = db.Column(db.DateTime, nullable=True)
    marketing_consent_ip = db.Column(db.String(64), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    def __repr__(self):
        return f'<MarketingLead {self.email} consent={self.marketing_consent}>'


def generate_random_color():
    """Genera un color pastel aleatorio para las obras/empresas."""
    palette = ["#a8d5ba", "#f4d06f", "#f7a072", "#d291bc", "#b8a9c9",
               "#a3cef1", "#c2b9b0", "#e3d4b9", "#9dc08b", "#c8d6e5"]
    return random.choice(palette)

class Company(db.Model):
    """
    Representa empresas. Puede ser la empresa 'madre' (Interna) o subcontratas.
    is_internal: True si es la empresa propia, False si es externa.
    """
    __tablename__ = 'companies'
    id = db.Column(db.Integer, primary_key=True)
    
    # Identificador único corto (ej: "EMPRESA_A", "ELEC_PEPE")
    code = db.Column(db.String(20), unique=True, nullable=True) 
    nombre = db.Column(db.String(100), nullable=False)
    nif = db.Column(db.String(20), nullable=True)
    
    external_ids = db.Column(JSONB, server_default='{}', nullable=False)
    
    descripcion = db.Column(db.Text)
    gremio = db.Column(db.String(100)) # Ej: Electricidad, Albañilería
    
    email = db.Column(db.String(120), nullable=True) # Email de contacto principal
    color = db.Column(db.String(7), nullable=True, default=generate_random_color)
    
    # Flag clave para distinguir personal propio de subcontratado
    is_internal = db.Column(db.Boolean, nullable=False, default=False)
    # Archivo sin borrado: baja de subcontrata / sin personal activo.
    active = db.Column(db.Boolean, nullable=False, default=True, server_default='true')
    # Precio hora override manual de certificación. Vacío = contrato de asistencia Odoo.
    precio_hora = db.Column(db.Numeric(10, 2), nullable=True)
    
    @property
    def codigo_visible(self):
        """Código para pantalla: vacío si falta (algunas altas guardaron el texto «None»)."""
        c = (self.code or '').strip()
        return '' if c.lower() in ('', 'none', 'null') else c

    def __repr__(self):
        return f'<Company {self.nombre} ({self.code})>'



class User(UserMixin, db.Model):
    """
    Modelo unificado de Usuario (Admin, Jefes, RRHH, Operarios).
    """
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)

    
    external_ids = db.Column(JSONB, server_default='{}', nullable=False)
    
    # Autenticación
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(128), nullable=False)
    auth_source_last = db.Column(db.String(20), nullable=True)
    odoo_verified_at = db.Column(db.DateTime, nullable=True)
    odoo_password_sig = db.Column(db.String(64), nullable=True)
    odoo_fallback_disabled = db.Column(
        db.Boolean, nullable=False, default=False, server_default='false'
    )
    # PIN numérico para la PWA de fichaje (DNI + PIN). Independiente del login web.
    pin_hash = db.Column(db.String(255), nullable=True)
    # True si el PIN fue generado y aún no lo ha cambiado el trabajador en la app.
    pin_must_change = db.Column(
        db.Boolean, nullable=False, default=False, server_default='false'
    )
    # Bloqueo temporal tras intentos fallidos de PIN (anti fuerza bruta suave).
    pin_failed_attempts = db.Column(
        db.Integer, nullable=False, default=0, server_default='0'
    )
    pin_locked_until = db.Column(db.DateTime, nullable=True)
    role = db.Column(db.String(40), nullable=False)  # admin, jefe_obra, roles custom…
    
    # Datos Personales
    name = db.Column(db.String(100), nullable=False)
    lastname = db.Column(db.String(100), nullable=False)
    dni = db.Column(db.String(20), unique=True, nullable=False)
    
    # Datos de Empresa  
    company_id = db.Column(db.Integer, db.ForeignKey('companies.id'), nullable=True)
    company_rel = db.relationship('Company', backref='users')

    # Datos Profesionales
    categoria_profesional = db.Column(db.String(100), nullable=True) # Ej: Oficial 1ª, Peón

    # Estados y Ciclo de vida
    active = db.Column(db.Boolean, default=False)  # Aprobado por RRHH (para operarios)
    is_deleted = db.Column(db.Boolean, default=False)  # Soft delete
    # Motivo de inactividad: pending | manual | odoo | deleted | merged
    deactivation_reason = db.Column(db.String(40), nullable=True)
    deactivated_at = db.Column(db.DateTime, nullable=True)
    deactivated_by_id = db.Column(
        db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True
    )
    deactivated_by = db.relationship(
        'User',
        foreign_keys=[deactivated_by_id],
        remote_side=[id],
        post_update=True,
    )
    # En el alta nueva el admin nace ya verificado. En cuentas antiguas
    # puede quedar False; no bloquea el login.
    email_verified = db.Column(
        db.Boolean, nullable=False, default=False, server_default='false'
    )
    # Login web (legacy; acceso gobernado por auth_mode + permisos).
    web_access = db.Column(
        db.Boolean, nullable=False, default=False, server_default='false'
    )
    # pin | password | both — operario por defecto pin; oficina password.
    auth_mode = db.Column(
        db.String(16), nullable=False, default='password', server_default='password'
    )
    # Interruptor de cuadrante, independiente del rol.
    visible_en_cuadrante = db.Column(
        db.Boolean, nullable=False, default=False, server_default='false'
    )
    # contratacion | fase2. Vacío = persona ya operativa (o nunca pasó por alta).
    hiring_state = db.Column(db.String(20), nullable=True)
    fecha_inicio = db.Column(db.Date, nullable=True)
    telefono = db.Column(db.String(40), nullable=True)
    talla_ropa = db.Column(db.String(40), nullable=True)
    numero_cuenta = db.Column(db.String(64), nullable=True)
    # Hueco para la firma del contrato. Sin pantalla todavía.
    firma_contrato_estado = db.Column(
        db.String(20), nullable=False, default='pendiente', server_default='pendiente'
    )
    
    # Configuración
    receive_emails = db.Column(db.Boolean, default=True)
    # Idioma de interfaz (es, en, pt, fr). None → detección automática.
    locale = db.Column(db.String(8), nullable=True)
    # Preferencias del menú lateral: secciones, orden, títulos, ocultos.
    sidebar_prefs = db.Column(JSONB, server_default='{}', nullable=False)
    # Preferencias personales de avisos UI (badges): qué contadores ver.
    ui_notif_prefs = db.Column(JSONB, server_default='{}', nullable=False)
    especialidad = db.Column(db.String(100), nullable=True) # Electricista, Fontanero, Albañil...
    
    # Programación de estados (Activación/Desactivación futura)
    scheduled_activation_date = db.Column(db.Date, nullable=True)
    scheduled_deactivation_date = db.Column(db.Date, nullable=True)

    # Relación con documentos
    
    
    def get_id(self):
        """Id para Flask-Login ligado al tenant: "<tenant_id>:<user_id>".

        La cookie remember_token firma este valor; sin el tenant, la cookie de
        un usuario del tenant A servía para entrar como el mismo id en B.
        """
        tenant = getattr(g, 'current_tenant', None) if has_app_context() else None
        if tenant is not None:
            return f"{tenant.id}:{self.id}"
        return str(self.id)

    @property
    def is_active(self):
        """Flask-Login usa esta propiedad para permitir/denegar el login.

        Sobreescribimos UserMixin (que siempre devolvía True) para que los
        usuarios no aprobados por RRHH (active=False) o eliminados no puedan
        iniciar sesión.
        """
        return bool(self.active) and not bool(self.is_deleted)

    @property
    def inactive_reason_label(self):
        """Texto para tooltip cuando el usuario no está operativo."""
        from app.services.i18n_service import translate

        if self.active and not self.is_deleted:
            return ''

        if self.is_deleted or self.deactivation_reason in ('deleted', 'merged'):
            ext = self.external_ids or {}
            if self.deactivation_reason == 'merged' or ext.get('merged_into_user_id'):
                nombre = (ext.get('merged_into_label') or '').strip()
                if nombre:
                    base = translate('Unificado en {nombre}', nombre=nombre)
                else:
                    base = translate('Unificado por conciliación de personal')
            else:
                base = translate('Eliminado (archivado)')
        elif self.scheduled_activation_date and not self.active:
            base = translate(
                'Activación programada para el {fecha}',
                fecha=self.scheduled_activation_date.strftime('%d/%m/%Y'),
            )
            return base
        elif self.deactivation_reason == 'odoo':
            base = translate('Baja por sincronización Odoo')
        elif self.deactivation_reason == 'manual':
            base = translate('Baja manual')
        elif self.deactivation_reason == 'pending':
            # Seguridad: vinculado a Odoo no es «pendiente de alta»
            ext = self.external_ids or {}
            if ext.get('odoo'):
                base = translate('Baja por sincronización Odoo')
            else:
                base = translate('Pendiente de activación')
        else:
            ext = self.external_ids or {}
            if ext.get('odoo') and not self.active:
                base = translate('Baja por sincronización Odoo')
            else:
                base = translate('Inactivo (motivo no registrado)')

        if self.deactivated_at and (
            self.deactivation_reason in ('manual', 'odoo', 'deleted', 'merged')
            or (
                (self.external_ids or {}).get('odoo')
                and self.deactivation_reason in (None, '', 'pending')
            )
        ):
            return f"{base} · {self.deactivated_at.strftime('%d/%m/%Y')}"
        return base

    @property
    def reputation_score(self):
        """
        Media de valoraciones activas en formato v2 (actitud/conocimiento 0–5).
        Las antiguas (−3…+3) no entran en la media; siguen visibles en el historial.
        """
        if not hasattr(self, 'ratings_received'):
            return 0.0

        from app.services.rating_service import rating_display_score, rating_is_v2

        valid = [
            r for r in self.ratings_received
            if r.is_active and rating_is_v2(r)
        ]
        if not valid:
            return 0.0
        total = sum(rating_display_score(r) for r in valid)
        return round(total / len(valid), 1)

    @property
    def reputation_count(self):
        """Número de valoraciones activas que cuentan para la reputación (v2)."""
        if not hasattr(self, 'ratings_received'):
            return 0
        from app.services.rating_service import rating_is_v2
        return sum(1 for r in self.ratings_received if r.is_active and rating_is_v2(r))
    
    @property
    def tipo_empleado(self):
        """Devuelve 'INTERNO' o 'EXTERNO' según la empresa asignada."""
        if self.company_rel and self.company_rel.is_internal:
            return 'INTERNO'
        return 'EXTERNO'

    def soft_delete(self, actor_id=None):
        """
        Marca al usuario como eliminado, libera su DNI (añadiendo sufijo)
        y elimina asignaciones futuras para liberar planificación.
        """
        from app.utils.timezone_utils import today_local, utc_now
        today = today_local()
        new_dni = f"{self.dni}-del-{self.id}"
        self.dni = new_dni[:20]
        
        self.is_deleted = True
        self.active = False
        self.deactivation_reason = 'deleted'
        self.deactivated_at = utc_now()
        self.deactivated_by_id = int(actor_id) if actor_id else None
        self.scheduled_activation_date = None
        self.scheduled_deactivation_date = None

        if self.role in (ROLE_OPERARIO, ROLE_ADMIN_SUBCONTRATA):
            from app.models import Asignacion
            from app.services.core_assignment_service import CoreAssignmentService
            future_assignments = Asignacion.query.filter(
                Asignacion.user_id == self.id,
                Asignacion.fecha > today
            ).all()
            for assignment in future_assignments:
                CoreAssignmentService.desasignar(
                    assignment.user_id, assignment.obra_id, assignment.fecha,
                    actor_id or 1, "Baja de Empleado"
                )

        # Si es jefe, quitarle la jefatura de obras activas
        elif self.role in [ROLE_JEFE, ROLE_ADMIN]:
            from app.models import Obra
            active_obras = Obra.query.filter(
                Obra.jefe_obra_id == self.id,
                Obra.fecha_fin >= today
            ).all()
            for obra in active_obras:
                obra.jefe_obra_id = None

    def __repr__(self):
        return f'<User {self.email} - {self.role}>'


@event.listens_for(User, 'init')
def _user_visible_cuadrante_por_rol(target, args, kwargs):
    """Oficina oculta; operario y admin de subcontrata visibles, salvo que se diga."""
    if 'visible_en_cuadrante' in kwargs:
        return
    role = kwargs.get('role')
    kwargs['visible_en_cuadrante'] = role in (ROLE_OPERARIO, ROLE_ADMIN_SUBCONTRATA)


from flask import g, has_app_context, session

@login_manager.user_loader
def load_user(user_id):
    # Asegurarnos de que hay un tenant activo en la petición actual
    if not hasattr(g, 'current_tenant') or not g.current_tenant:
        return None

    # SEGURIDAD SAAS: cookie de sesión de otro tenant → no.
    # Si solo queda remember_token (sesión caducada al cerrar el navegador),
    # tenant_id falta: el host ya fijó el schema; rehidratamos tenant_id.
    stored = session.get('tenant_id')
    if stored is not None and stored != g.current_tenant.id:
        return None

    # El id lleva el tenant ("<tenant_id>:<user_id>"); debe ser el del host.
    # Formato antiguo (solo user_id): únicamente con sesión del mismo tenant,
    # nunca solo con la cookie remember_token, que no dice de qué tenant es.
    raw = str(user_id)
    if ':' in raw:
        tid, _, raw = raw.partition(':')
        if not tid.isdigit() or int(tid) != g.current_tenant.id:
            return None
    elif stored is None:
        return None
    if not raw.isdigit():
        return None
    user_id = raw

    # Si una query anterior dejó la transacción abortada (p. ej. columna
    # pendiente de migración), recuperamos la sesión antes de cargar el user.
    user = None
    try:
        user = User.query.get(int(user_id))
    except Exception:
        try:
            from app import db
            db.session.rollback()
        except Exception:
            pass
        try:
            user = User.query.get(int(user_id))
        except Exception:
            return None
    if user is not None and stored is None:
        session['tenant_id'] = g.current_tenant.id
    return user




class UserObraConfig(db.Model):
    """
    Guarda la configuración personalizada de un usuario para una obra específica.
    - is_pinned: Si está anclada al principio.
    - position: El orden manual (solo aplica si is_pinned=True).
    """
    __tablename__ = 'user_obra_config'
    
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), primary_key=True)
    obra_id = db.Column(db.Integer, db.ForeignKey('obras.id'), primary_key=True)
    
    is_pinned = db.Column(db.Boolean, default=False)
    position = db.Column(db.Integer, default=0)
    
    # Relaciones
    user = db.relationship('User', backref=db.backref('obra_configs', cascade='all, delete-orphan'))
    obra = db.relationship('Obra', backref=db.backref('user_configs', cascade='all, delete-orphan'))

    def __repr__(self):
        return f"<UserObraConfig U:{self.user_id} O:{self.obra_id} Pinned:{self.is_pinned}>"
    
class SystemLog(db.Model):
    __tablename__ = 'system_logs'
    id = db.Column(db.Integer, primary_key=True)
    timestamp = db.Column(db.DateTime, default=_utc_now)
    
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True) 
    category = db.Column(db.String(50), nullable=False) 
    action = db.Column(db.String(150), nullable=False) 
    detail = db.Column(db.Text, nullable=True) 

    # --- NUEVOS CAMPOS PARA AUDITORÍA (LA CAJA NEGRA) ---
    target_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True) 
    target_date = db.Column(db.Date, nullable=True)

    user = db.relationship('User', foreign_keys=[user_id])
    target_user = db.relationship('User', foreign_keys=[target_user_id])

class LogPreference(db.Model):
    __tablename__ = 'log_preferences'
    id = db.Column(db.Integer, primary_key=True)
    # --- AQUÍ TAMBIÉN: Cambiado 'user.id' por 'users.id' ---
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    category = db.Column(db.String(50), nullable=False)
    is_active = db.Column(db.Boolean, default=False) 
    last_read_at = db.Column(db.DateTime, default=_utc_now) 

    user = db.relationship('User', backref=db.backref('log_preferences', lazy='dynamic'))


class LogAcknowledgement(db.Model):
    """Acuse de lectura individual de un SystemLog (contador laboral)."""
    __tablename__ = 'log_acknowledgements'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    log_id = db.Column(db.Integer, db.ForeignKey('system_logs.id'), nullable=False, index=True)
    acknowledged_at = db.Column(db.DateTime, default=_utc_now, nullable=False)
    __table_args__ = (
        db.UniqueConstraint('user_id', 'log_id', name='uq_log_ack_user_log'),
    )

    user = db.relationship('User', backref=db.backref('log_acknowledgements', lazy='dynamic'))
    log = db.relationship('SystemLog', backref=db.backref('acknowledgements', lazy='dynamic'))


class Obra(db.Model):
    """
    Unidad central de planificación.
    """
    __tablename__ = 'obras'
    id = db.Column(db.Integer, primary_key=True)
    
    # Identificación
    codigo = db.Column(db.String(20), unique=True)
    nombre = db.Column(db.String(100), nullable=False)
    descripcion = db.Column(db.Text)
    cliente = db.Column(db.String(100))
    ubicacion = db.Column(db.String(100))
    latitud = db.Column(db.Float, nullable=True)
    longitud = db.Column(db.Float, nullable=True)
    radio_metros = db.Column(db.Integer, nullable=True)
    fecha_sincronizacion = db.Column(db.DateTime, nullable=True)

    external_ids = db.Column(JSONB, server_default='{}', nullable=False)
    
    # Fechas
    fecha_inicio = db.Column(db.Date)
    fecha_fin = db.Column(db.Date)
    fecha_importacion = db.Column(db.DateTime, nullable=True)
    
    # Estado y Gestión
    estado = db.Column(db.String(20), default='PLANIFICADA')
    
    # Responsable (Usuario Interno)
    jefe_obra_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    jefe_obra = db.relationship('User', foreign_keys=[jefe_obra_id])
    
    encargado_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    encargado = db.relationship('User', foreign_keys=[encargado_id])
    
    # Estilo
    color = db.Column(db.String(7), nullable=False, default=generate_random_color)
    is_deleted = db.Column(db.Boolean, default=False)

    # Certificación: override €/h de esta obra (vacío = contrato de asistencia / empresa)
    precio_hora = db.Column(db.Numeric(10, 2), nullable=True)

    # Relación inversa
    asignaciones = db.relationship('Asignacion', backref='obra', lazy=True)

    @property
    def cliente_mostrar(self):
        """Cliente visible: el campo propio o, en obras de Odoo antiguas, la descripción
        (la sync guardaba ahí el cliente antes de rellenar `cliente`)."""
        if self.cliente:
            return self.cliente
        if (self.external_ids or {}).get('odoo') and (self.descripcion or '').strip():
            return self.descripcion.strip()[:100]
        return None

    def __repr__(self):
        return f'<Obra {self.nombre}>'

class Asignacion(db.Model):
    """
    Tabla de hechos: Empleado en Obra en Fecha.
    """
    __tablename__ = 'asignaciones'
    id = db.Column(db.Integer, primary_key=True)
    
    obra_id = db.Column(db.Integer, db.ForeignKey('obras.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    user = db.relationship('User', backref='asignaciones')
    fecha = db.Column(db.Date, nullable=False)
    
    # Snapshot: Empresa del trabajador en el momento de la asignación
    company_id = db.Column(db.Integer, db.ForeignKey('companies.id'), nullable=True)
    company = db.relationship('Company')
    
    created_at = db.Column(db.DateTime, default=_utc_now)
    solicitud_id = db.Column(db.Integer, db.ForeignKey('solicitudes.id', ondelete="SET NULL"), nullable=True)
    solicitud = db.relationship('Solicitud', backref='asignaciones_vinculadas')
    __table_args__ = (
        # Restricción: Un usuario no puede estar dos veces en la MISMA obra el MISMO día.
        # PERO sí puede estar en Obra A y Obra B el mismo día (Multi-asignación).
        db.UniqueConstraint('obra_id', 'user_id', 'fecha', name='uq_obra_user_fecha'),
    )
    
    def __repr__(self):
        return f'<Asignacion Obra:{self.obra_id} User:{self.user_id} Fecha:{self.fecha}>'


class AltaLaboral(db.Model):
    """
    Aviso a Laboral: un trabajador entra en una obra y hay que enviar su
    documentación a la plataforma de acceso de esa obra.

    Una fila por trabajador + obra + solicitud (o sin solicitud si viene de una
    asignación directa). Las asignaciones posteriores solo amplían las fechas.
    """
    __tablename__ = 'altas_laborales'
    ESTADO_PENDIENTE = 'PENDIENTE'
    ESTADO_ENVIADA = 'ENVIADA'

    id = db.Column(db.Integer, primary_key=True)
    obra_id = db.Column(db.Integer, db.ForeignKey('obras.id', ondelete='CASCADE'), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    company_id = db.Column(db.Integer, db.ForeignKey('companies.id', ondelete='SET NULL'), nullable=True)
    solicitud_id = db.Column(db.Integer, db.ForeignKey('solicitudes.id', ondelete='SET NULL'), nullable=True, index=True)
    origen = db.Column(db.String(20), nullable=False, default='solicitud')  # solicitud | directa
    fecha_inicio = db.Column(db.Date, nullable=False)
    fecha_fin = db.Column(db.Date, nullable=False)
    estado = db.Column(db.String(20), nullable=False, default='PENDIENTE', index=True)
    enviada_por_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    enviada_at = db.Column(db.DateTime, nullable=True)
    # Correo a Laboral ya encolado/enviado (lo hace la tarea periódica).
    avisada_at = db.Column(db.DateTime, nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=_utc_now)
    updated_at = db.Column(db.DateTime, default=_utc_now, onupdate=_utc_now)

    obra = db.relationship('Obra')
    trabajador = db.relationship('User', foreign_keys=[user_id])
    company = db.relationship('Company')
    solicitud = db.relationship('Solicitud')
    enviada_por = db.relationship('User', foreign_keys=[enviada_por_id])

    def __repr__(self):
        return f'<AltaLaboral Obra:{self.obra_id} User:{self.user_id} {self.estado}>'


class InerciaCorte(db.Model):
    """
    Corta la casa de un trabajador a partir de una fecha.

    El cuadrante no guarda filas fantasma: la inercia se calcula. Soltar a
    Libres tiene que persistir el corte; si no, al día siguiente el fantasma
    devolvería a la persona al tajo.
    """
    __tablename__ = 'inercia_cortes'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    fecha = db.Column(db.Date, nullable=False)
    autor_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    created_at = db.Column(db.DateTime, default=_utc_now)
    __table_args__ = (
        db.UniqueConstraint('user_id', 'fecha', name='uq_inercia_corte_user_fecha'),
    )

    def __repr__(self):
        return f'<InerciaCorte User:{self.user_id} Fecha:{self.fecha}>'


class HistorialAsignacion(db.Model):
    """Auditoría de cambios en asignaciones."""
    __tablename__ = 'historial_asignaciones'
    id = db.Column(db.Integer, primary_key=True)
    asignacion_id = db.Column(db.Integer, db.ForeignKey('asignaciones.id', ondelete="SET NULL"), nullable=True)
    accion = db.Column(db.String(100))  # Creada, Borrada, Modificada
    timestamp = db.Column(db.DateTime, default=_utc_now)
    realizado_por = db.Column(db.Integer, db.ForeignKey('users.id'))

    def __repr__(self):
        return f'<Historial Asignacion {self.id} - {self.accion}>'

class SyncLog(db.Model):
    __tablename__ = 'sync_logs'
    id = db.Column(db.Integer, primary_key=True)
    fecha = db.Column(db.DateTime, default=_utc_now)
    tipo = db.Column(db.String(50)) # 'Obras', 'Empleados', 'Subcontratas', 'Fichajes'
    modo = db.Column(db.String(50)) # 'Manual' o 'Automático'
    nuevos = db.Column(db.Integer, default=0)
    actualizados = db.Column(db.Integer, default=0)
    finalizados = db.Column(db.Integer, default=0)
    errores = db.Column(db.Integer, default=0) # Registros omitidos o con conflicto
    detalles = db.Column(db.Text, nullable=True)
    # Resumen estructurado (items, ventana Odoo, create/write_date, etc.)
    detalle_json = db.Column(JSONB, nullable=True)
    lanzado_por_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    lanzado_por_label = db.Column(db.String(120), nullable=True)
    estado = db.Column(db.String(20), default='ok')  # ok | parcial | error
    duracion_ms = db.Column(db.Integer, nullable=True)
    mensaje_error = db.Column(db.Text, nullable=True)
    visto = db.Column(db.Boolean, default=False, nullable=False)
    visto_en = db.Column(db.DateTime, nullable=True)
    lanzado_por = db.relationship('User', foreign_keys=[lanzado_por_id])
    
    
class RegistroFichaje(db.Model):
    __tablename__ = 'registros_fichajes'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    fecha = db.Column(db.Date)
    
    check_in = db.Column(db.DateTime, nullable=True)
    check_out = db.Column(db.DateTime, nullable=True)
    nota_odoo = db.Column(db.Text, nullable=True)
    # Métricas de hr.attendance / partner.attendance (Soltec / Odoo)
    odoo_ud = db.Column(db.Numeric(12, 4), nullable=True)
    odoo_mod = db.Column(db.Numeric(12, 4), nullable=True)
    odoo_total_hh = db.Column(db.Numeric(12, 4), nullable=True)
    odoo_moe = db.Column(db.Numeric(12, 4), nullable=True)
    # borrador | validado | facturado. Lo trae el sync si Odoo lo expone.
    estado_odoo = db.Column(db.String(20), nullable=True)
    
    # Lo que decía tu aplicación
    obra_planificada_id = db.Column(db.Integer, db.ForeignKey('obras.id'), nullable=True)
    # Dónde pisó realmente la obra
    obra_real_id = db.Column(db.Integer, db.ForeignKey('obras.id'), nullable=True)
    
    # Estados: 'Correcto', 'Conflicto', 'Ausencia', 'Resuelto_Movido', ...
    estado = db.Column(db.String(50), default='Pendiente')
    # Estado previo a la resolución de auditoría (para «Reabrir»).
    estado_antes_resolucion = db.Column(db.String(50), nullable=True)
    notas_resolucion = db.Column(db.Text, nullable=True)
    fecha_auditoria = db.Column(db.DateTime, default=_utc_now)

    # Trazabilidad: Quién resolvió el conflicto
    resuelto_por_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)

    # Desvío X→Y: firmas/decisiones independientes de plan y de obra fichada
    desvio_ack_plan_at = db.Column(db.DateTime, nullable=True)
    desvio_ack_plan_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    desvio_ack_real_at = db.Column(db.DateTime, nullable=True)
    desvio_ack_real_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    # liberar | mantener_falta
    desvio_decision_plan = db.Column(db.String(20), nullable=True)
    # aceptar | rechazar
    desvio_decision_real = db.Column(db.String(20), nullable=True)

    # Relaciones para navegar fácilmente desde Jinja
    user = db.relationship('User', backref='fichajes_diarios', foreign_keys=[user_id])
    obra_planificada = db.relationship('Obra', foreign_keys=[obra_planificada_id])
    obra_real = db.relationship('Obra', foreign_keys=[obra_real_id])
    resuelto_por = db.relationship('User', foreign_keys=[resuelto_por_id])
    desvio_ack_plan_by = db.relationship('User', foreign_keys=[desvio_ack_plan_by_id])
    desvio_ack_real_by = db.relationship('User', foreign_keys=[desvio_ack_real_by_id])


# --- TIPOS DE EVENTO DE FICHAJE ---
EVENTO_ENTRADA = 'entrada'
EVENTO_SALIDA = 'salida'
EVENTO_PAUSA_INICIO = 'pausa_inicio'
EVENTO_PAUSA_FIN = 'pausa_fin'
EVENTO_ANULACION = 'anulacion'

# Cambiar la obra a la que se imputan unas horas no es rectificar la jornada:
# el art. 34.9 ET obliga a registrar el horario de inicio y fin, no el destino
# de esas horas, que es contabilidad de costes. Por eso tiene evento propio y no
# se resuelve anulando la entrada: si cada corrección de obra anulase marcas de
# tiempo, el libro parecería lleno de jornadas rectificadas cuando en realidad
# ninguna hora se ha tocado, y eso es justo lo contrario de lo que debe probar.
EVENTO_REASIGNACION_OBRA = 'reasignacion_obra'

# Conforme del trabajador sobre la jornada del día (art. 34.9 ET / inspección).
# No es marca de tiempo: acredita que el interesado revisó y aceptó el registro.
EVENTO_CONFORME_JORNADA = 'conforme_jornada'

TIPOS_EVENTO_FICHAJE = (
    EVENTO_ENTRADA,
    EVENTO_SALIDA,
    EVENTO_PAUSA_INICIO,
    EVENTO_PAUSA_FIN,
    EVENTO_ANULACION,
    EVENTO_REASIGNACION_OBRA,
    EVENTO_CONFORME_JORNADA,
)

# Tipos que representan una marca de tiempo real de la persona. El resto son
# anotaciones sobre esas marcas y no computan jornada.
TIPOS_MARCA_DE_TIEMPO = (
    EVENTO_ENTRADA,
    EVENTO_SALIDA,
    EVENTO_PAUSA_INICIO,
    EVENTO_PAUSA_FIN,
)

# --- ORÍGENES DE UN EVENTO ---
ORIGEN_PWA = 'pwa'
ORIGEN_KIOSCO = 'kiosco'  # histórico; no se ofrece en producto
ORIGEN_ERP = 'erp'
ORIGEN_ADMIN = 'admin'
ORIGEN_IMPORTACION = 'importacion'
ORIGEN_MIGRACION = 'migracion'

ORIGENES_EVENTO_FICHAJE = (
    ORIGEN_PWA,
    ORIGEN_KIOSCO,
    ORIGEN_ERP,
    ORIGEN_ADMIN,
    ORIGEN_IMPORTACION,
    ORIGEN_MIGRACION,
)

# Orígenes que exigen motivo documentado: no los genera el trabajador.
ORIGENES_REQUIEREN_MOTIVO = (ORIGEN_ADMIN, ORIGEN_IMPORTACION)

# Años de conservación exigidos por el art. 34.9 ET / art. 21.5 LISOS.
ANIOS_CONSERVACION_FICHAJES = 4


class FichajeEvento(db.Model):
    """
    Libro de eventos de jornada. Solo admite inserciones: la base de datos
    rechaza UPDATE y DELETE mediante disparador, y cada fila va encadenada por
    hash con la anterior, de forma que cualquier manipulación posterior es
    detectable aunque se haga por fuera de la aplicación.

    Una corrección nunca modifica el evento original: se añade un evento de
    tipo 'anulacion' que lo referencia, y a continuación el evento correcto.
    """
    __tablename__ = 'fichajes_eventos'
    __table_args__ = (
        db.UniqueConstraint('secuencia', name='uq_fichajes_eventos_secuencia'),
        db.Index('ix_fichajes_eventos_user_fecha', 'user_id', 'fecha_laboral'),
        db.Index('ix_fichajes_eventos_ocurrido', 'ocurrido_en'),
    )

    id = db.Column(db.Integer, primary_key=True)

    # Posición en la cadena del tenant. Empieza en 1 y no admite huecos.
    secuencia = db.Column(db.BigInteger, nullable=False)

    # Trabajador al que se imputa la jornada.
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)

    tipo = db.Column(db.String(20), nullable=False)
    origen = db.Column(db.String(20), nullable=False)

    # Jornada a la que se imputa. Se separa de 'ocurrido_en' porque un turno
    # de noche cruza la medianoche y sigue perteneciendo al día anterior.
    fecha_laboral = db.Column(db.Date, nullable=False)

    # Momento real del fichaje (UTC) y momento en que entró en el sistema.
    ocurrido_en = db.Column(db.DateTime, nullable=False)
    registrado_en = db.Column(db.DateTime, nullable=False, default=_utc_now)
    zona_horaria = db.Column(db.String(64), nullable=True)

    # Quién lo registra: normalmente el propio trabajador, salvo altas manuales.
    autor_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)

    # Obra declarada en el momento de fichar.
    obra_id = db.Column(db.Integer, db.ForeignKey('obras.id'), nullable=True)

    # Posición en el momento del fichaje. Finalidad declarada: verificar la
    # presencia en obra. Solo se rellena si el tenant lo tiene activado.
    latitud = db.Column(db.Float, nullable=True)
    longitud = db.Column(db.Float, nullable=True)
    precision_metros = db.Column(db.Float, nullable=True)

    # Validación contra geocerca de la obra (solo PWA; ERP puede rellenarlo más adelante).
    geo_estado = db.Column(db.String(20), nullable=True)
    distancia_obra_metros = db.Column(db.Float, nullable=True)
    nota_ubicacion = db.Column(db.Text, nullable=True)

    dispositivo = db.Column(db.String(255), nullable=True)
    ip = db.Column(db.String(45), nullable=True)

    # Obligatorio en altas manuales y en anulaciones: el "por qué" que exige
    # la trazabilidad.
    motivo = db.Column(db.Text, nullable=True)
    evento_anulado_id = db.Column(db.Integer, db.ForeignKey('fichajes_eventos.id'), nullable=True)

    # Referencia al sistema externo del que proviene, si aplica.
    external_ids = db.Column(JSONB, nullable=True)

    hash_previo = db.Column(db.String(64), nullable=True)
    hash = db.Column(db.String(64), nullable=False)

    user = db.relationship('User', foreign_keys=[user_id])
    autor = db.relationship('User', foreign_keys=[autor_id])
    obra = db.relationship('Obra', foreign_keys=[obra_id])
    evento_anulado = db.relationship('FichajeEvento', remote_side=[id])

    def payload_canonico(self):
        """
        Representación determinista del contenido del evento. Es lo que se
        firma: si cambia un solo carácter, el hash deja de cuadrar.
        """
        def val(v):
            if v is None:
                return ''
            if isinstance(v, datetime):
                return v.replace(microsecond=0).isoformat()
            if isinstance(v, date):
                return v.isoformat()
            if isinstance(v, float):
                return f'{v:.6f}'
            return str(v)

        campos = (
            self.secuencia, self.user_id, self.tipo, self.origen,
            self.fecha_laboral, self.ocurrido_en, self.registrado_en,
            self.zona_horaria, self.autor_id, self.obra_id,
            self.latitud, self.longitud, self.precision_metros,
            self.geo_estado, self.distancia_obra_metros, self.nota_ubicacion,
            self.dispositivo, self.ip, self.motivo, self.evento_anulado_id,
            self.hash_previo,
        )
        return '|'.join(val(c) for c in campos)

    def calcular_hash(self):
        return hashlib.sha256(self.payload_canonico().encode('utf-8')).hexdigest()

    def __repr__(self):
        return f'<FichajeEvento #{self.secuencia} {self.tipo} user={self.user_id}>'


class Solicitud(db.Model):
    """
    Petición de recursos (Personal) realizada por Jefes de Obra a Administración.
    """
    __tablename__ = 'solicitudes'

    id = db.Column(db.Integer, primary_key=True)

    # TIPO: 'generica' (Pido perfil) | 'concreta' (Pido persona específica)
    tipo = db.Column(db.String(20), nullable=False)
    # Fíjate que ponemos server_default
    accion = db.Column(db.String(20), nullable=False, server_default='ASIGNAR')
    
    obra_id = db.Column(db.Integer, db.ForeignKey('obras.id'), nullable=False)
    requested_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    
    # Solo para solicitudes CONCRETAS
    empleado_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)

    # Rango de fechas solicitado
    fecha_inicio = db.Column(db.Date, nullable=False)
    fecha_fin = db.Column(db.Date, nullable=False)

    # Solo para solicitudes GENÉRICAS
    perfil_categoria = db.Column(db.String(50), nullable=True) # Ej: "Oficial 1ª"
    perfil_empresa_id = db.Column(db.Integer, db.ForeignKey('companies.id'), nullable=True)

    cantidad_solicitada = db.Column(db.Integer, nullable=False, default=1)
    
    # Cantidad cubierta actualmente (calculada dinámicamente según asignaciones)
    cantidad_cubierta = db.Column(db.Integer, nullable=False, default=0)

    # ESTADOS: PENDIENTE, EN_PROCESO, CUMPLIDA, CERRADA_PARCIAL, DENEGADA, CANCELADA
    estado = db.Column(db.String(20), nullable=False, default='PENDIENTE')
    
    # True si el sistema la marcó como CUMPLIDA automáticamente al detectar asignaciones
    auto_fulfilled = db.Column(db.Boolean, nullable=False, default=False)

    # JSON técnico: fechas pendientes, modo de baja, etc.
    comentarios = db.Column(db.Text, nullable=True)
    # Notas del solicitante para RRHH (solo texto humano)
    notas = db.Column(db.Text, nullable=True)

    created_at = db.Column(db.DateTime, default=_utc_now)
    updated_at = db.Column(db.DateTime, default=_utc_now, onupdate=_utc_now)
    
    resolved_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    resolved_at = db.Column(db.DateTime, nullable=True)

    # Relaciones
    obra = db.relationship('Obra', backref='solicitudes')
    requested_by = db.relationship('User', foreign_keys=[requested_by_id])
    empleado = db.relationship('User', foreign_keys=[empleado_id])
    resolved_by = db.relationship('User', foreign_keys=[resolved_by_id])
    perfil_empresa = db.relationship('Company')

    def __repr__(self):
        return f'<Solicitud {self.id} {self.tipo} {self.estado}>'
    
    
# ==========================================
# MÓDULO DE VEHÍCULOS
# ==========================================

class Vehiculo(db.Model):
    """Flota de vehículos asignables a operarios por día."""
    __tablename__ = 'vehiculos'

    id = db.Column(db.Integer, primary_key=True)
    external_ids = db.Column(JSONB, server_default='{}', nullable=False)

    nombre = db.Column(db.String(120), nullable=False)
    matricula = db.Column(db.String(40), unique=True, nullable=True)
    marca = db.Column(db.String(80), nullable=True)
    modelo = db.Column(db.String(80), nullable=True)
    active = db.Column(db.Boolean, default=True, nullable=False)
    # Motivo de inactividad: manual | odoo (None si activo)
    deactivation_reason = db.Column(db.String(40), nullable=True)
    deactivated_at = db.Column(db.DateTime, nullable=True)
    deactivated_by_id = db.Column(
        db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True
    )
    deactivated_by = db.relationship(
        'User',
        foreign_keys=[deactivated_by_id],
        post_update=True,
    )

    # Último conductor / odómetro conocidos (sync Odoo — relleno futuro)
    odoo_driver_partner_id = db.Column(db.Integer, nullable=True)
    odoo_driver_name = db.Column(db.String(160), nullable=True)
    odoo_odometer_date = db.Column(db.Date, nullable=True)
    odoo_odometer_value = db.Column(db.Float, nullable=True)

    # Ficha ampliada (v2.0, todo opcional; se edita en la app)
    plazas = db.Column(db.Integer, nullable=True)
    tipo = db.Column(db.String(40), nullable=True)          # furgoneta, turismo, camión…
    combustible = db.Column(db.String(30), nullable=True)
    itv_hasta = db.Column(db.Date, nullable=True)
    seguro_hasta = db.Column(db.Date, nullable=True)
    proxima_revision = db.Column(db.Date, nullable=True)
    ubicacion_habitual = db.Column(db.String(120), nullable=True)
    notas = db.Column(db.Text, nullable=True)

    created_at = db.Column(db.DateTime, default=_utc_now)
    updated_at = db.Column(db.DateTime, default=_utc_now, onupdate=_utc_now)

    asignaciones = db.relationship('AsignacionVehiculo', backref='vehiculo', lazy=True)

    def label(self):
        # «0153MXV · Opel VIVARO» (antes «0153MXV — Opel/VIVARO/0153MXV», con la
        # matrícula repetida porque Odoo la mete en el nombre).
        mat = (self.matricula or '').strip()
        nom = (self.nombre or '').strip()
        if mat:
            modelo = self.modelo_legible()
            return f"{mat} · {modelo}" if modelo else mat
        return nom or f"Vehículo #{self.id}"

    def avisos_caducidad(self, dias=30):
        """[(etiqueta, fecha, 'vencido'|'pronto')] para ITV, seguro y revisión."""
        from datetime import timedelta
        from app.utils.timezone_utils import today_local
        hoy = today_local()
        out = []
        for etiqueta, fecha in (('ITV', self.itv_hasta), ('Seguro', self.seguro_hasta),
                                ('Revisión', self.proxima_revision)):
            if not fecha:
                continue
            if fecha < hoy:
                out.append((etiqueta, fecha, 'vencido'))
            elif fecha <= hoy + timedelta(days=dias):
                out.append((etiqueta, fecha, 'pronto'))
        return out

    def modelo_legible(self):
        """«Opel Vivaro» a partir de marca/modelo/nombre de Odoo («Opel/VIVARO/0153MXV»),
        sin repetir marca ni matrícula."""
        marca = (self.marca or '').strip()
        modelo = (self.modelo or '').strip()
        if not modelo:
            nom = (self.nombre or '').strip()
            mat = (self.matricula or '').strip()
            partes = [p for p in nom.split('/') if p.strip() and p.strip() != mat]
            modelo = ' '.join(partes)
        if marca and modelo.lower().startswith(marca.lower() + '/'):
            modelo = modelo[len(marca) + 1:]
        modelo = modelo.replace('/', ' ').strip()
        if marca and not modelo.lower().startswith(marca.lower()):
            return f"{marca} {modelo}".strip()
        return modelo or marca or ''

    def inactive_reason_label(self):
        """Texto para tooltip / ficha cuando active=False."""
        if self.active:
            return None
        from app.services.i18n_service import translate
        reason = (self.deactivation_reason or '').strip()
        if reason == 'manual':
            who = None
            if self.deactivated_by:
                who = f"{self.deactivated_by.name or ''} {self.deactivated_by.lastname or ''}".strip()
            base = translate('Inactivo manualmente')
            if who:
                return translate('{base} por {who}', base=base, who=who)
            return base
        if reason == 'odoo':
            return translate('Inactivo: archivado en Odoo')
        return translate('Inactivo')

    def __repr__(self):
        return f'<Vehiculo {self.id} {self.matricula or self.nombre}>'


class AsignacionVehiculo(db.Model):
    """
    Empleado con vehículo en una fecha.

    estado:
      - efectiva: cuenta para unicidad (1 vehículo/día y 1 persona/día)
      - no_usada: rastro de plan abandonado (p.ej. se usó otro coche ese día)
    Unicidad efectiva vía índices parciales (migración).
    """
    __tablename__ = 'asignaciones_vehiculo'

    ESTADO_EFECTIVA = 'efectiva'
    ESTADO_NO_USADA = 'no_usada'

    id = db.Column(db.Integer, primary_key=True)
    vehiculo_id = db.Column(db.Integer, db.ForeignKey('vehiculos.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    fecha = db.Column(db.Date, nullable=False)
    solicitud_id = db.Column(
        db.Integer, db.ForeignKey('solicitudes_vehiculo.id', ondelete='SET NULL'), nullable=True
    )
    estado = db.Column(db.String(20), nullable=False, default=ESTADO_EFECTIVA, server_default=ESTADO_EFECTIVA)
    notas = db.Column(db.Text, nullable=True)

    created_at = db.Column(db.DateTime, default=_utc_now)

    user = db.relationship('User', backref='asignaciones_vehiculo')
    solicitud = db.relationship(
        'SolicitudVehiculo', backref='asignaciones_vinculadas', foreign_keys=[solicitud_id]
    )

    @property
    def es_efectiva(self):
        return (self.estado or self.ESTADO_EFECTIVA) == self.ESTADO_EFECTIVA

    @property
    def es_no_usada(self):
        return (self.estado or '') == self.ESTADO_NO_USADA

    def __repr__(self):
        return f'<AsignacionVehiculo V:{self.vehiculo_id} U:{self.user_id} {self.fecha} {self.estado}>'


class RegistroOdometro(db.Model):
    """Snapshot diario viaje Odoo (tms.shipment) vs asignación planificada."""
    __tablename__ = 'registros_odometro'
    __table_args__ = (
        db.UniqueConstraint('vehiculo_id', 'fecha', name='uq_odometro_vehiculo_fecha'),
    )

    id = db.Column(db.Integer, primary_key=True)
    vehiculo_id = db.Column(db.Integer, db.ForeignKey('vehiculos.id'), nullable=False)
    fecha = db.Column(db.Date, nullable=False)
    valor = db.Column(db.Float, nullable=True)  # end_kilometers del viaje

    odoo_driver_partner_id = db.Column(db.Integer, nullable=True)
    odoo_driver_name = db.Column(db.String(160), nullable=True)

    planned_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)

    # Datos del viaje tms.shipment (fuente de uso real)
    km_start = db.Column(db.Float, nullable=True)
    qty_km = db.Column(db.Float, nullable=True)
    km_previsto = db.Column(db.Float, nullable=True)
    desvio = db.Column(db.Float, nullable=True)  # % desvío vs previsto
    viaje_code = db.Column(db.String(64), nullable=True)
    viaje_odoo_id = db.Column(db.Integer, nullable=True)
    # Obra real del viaje según Odoo (antes se leía y se descartaba)
    obra_origen_id = db.Column(db.Integer, nullable=True)
    obra_destino_id = db.Column(db.Integer, nullable=True)
    nota_viaje = db.Column(db.Text, nullable=True)

    # ok | mismatch_driver | sin_km | sin_planificar
    estado = db.Column(db.String(40), nullable=False, default='ok')

    created_at = db.Column(db.DateTime, default=_utc_now)
    updated_at = db.Column(db.DateTime, default=_utc_now, onupdate=_utc_now)

    vehiculo = db.relationship('Vehiculo', backref='registros_odometro')
    planned_user = db.relationship('User', foreign_keys=[planned_user_id])

    def __repr__(self):
        return f'<RegistroOdometro V:{self.vehiculo_id} {self.fecha} {self.estado}>'


class SolicitudVehiculo(db.Model):
    """Petición de vehículo (espejo de Solicitud personal, persona-bound)."""
    __tablename__ = 'solicitudes_vehiculo'

    id = db.Column(db.Integer, primary_key=True)
    accion = db.Column(db.String(20), nullable=False, server_default='ASIGNAR')

    requested_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    empleado_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    vehiculo_id = db.Column(db.Integer, db.ForeignKey('vehiculos.id'), nullable=True)

    fecha_inicio = db.Column(db.Date, nullable=False)
    fecha_fin = db.Column(db.Date, nullable=False)

    # PENDIENTE | EN_PROCESO | CUMPLIDA | CERRADA_PARCIAL | DENEGADA
    estado = db.Column(db.String(20), nullable=False, default='PENDIENTE')
    notas = db.Column(db.Text, nullable=True)

    created_at = db.Column(db.DateTime, default=_utc_now)
    resolved_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    resolved_at = db.Column(db.DateTime, nullable=True)

    requested_by = db.relationship('User', foreign_keys=[requested_by_id])
    empleado = db.relationship('User', foreign_keys=[empleado_id])
    vehiculo = db.relationship('Vehiculo', foreign_keys=[vehiculo_id])
    resolved_by = db.relationship('User', foreign_keys=[resolved_by_id])

    def __repr__(self):
        return f'<SolicitudVehiculo {self.id} {self.accion} {self.estado}>'


class AnomaliaVehiculoVista(db.Model):
    """Acuse informativo de anomalía de flota (oculta de la vista por defecto)."""
    __tablename__ = 'anomalias_vehiculo_vista'
    __table_args__ = (
        db.UniqueConstraint('kind', 'clave', name='uq_anomalia_vehiculo_vista_kind_clave'),
    )

    id = db.Column(db.Integer, primary_key=True)
    # salto | cross | leave | desvio | mismatch | sin_km | sin_plan
    kind = db.Column(db.String(32), nullable=False, index=True)
    clave = db.Column(db.String(160), nullable=False)
    visto_por_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    visto_en = db.Column(db.DateTime, default=_utc_now, nullable=False)
    payload = db.Column(db.JSON, nullable=True)

    visto_por = db.relationship('User', foreign_keys=[visto_por_id])

    def __repr__(self):
        return f'<AnomaliaVehiculoVista {self.kind}:{self.clave}>'


class Rating(db.Model):
    """Sistema de Puntuación/Reputación para Operarios."""
    __tablename__ = 'ratings'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    # Opcional: contexto de obra (solo se muestra en el historial de valoraciones).
    obra_id = db.Column(db.Integer, db.ForeignKey('obras.id', ondelete='SET NULL'), nullable=True, index=True)
    # Media de dimensiones (v2) o puntuación legacy (−3…+3). Float para medias 0–5.
    score = db.Column(db.Float, nullable=False)
    actitud = db.Column(db.Integer, nullable=True)       # 0–5 (v2)
    conocimiento = db.Column(db.Integer, nullable=True)  # 0–5 (v2)
    reason = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=_utc_now)
    # Si se hizo dentro de un periodo de evaluación obligatoria (módulo Evaluaciones).
    evaluacion_periodo_id = db.Column(
        db.Integer,
        db.ForeignKey('evaluacion_periodos.id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )
    
    # >>> NUEVO: Para poder resetear la suma sin borrar el dato
    is_active = db.Column(db.Boolean, default=True, nullable=False) 
    
    user = db.relationship('User', foreign_keys=[user_id], backref='ratings_received')
    created_by = db.relationship('User', foreign_keys=[created_by_id])
    obra = db.relationship('Obra', foreign_keys=[obra_id])

    @property
    def is_v2(self):
        from app.services.rating_service import rating_is_v2
        return rating_is_v2(self)

    @property
    def display_score(self):
        from app.services.rating_service import rating_display_score
        return rating_display_score(self)


class EvaluacionPeriodo(db.Model):
    """
    Periodo de evaluación obligatoria (módulo Evaluaciones).

    Al abrirse se reparte a cada jefe de obra la lista de operarios que han
    fichado en sus obras al menos min_dias días dentro de la ventana
    [ventana_desde, ventana_hasta]. Cada evaluación que hace el jefe es una
    valoración normal (tabla ratings) y cuenta para la reputación igual que
    las demás.
    """
    __tablename__ = 'evaluacion_periodos'

    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(120), nullable=False)
    fecha_apertura = db.Column(db.Date, nullable=False)
    # Fecha de calendario que lo disparó (solo aperturas automáticas).
    fecha_programada = db.Column(db.Date, nullable=True, index=True)
    ventana_desde = db.Column(db.Date, nullable=False)
    ventana_hasta = db.Column(db.Date, nullable=False)
    min_dias = db.Column(db.Integer, nullable=False)
    plazo_dias = db.Column(db.Integer, nullable=False)
    motivo_obligatorio = db.Column(db.Boolean, nullable=False, default=False)
    origen = db.Column(db.String(10), nullable=False, default='manual')  # auto | manual
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, default=_utc_now)

    created_by = db.relationship('User', foreign_keys=[created_by_id])
    jefes = db.relationship(
        'EvaluacionJefe', backref='periodo', cascade='all, delete-orphan',
        lazy='dynamic',
    )


class EvaluacionJefe(db.Model):
    """Plazo de un jefe dentro de un periodo. El admin puede reabrirlo."""
    __tablename__ = 'evaluacion_jefes'
    __table_args__ = (
        db.UniqueConstraint('periodo_id', 'jefe_id', name='uq_evaluacion_jefe'),
    )

    id = db.Column(db.Integer, primary_key=True)
    periodo_id = db.Column(
        db.Integer, db.ForeignKey('evaluacion_periodos.id', ondelete='CASCADE'),
        nullable=False, index=True,
    )
    jefe_id = db.Column(
        db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'),
        nullable=False, index=True,
    )
    # Último día (incluido) en el que puede evaluar.
    fecha_limite = db.Column(db.Date, nullable=False)
    reaperturas = db.Column(db.Integer, nullable=False, default=0)
    reabierto_por_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    reabierto_at = db.Column(db.DateTime, nullable=True)

    jefe = db.relationship('User', foreign_keys=[jefe_id])
    reabierto_por = db.relationship('User', foreign_keys=[reabierto_por_id])
    tareas = db.relationship(
        'EvaluacionTarea', backref='jefe_plazo', cascade='all, delete-orphan',
        lazy='dynamic',
    )


class EvaluacionTarea(db.Model):
    """Un operario que un jefe tiene que evaluar en un periodo."""
    __tablename__ = 'evaluacion_tareas'
    __table_args__ = (
        db.UniqueConstraint('evaluacion_jefe_id', 'user_id', name='uq_evaluacion_tarea'),
    )

    ESTADO_PENDIENTE = 'pendiente'
    ESTADO_HECHA = 'hecha'
    ESTADO_NO_PROCEDE = 'no_procede'

    id = db.Column(db.Integer, primary_key=True)
    evaluacion_jefe_id = db.Column(
        db.Integer, db.ForeignKey('evaluacion_jefes.id', ondelete='CASCADE'),
        nullable=False, index=True,
    )
    user_id = db.Column(
        db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'),
        nullable=False, index=True,
    )
    dias = db.Column(db.Integer, nullable=False, default=0)
    estado = db.Column(db.String(12), nullable=False, default='pendiente', index=True)
    rating_id = db.Column(db.Integer, db.ForeignKey('ratings.id', ondelete='SET NULL'), nullable=True)
    nota = db.Column(db.Text, nullable=True)  # motivo de «no procede»
    completada_at = db.Column(db.DateTime, nullable=True)

    user = db.relationship('User', foreign_keys=[user_id])
    rating = db.relationship('Rating', foreign_keys=[rating_id])
    
    
class ContratoFirma(db.Model):
    """Contrato que la oficina sube para que firmen el trabajador y la empresa.

    Orden: trabajador (garabato + código SMS) → empresa (garabato o certificado
    con AutoFirma). La firma con certificado es lo último que se hace al PDF.
    """
    __tablename__ = 'contrato_firmas'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    # pendiente_trabajador | pendiente_empresa | firmado | anulado
    estado = db.Column(db.String(24), nullable=False, default='pendiente_trabajador', index=True)
    original_path = db.Column(db.String(300), nullable=False)
    original_nombre = db.Column(db.String(255), nullable=True)
    original_sha256 = db.Column(db.String(64), nullable=False)
    subido_por_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, default=_utc_now)

    # Código SMS (solo el hash; nunca el código en claro)
    otp_hash = db.Column(db.String(128), nullable=True)
    otp_expira = db.Column(db.DateTime, nullable=True)
    otp_intentos = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    otp_envios = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    otp_enviado_at = db.Column(db.DateTime, nullable=True)
    otp_telefono = db.Column(db.String(32), nullable=True)
    otp_sms_id = db.Column(db.String(80), nullable=True)

    # Firma del trabajador
    trab_firma_path = db.Column(db.String(300), nullable=True)
    trab_firmado_at = db.Column(db.DateTime, nullable=True)
    trab_ip = db.Column(db.String(64), nullable=True)
    trab_user_agent = db.Column(db.String(400), nullable=True)
    trab_nombre = db.Column(db.String(200), nullable=True)
    trab_dni = db.Column(db.String(40), nullable=True)

    # Firma de la empresa: garabato | certificado
    emp_metodo = db.Column(db.String(16), nullable=True)
    emp_firmante_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    emp_firmante_nombre = db.Column(db.String(200), nullable=True)
    emp_firma_path = db.Column(db.String(300), nullable=True)
    emp_firmado_at = db.Column(db.DateTime, nullable=True)
    emp_ip = db.Column(db.String(64), nullable=True)
    emp_user_agent = db.Column(db.String(400), nullable=True)
    emp_cert_subject = db.Column(db.String(400), nullable=True)
    emp_cert_issuer = db.Column(db.String(400), nullable=True)
    emp_cert_serial = db.Column(db.String(80), nullable=True)
    # PDF preparado para AutoFirma (se comprueba que lo devuelto lo contiene)
    presign_path = db.Column(db.String(300), nullable=True)
    presign_sha256 = db.Column(db.String(64), nullable=True)

    final_path = db.Column(db.String(300), nullable=True)
    final_sha256 = db.Column(db.String(64), nullable=True)
    aporte_id = db.Column(db.Integer, db.ForeignKey('documento_aportes.id', ondelete='SET NULL'), nullable=True)

    anulado_por_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    anulado_at = db.Column(db.DateTime, nullable=True)
    anulado_motivo = db.Column(db.Text, nullable=True)

    user = db.relationship('User', foreign_keys=[user_id])
    subido_por = db.relationship('User', foreign_keys=[subido_por_id])
    emp_firmante = db.relationship('User', foreign_keys=[emp_firmante_id])


class Festivo(db.Model):
    __tablename__ = 'festivos'
    id = db.Column(db.Integer, primary_key=True)
    fecha = db.Column(db.Date, nullable=False, unique=True)
    descripcion = db.Column(db.String(100))

    def __repr__(self):
        return f'<Festivo {self.fecha}: {self.descripcion}>'


# ==========================================
# AUSENCIAS PLANIFICADAS (vacaciones, bajas, permisos…)
# ==========================================
# Estados internos (genéricos, independientes del ERP):
LEAVE_STATUS_APROBADA = 'aprobada'
LEAVE_STATUS_PENDIENTE = 'pendiente'
LEAVE_STATUS_RECHAZADA = 'rechazada'

LEAVE_SOURCE_MANUAL = 'manual'
LEAVE_SOURCE_ODOO = 'odoo'
LEAVE_SOURCE_ERP = 'erp'

CONFLICT_PENDING = 'pendiente'
CONFLICT_KEEP_LEAVE = 'mantener_ausencia'      # quitar asignación (manual / legacy)
CONFLICT_KEEP_ASSIGNMENT = 'mantener_asignacion'  # ignorar ausencia ese día
CONFLICT_OVERLAY = 'overlay'  # Odoo manda: mantener asignación, marcar en UI


class AusenciaPlanificada(db.Model):
    """
    Ausencia genérica por empleado (vacaciones, puente, baja, permiso…).
    Origen: alta manual o sync ERP (Odoo hr.leave u otro adaptador).
    Solo estado=aprobada es efectiva (conflictos, no-ausencia, calendario efectivo).
    """
    __tablename__ = 'ausencias_planificadas'
    __table_args__ = (
        db.Index('ix_ausencias_user_fechas', 'user_id', 'fecha_inicio', 'fecha_fin'),
        db.Index('ix_ausencias_external', 'origen', 'external_id'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)

    fecha_inicio = db.Column(db.Date, nullable=False)
    fecha_fin = db.Column(db.Date, nullable=False)
    dias = db.Column(db.Float, nullable=True)

    # Etiqueta visible: "Vacaciones", "Baja médica", "Puente", …
    tipo = db.Column(db.String(120), nullable=False, default='Ausencia')
    tipo_external_id = db.Column(db.String(64), nullable=True)

    estado = db.Column(db.String(20), nullable=False, default=LEAVE_STATUS_APROBADA)
    origen = db.Column(db.String(20), nullable=False, default=LEAVE_SOURCE_MANUAL)
    external_id = db.Column(db.String(64), nullable=True)

    descripcion = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=_utc_now)
    updated_at = db.Column(db.DateTime, default=_utc_now, onupdate=_utc_now)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)

    user = db.relationship('User', foreign_keys=[user_id], backref='ausencias_planificadas')
    created_by = db.relationship('User', foreign_keys=[created_by_id])

    @property
    def es_efectiva(self):
        return self.estado == LEAVE_STATUS_APROBADA

    def covers(self, day):
        return self.fecha_inicio <= day <= self.fecha_fin

    def __repr__(self):
        return f'<AusenciaPlanificada {self.id} {self.tipo} {self.fecha_inicio}-{self.fecha_fin}>'


class AusenciaConflicto(db.Model):
    """
    Conflicto: empleado con asignación en un día y ausencia planificada aprobada.
    Requiere confirmación (admin / jefe según config) salvo auto-resolución del tenant.
    """
    __tablename__ = 'ausencias_conflictos'
    __table_args__ = (
        db.UniqueConstraint(
            'user_id', 'fecha', 'obra_id', 'ausencia_id',
            name='uq_ausencia_conflicto_dia',
        ),
        db.Index('ix_ausencias_conflictos_estado', 'estado'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    fecha = db.Column(db.Date, nullable=False)
    obra_id = db.Column(db.Integer, db.ForeignKey('obras.id'), nullable=False)
    ausencia_id = db.Column(db.Integer, db.ForeignKey('ausencias_planificadas.id'), nullable=False)
    asignacion_id = db.Column(
        db.Integer, db.ForeignKey('asignaciones.id', ondelete='SET NULL'), nullable=True
    )

    estado = db.Column(db.String(30), nullable=False, default=CONFLICT_PENDING)
    resolved_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    resolved_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=_utc_now)

    user = db.relationship('User', foreign_keys=[user_id])
    obra = db.relationship('Obra', foreign_keys=[obra_id])
    ausencia = db.relationship('AusenciaPlanificada', backref='conflictos')
    asignacion = db.relationship('Asignacion', foreign_keys=[asignacion_id])
    resolved_by = db.relationship('User', foreign_keys=[resolved_by_id])

    @property
    def pendiente(self):
        return self.estado == CONFLICT_PENDING

    def __repr__(self):
        return f'<AusenciaConflicto {self.id} user={self.user_id} {self.fecha} {self.estado}>'


class ConfiguracionGlobal(db.Model):
    __tablename__ = 'configuracion_global'
    id = db.Column(db.Integer, primary_key=True)
    clave = db.Column(db.String(50), unique=True, nullable=False)
    # Text: Academia y otros JSON de onboarding superan con facilidad 255 chars.
    valor = db.Column(db.Text, nullable=False)

    def __repr__(self):
        return f'<ConfiguracionGlobal {self.clave}={self.valor}>'


class EmailNotifQueue(db.Model):
    """Cola de notificaciones agrupadas (debounce / digest diario)."""
    __tablename__ = 'email_notif_queue'
    id = db.Column(db.Integer, primary_key=True)
    event_key = db.Column(db.String(64), nullable=False, index=True)
    mode = db.Column(db.String(16), nullable=False, index=True)  # debounce|digest
    recipient_user_id = db.Column(
        db.Integer, db.ForeignKey('users.id'), nullable=True, index=True
    )
    # Destinatario externo (sin usuario): «Otros correos» de la matriz.
    recipient_email = db.Column(db.String(254), nullable=True)
    batch_key = db.Column(db.String(160), nullable=False, index=True)
    # {lines: [{summary, subject, body}], meta: {...}}
    payload = db.Column(db.JSON, nullable=False, default=dict)
    created_at = db.Column(db.DateTime, default=_utc_now, nullable=False)
    flush_after = db.Column(db.DateTime, nullable=True, index=True)
    locale = db.Column(db.String(12), nullable=True)

    recipient = db.relationship('User', foreign_keys=[recipient_user_id])

    def __repr__(self):
        return f'<EmailNotifQueue {self.id} {self.event_key} →{self.recipient_user_id}>'


class RolePermission(db.Model):
    """Matriz de permisos por rol dentro del tenant (R/W/X por módulo)."""
    __tablename__ = 'role_permissions'
    __table_args__ = (
        db.UniqueConstraint('role', 'module', name='uq_role_permissions_role_module'),
    )

    id = db.Column(db.Integer, primary_key=True)
    role = db.Column(db.String(40), nullable=False, index=True)
    module = db.Column(db.String(50), nullable=False, index=True)
    can_read = db.Column(db.Boolean, nullable=False, default=False)
    can_write = db.Column(db.Boolean, nullable=False, default=False)
    can_execute = db.Column(db.Boolean, nullable=False, default=False)

    def __repr__(self):
        flags = ''.join([
            'r' if self.can_read else '-',
            'w' if self.can_write else '-',
            'x' if self.can_execute else '-',
        ])
        return f'<RolePermission {self.role}/{self.module} {flags}>'


class TenantRole(db.Model):
    """
    Catálogo de roles del tenant.
    Clave inmutable (admin, jefe_obra…); etiqueta editable salvo roles bloqueados.
    """
    __tablename__ = 'tenant_roles'

    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(40), nullable=False, unique=True, index=True)
    label = db.Column(db.String(80), nullable=False)
    is_system = db.Column(db.Boolean, nullable=False, default=False)
    is_locked = db.Column(db.Boolean, nullable=False, default=False)
    sort_order = db.Column(db.Integer, nullable=False, default=100)
    clone_from = db.Column(db.String(40), nullable=True)

    def __repr__(self):
        return f'<TenantRole {self.key}>'


# ==========================================
# MÓDULO DE NOTAS Y REUNIONES (CRM INTERNO)
# ==========================================
nota_obra = db.Table('nota_obra',
    db.Column('nota_id', db.Integer, db.ForeignKey('notas.id', ondelete='CASCADE'), primary_key=True),
    db.Column('obra_id', db.Integer, db.ForeignKey('obras.id', ondelete='CASCADE'), primary_key=True)
)

nota_user = db.Table('nota_user',
    db.Column('nota_id', db.Integer, db.ForeignKey('notas.id', ondelete='CASCADE'), primary_key=True),
    db.Column('user_id', db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
)


class Nota(db.Model):
    __tablename__ = 'notas'
    
    id = db.Column(db.Integer, primary_key=True)
    titulo = db.Column(db.String(200), nullable=False)
    contenido = db.Column(db.Text, nullable=False)
    fecha = db.Column(db.Date, default=date.today, nullable=False)
    es_privada = db.Column(db.Boolean, default=False, nullable=False)
    # Copia del PDF enviado por correo al crear la reunión (descargable en la app)
    informe_pdf_path = db.Column(db.String(500), nullable=True)
    informe_pdf_nombre = db.Column(db.String(255), nullable=True)
    
    autor_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=_utc_now)
    
    # Relaciones
    autor = db.relationship('User', foreign_keys=[autor_id])
    
    # Las notas aparecerán mágicamente en Obra.notas y User.notas_implicado
    obras = db.relationship('Obra', secondary=nota_obra, backref=db.backref('notas', lazy='dynamic'))
    usuarios_implicados = db.relationship('User', secondary=nota_user, backref=db.backref('notas_implicado', lazy='dynamic'))

    @property
    def tiene_informe_pdf(self) -> bool:
        return bool(self.informe_pdf_path)

    def __repr__(self):
        return f'<Nota {self.titulo} - Autor: {self.autor_id}>'


class NotaAudioJob(db.Model):
    """Procesamiento asíncrono de audio → nota privada (Whisper + resumen)."""
    __tablename__ = 'nota_audio_jobs'

    ESTADO_PENDIENTE = 'pendiente'
    ESTADO_PROCESANDO = 'procesando'
    ESTADO_COMPLETADO = 'completado'
    ESTADO_ERROR = 'error'
    ESTADO_CANCELADO = 'cancelado'

    id = db.Column(db.Integer, primary_key=True)
    autor_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    estado = db.Column(db.String(20), nullable=False, default=ESTADO_PENDIENTE)
    archivo_path = db.Column(db.String(500), nullable=True)
    archivo_nombre = db.Column(db.String(255), nullable=True)
    duracion_segundos = db.Column(db.Float, nullable=True)
    nota_id = db.Column(db.Integer, db.ForeignKey('notas.id', ondelete='SET NULL'), nullable=True)
    error_message = db.Column(db.Text, nullable=True)
    meta_json = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=_utc_now)
    updated_at = db.Column(db.DateTime, default=_utc_now, onupdate=_utc_now)
    completed_at = db.Column(db.DateTime, nullable=True)

    autor = db.relationship('User', foreign_keys=[autor_id])
    nota = db.relationship('Nota', foreign_keys=[nota_id])

    def __repr__(self):
        return f'<NotaAudioJob {self.id} {self.estado}>'


# ==========================================
# ETIQUETAS (catálogo predefinido empleado / subcontrata)
# ==========================================
# Sync Odoo (futuro, solo salida SignaPlan → Odoo): ver
# app/services/etiqueta_odoo_hooks.py — hoy no escribe nada.

etiqueta_user = db.Table(
    'etiqueta_user',
    db.Column('etiqueta_id', db.Integer, db.ForeignKey('etiquetas.id', ondelete='CASCADE'), primary_key=True),
    db.Column('user_id', db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True),
)

etiqueta_company = db.Table(
    'etiqueta_company',
    db.Column('etiqueta_id', db.Integer, db.ForeignKey('etiquetas.id', ondelete='CASCADE'), primary_key=True),
    db.Column('company_id', db.Integer, db.ForeignKey('companies.id', ondelete='CASCADE'), primary_key=True),
)

solicitud_etiqueta = db.Table(
    'solicitud_etiqueta',
    db.Column('solicitud_id', db.Integer, db.ForeignKey('solicitudes.id', ondelete='CASCADE'), primary_key=True),
    db.Column('etiqueta_id', db.Integer, db.ForeignKey('etiquetas.id', ondelete='CASCADE'), primary_key=True),
)


class Etiqueta(db.Model):
    """Catálogo de etiquetas predefinidas (empleado o subcontrata)."""
    __tablename__ = 'etiquetas'

    TIPO_EMPLEADO = 'empleado'
    TIPO_SUBCONTRATA = 'subcontrata'
    TIPOS = (TIPO_EMPLEADO, TIPO_SUBCONTRATA)

    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(80), nullable=False)
    color = db.Column(db.String(7), nullable=True)  # #rrggbb o None/blanco
    tipo = db.Column(db.String(20), nullable=False)
    active = db.Column(db.Boolean, nullable=False, default=True, server_default='true')
    created_at = db.Column(db.DateTime, default=_utc_now)

    users = db.relationship(
        'User', secondary=etiqueta_user,
        backref=db.backref('etiquetas', lazy='selectin'),
        lazy='dynamic',
    )
    companies = db.relationship(
        'Company', secondary=etiqueta_company,
        backref=db.backref('etiquetas', lazy='selectin'),
        lazy='dynamic',
    )
    solicitudes = db.relationship(
        'Solicitud', secondary=solicitud_etiqueta,
        backref=db.backref('etiquetas', lazy='selectin'),
        lazy='dynamic',
    )

    def __repr__(self):
        return f'<Etiqueta {self.tipo}:{self.nombre}>'


class DocumentoTipo(db.Model):
    """Plantilla de documento reutilizable en el tenant."""
    __tablename__ = 'documento_tipos'

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(60), unique=True, nullable=True)
    nombre = db.Column(db.String(200), nullable=False)
    categoria = db.Column(db.String(80), nullable=False, default='General')
    # empresa | empleado
    ambito = db.Column(db.String(20), nullable=False)
    # subcontrata | interno | ambos
    audiencia = db.Column(db.String(20), nullable=False, default='ambos')
    # ninguna | mensual | anual | anos
    regla_renovacion = db.Column(db.String(20), nullable=False, default='ninguna')
    dia_renovacion = db.Column(db.Integer, nullable=False, default=1, server_default='1')
    mes_renovacion = db.Column(db.Integer, nullable=True)
    # Solo si regla_renovacion == 'anos' (p. ej. 4 = cada cuatro años).
    periodo_anos = db.Column(db.Integer, nullable=True)
    es_sistema = db.Column(db.Boolean, nullable=False, default=False, server_default='false')
    # 0 = no es de contratación; 1 = primera tanda; 2 = art. 19 y reconocimiento.
    fase_contratacion = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    bloquea_fase = db.Column(db.Boolean, nullable=False, default=False, server_default='false')
    obligatorio = db.Column(db.Boolean, nullable=False, default=True, server_default='true')
    # Se cumple con la certificación aceptada, no con un fichero.
    es_certificacion = db.Column(db.Boolean, nullable=False, default=False, server_default='false')
    orden = db.Column(db.Integer, nullable=False, default=100, server_default='100')
    # Activa: se puede usar, listar y notificar. Si está off, se conserva pero no se exige.
    activo = db.Column(db.Boolean, nullable=False, default=True, server_default='true')
    # Por defecto: entra sola en la plantilla de empresa/empleados (si además está activa).
    por_defecto = db.Column(db.Boolean, nullable=False, default=True, server_default='true')
    # JSON: [{"codigo":"anverso","nombre":"Por delante"}, ...] — vacío = un solo fichero.
    slots_json = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=_utc_now)

    def __repr__(self):
        return f'<DocumentoTipo {self.codigo or self.nombre}>'


class DocumentoExigencia(db.Model):
    """Añadir o quitar una plantilla para una empresa, sus empleados o una persona."""
    __tablename__ = 'documento_exigencias'

    id = db.Column(db.Integer, primary_key=True)
    tipo_id = db.Column(db.Integer, db.ForeignKey('documento_tipos.id', ondelete='CASCADE'), nullable=False)
    company_id = db.Column(db.Integer, db.ForeignKey('companies.id', ondelete='CASCADE'), nullable=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=True)
    # empresa | empleados | persona
    destino = db.Column(db.String(20), nullable=False)
    # anadir | excluir
    modo = db.Column(db.String(20), nullable=False)
    tipo = db.relationship('DocumentoTipo')
    company = db.relationship('Company')
    user = db.relationship('User')


class DocumentoAporte(db.Model):
    """Fichero subido. Solo uno vigente por tipo y sujeto."""
    __tablename__ = 'documento_aportes'

    id = db.Column(db.Integer, primary_key=True)
    tipo_id = db.Column(db.Integer, db.ForeignKey('documento_tipos.id', ondelete='CASCADE'), nullable=False)
    company_id = db.Column(db.Integer, db.ForeignKey('companies.id', ondelete='CASCADE'), nullable=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=True)
    archivo_path = db.Column(db.String(300), nullable=True)
    nombre_original = db.Column(db.String(255), nullable=True)
    nota = db.Column(db.Text, nullable=True)
    # subido | validado | rechazado
    estado = db.Column(db.String(20), nullable=False, default='subido')
    nota_oficina = db.Column(db.Text, nullable=True)
    caduca_el = db.Column(db.Date, nullable=True)
    aceptado_caducado = db.Column(db.Boolean, nullable=False, default=False, server_default='false')
    validado_por_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    validado_at = db.Column(db.DateTime, nullable=True)
    subido_por_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    version = db.Column(db.Integer, nullable=False, default=1, server_default='1')
    vigente = db.Column(db.Boolean, nullable=False, default=True, server_default='true')
    # Hueco de la plantilla (anverso, reverso…). Vacío si el tipo pide un solo fichero.
    slot = db.Column(db.String(40), nullable=True)
    created_at = db.Column(db.DateTime, default=_utc_now)

    tipo = db.relationship('DocumentoTipo')
    company = db.relationship('Company')
    user = db.relationship('User', foreign_keys=[user_id])
    validado_por = db.relationship('User', foreign_keys=[validado_por_id])


class CertificacionPropuesta(db.Model):
    """Propuesta de horas: una por empresa + obra + mes + dirección."""
    __tablename__ = 'certificacion_propuestas'
    __table_args__ = (
        db.UniqueConstraint(
            'company_id', 'obra_id', 'anio', 'mes', 'direccion',
            name='uq_cert_propuesta_obra_periodo',
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey('companies.id', ondelete='CASCADE'), nullable=False)
    obra_id = db.Column(db.Integer, db.ForeignKey('obras.id', ondelete='CASCADE'), nullable=False, index=True)
    anio = db.Column(db.Integer, nullable=False)
    mes = db.Column(db.Integer, nullable=False)
    # subcontrata_a_empresa | empresa_a_subcontrata
    direccion = db.Column(db.String(32), nullable=False)
    # borrador | enviada | aceptada | cerrada
    estado = db.Column(db.String(20), nullable=False, default='borrador')
    comentario_rechazo = db.Column(db.Text, nullable=True)
    enviada_at = db.Column(db.DateTime, nullable=True)
    aceptada_at = db.Column(db.DateTime, nullable=True)
    enviada_por_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    respondida_por_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    # SaaS «Requerir acción»: pide a la subcontrata completar/enviar este obra+mes.
    requerida_at = db.Column(db.DateTime, nullable=True)
    requerida_por_id = db.Column(
        db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True,
    )
    created_at = db.Column(db.DateTime, default=_utc_now)

    company = db.relationship('Company')
    obra = db.relationship('Obra')
    lineas = db.relationship(
        'CertificacionLinea',
        backref='propuesta',
        cascade='all, delete-orphan',
        order_by='CertificacionLinea.fecha',
    )


class CertificacionRonda(db.Model):
    """Envío inmutable (carta del historial / mesa). Una por cada Enviar."""
    __tablename__ = 'certificacion_rondas'
    __table_args__ = (
        db.Index('ix_cert_ronda_obra_periodo', 'company_id', 'obra_id', 'anio', 'mes'),
    )

    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey('companies.id', ondelete='CASCADE'), nullable=False)
    obra_id = db.Column(db.Integer, db.ForeignKey('obras.id', ondelete='CASCADE'), nullable=False)
    anio = db.Column(db.Integer, nullable=False)
    mes = db.Column(db.Integer, nullable=False)
    # subcontrata_a_empresa | empresa_a_subcontrata
    direccion = db.Column(db.String(32), nullable=False)
    secuencia = db.Column(db.Integer, nullable=False, default=1)
    # en_mesa | sustituida | rechazada | aceptada | retirada
    resultado = db.Column(db.String(20), nullable=False, default='en_mesa')
    propuesta_id = db.Column(
        db.Integer, db.ForeignKey('certificacion_propuestas.id', ondelete='SET NULL'), nullable=True,
    )
    enviada_at = db.Column(db.DateTime, nullable=False, default=_utc_now)
    enviada_por_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    respondida_at = db.Column(db.DateTime, nullable=True)
    respondida_por_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    comentario_rechazo = db.Column(db.Text, nullable=True)
    horas_total = db.Column(db.Numeric(10, 2), nullable=True)
    importe_total = db.Column(db.Numeric(12, 2), nullable=True)
    # Snapshot JSON de líneas (lista de dicts)
    lineas_json = db.Column(db.JSON, nullable=False, default=list)

    company = db.relationship('Company')
    obra = db.relationship('Obra')
    propuesta = db.relationship('CertificacionPropuesta')


class CertificacionChatMensaje(db.Model):
    """Chat / notas de la certificación por empresa+obra+mes."""
    __tablename__ = 'certificacion_chat_mensajes'
    __table_args__ = (
        db.Index('ix_cert_chat_obra_periodo', 'company_id', 'obra_id', 'anio', 'mes'),
    )

    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey('companies.id', ondelete='CASCADE'), nullable=False)
    obra_id = db.Column(db.Integer, db.ForeignKey('obras.id', ondelete='CASCADE'), nullable=False)
    anio = db.Column(db.Integer, nullable=False)
    mes = db.Column(db.Integer, nullable=False)
    # subcontrata_a_empresa | empresa_a_subcontrata | sistema
    direccion = db.Column(db.String(32), nullable=False, default='sistema')
    # nota | envio | rechazo | aceptacion | desenvio
    tipo = db.Column(db.String(20), nullable=False, default='nota')
    texto = db.Column(db.Text, nullable=False, default='')
    autor_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, default=_utc_now, nullable=False)

    company = db.relationship('Company')
    obra = db.relationship('Obra')
    autor = db.relationship('User')


class CertificacionLinea(db.Model):
    __tablename__ = 'certificacion_lineas'
    __table_args__ = (
        db.UniqueConstraint(
            'propuesta_id', 'user_id', 'obra_id', 'fecha',
            name='uq_cert_linea',
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    propuesta_id = db.Column(
        db.Integer, db.ForeignKey('certificacion_propuestas.id', ondelete='CASCADE'), nullable=False
    )
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    obra_id = db.Column(db.Integer, db.ForeignKey('obras.id', ondelete='CASCADE'), nullable=False)
    fecha = db.Column(db.Date, nullable=False)
    hora_inicio = db.Column(db.Time, nullable=True)
    hora_fin = db.Column(db.Time, nullable=True)
    horas = db.Column(db.Numeric(8, 2), nullable=True)
    precio_hora = db.Column(db.Numeric(10, 2), nullable=True)
    # vacio | fichaje | manual_tramo | manual_total
    origen_horas = db.Column(db.String(20), nullable=False, default='vacio')
    estado_fichaje = db.Column(db.String(20), nullable=True)
    solape = db.Column(db.Boolean, nullable=False, default=False, server_default='false')
    discrepancia = db.Column(db.Boolean, nullable=False, default=False, server_default='false')
    nota_discrepancia = db.Column(db.Text, nullable=True)

    user = db.relationship('User')
    obra = db.relationship('Obra')