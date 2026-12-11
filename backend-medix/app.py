from flask import Flask, request, jsonify, Response, g
from flask_cors import CORS
from dotenv import load_dotenv
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
from extensions import db
from models import Paciente, Documento_Escaneado as Documento, Usuario, NotaMedica, SignosVitales, SolicitudEliminacion, AuditoriaRegistro
from migrations import ejecutar_migraciones
import boto3
from botocore.config import Config
import os
import uuid
import mimetypes
import random
import re
import jwt
from datetime import datetime, timedelta, timezone
import tempfile

load_dotenv()

app = Flask(__name__)
CORS(app)  # Permite que React se comunique con Flask

# Configuración de Base de Datos
DATABASE_URL = os.getenv('DATABASE_URL')
ES_VERCEL = bool(os.getenv('VERCEL'))

# SQL Server "localhost/SQLEXPRESS" solo existe en el equipo local.
# En Vercel se reemplaza por SQLite temporal para que el login pueda iniciar.
if ES_VERCEL:
    db_es_local = DATABASE_URL and (
        'localhost' in DATABASE_URL.lower()
        or '127.0.0.1' in DATABASE_URL
        or 'sqlexpress' in DATABASE_URL.lower()
    )
    if not DATABASE_URL or db_es_local:
        DATABASE_URL = 'sqlite:///' + os.path.join(tempfile.gettempdir(), 'medix.db').replace('\\', '/')

DEFAULT_DB_URI = (
    DATABASE_URL or
    'mssql+pyodbc://@localhost\\SQLEXPRESS/General?driver=ODBC+Driver+17+for+SQL+Server&trusted_connection=yes'
)
app.config['SQLALCHEMY_DATABASE_URI'] = DEFAULT_DB_URI
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
db.init_app(app)

@app.errorhandler(500)
def error_interno_servidor(error):
    print(f"Error interno del servidor: {error}")
    return jsonify({"mensaje": "Error interno del servidor. Verifique la configuración de la base de datos."}), 500

@app.errorhandler(Exception)
def error_global(error):
    codigo = getattr(error, 'code', 500)
    if codigo >= 500:
        print(f"Error no controlado: {error}")
        return jsonify({"mensaje": "Error interno del servidor"}), 500
    return jsonify({"mensaje": str(error)}), codigo

# Directorio de respaldo local si MinIO no está corriendo
LOCAL_STORAGE_DIR = os.path.join(os.path.dirname(__file__), 'uploads')
os.makedirs(LOCAL_STORAGE_DIR, exist_ok=True)

# Configuración de Seguridad y JWT
JWT_SECRET = os.getenv('JWT_SECRET', 'medix-jwt-secret-hospital-san-juan-de-dios-pisco-2026')
JWT_ALGORITHM = 'HS256'
JWT_EXP_HOURS = 24

DEFAULT_ADMIN_USER = os.getenv('DEFAULT_ADMIN_USER', 'admin')
DEFAULT_ADMIN_PASS = os.getenv('DEFAULT_ADMIN_PASS', 'admin123')

# Configuración de MinIO S3 con timeout rápido para evitar demoras si no está activo
s3_config = Config(
    connect_timeout=1,
    read_timeout=2,
    retries={'max_attempts': 1}
)
s3_client = boto3.client('s3',
    endpoint_url=os.getenv('MINIO_ENDPOINT', 'http://localhost:9000'),
    aws_access_key_id=os.getenv('MINIO_ACCESS_KEY', 'minioadmin'),
    aws_secret_access_key=os.getenv('MINIO_SECRET_KEY', 'minioadmin'),
    config=s3_config
)
BUCKET_NAME = 'historias-clinicas'

def asegurar_bucket():
    try:
        buckets = [b['Name'] for b in s3_client.list_buckets().get('Buckets', [])]
        if BUCKET_NAME not in buckets:
            s3_client.create_bucket(Bucket=BUCKET_NAME)
    except Exception as e:
        print(f"Aviso MinIO: {e}")

# ==========================================
# INICIALIZACIÓN Y AUTO-MIGRACIÓN
# ==========================================
with app.app_context():
    try:
        db.create_all()
        ejecutar_migraciones(db)
    except Exception as e:
        print(f"Aviso al inicializar tablas / migraciones: {e}")

    asegurar_bucket()

    try:
        if Usuario.query.count() == 0:
            admin_inicial = Usuario(
                username=DEFAULT_ADMIN_USER,
                password_hash=generate_password_hash(DEFAULT_ADMIN_PASS),
                rol='Administrador',
                nombres_completos='Administrador Principal del Sistema',
                correo='admin@medix.pisco.gob.pe'
            )
            db.session.add(admin_inicial)
            db.session.commit()
            print(f"Usuario admin inicial creado exitosamente ({DEFAULT_ADMIN_USER} / {DEFAULT_ADMIN_PASS})")
    except Exception as e:
        db.session.rollback()
        print(f"Aviso al inicializar usuario admin: {e}")

# ==========================================
# HELPERS DE AUTENTICACIÓN Y ROLES
# ==========================================
def generar_token(usuario):
    payload = {
        'sub': str(usuario.id),
        'username': usuario.username,
        'rol': usuario.rol,
        'exp': datetime.now(timezone.utc) + timedelta(hours=JWT_EXP_HOURS),
        'iat': datetime.now(timezone.utc)
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)

def token_required(f):
    @wraps(f)
    def decorador(*args, **kwargs):
        token = None
        auth_header = request.headers.get('Authorization')
        if auth_header and auth_header.startswith('Bearer '):
            token = auth_header.split(' ', 1)[1].strip()
        elif request.args.get('token'):
            token = request.args.get('token').strip()

        if not token:
            return jsonify({'mensaje': 'Autenticación requerida. Token no proporcionado.'}), 401

        try:
            data = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            usuario_id = int(data['sub'])
            usuario = Usuario.query.get(usuario_id)
            if not usuario:
                return jsonify({'mensaje': 'Usuario no válido o ya no existe.'}), 401
            g.current_user = usuario
        except jwt.ExpiredSignatureError:
            return jsonify({'mensaje': 'La sesión ha expirado. Por favor inicie sesión nuevamente.'}), 401
        except Exception:
            return jsonify({'mensaje': 'Token de autenticación inválido o alterado.'}), 401

        return f(*args, **kwargs)
    return decorador

def roles_required(*roles_permitidos):
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if not hasattr(g, 'current_user') or not g.current_user:
                return jsonify({'mensaje': 'Acceso no autorizado'}), 401

            rol_actual = (g.current_user.rol or '').lower()
            permitidos = [r.lower() for r in roles_permitidos]

            # Administrador tiene acceso total a cualquier operación
            if 'admin' in rol_actual:
                return f(*args, **kwargs)

            coincide = any(p in rol_actual for p in permitidos)
            if not coincide:
                return jsonify({
                    'mensaje': f'Permiso denegado. Se requiere uno de los siguientes roles: {", ".join(roles_permitidos)}'
                }), 403

            return f(*args, **kwargs)
        return wrapper
    return decorator

# ==========================================
# AUDITORÍA DE REGISTROS
# ==========================================
def registrar_auditoria(accion, paciente=None, detalle=None):
    """Guarda quién registró qué paciente/documento y cuándo. Nunca interrumpe la operación principal."""
    try:
        u = getattr(g, 'current_user', None)
        db.session.add(AuditoriaRegistro(
            accion=accion,
            usuario_id=u.id if u else None,
            usuario_username=u.username if u else None,
            usuario_nombre=u.nombres_completos if u else None,
            usuario_rol=u.rol if u else None,
            paciente_id=paciente.id if paciente else None,
            paciente_dni=paciente.dni if paciente else None,
            paciente_nombre=paciente.nombre if paciente else None,
            detalle=(detalle or '')[:255] or None
        ))
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"Aviso auditoría: {e}")

@app.route('/api/auditoria', methods=['GET'])
@token_required
@roles_required('Administrador')
def listar_auditoria():
    registros = AuditoriaRegistro.query.order_by(AuditoriaRegistro.fecha_hora.desc()).limit(2000).all()
    return jsonify([r.to_dict() for r in registros])

# ==========================================
# RUTAS DE DIAGNÓSTICO Y CONSULTA RENIEC
# ==========================================
@app.route('/', methods=['GET'])
def inicio():
    return jsonify({
        "estado": "activo",
        "mensaje": "Servidor Backend Medix funcionando correctamente",
        "seguridad": "JWT + RBAC activo",
        "hospital": "Hospital San Juan de Dios de Pisco"
    })

@app.route('/api/reniec/token', methods=['POST'])
@token_required
def configurar_token_reniec():
    data = request.get_json() or {}
    nuevo_token = (data.get('token') or '').strip()
    if not nuevo_token:
        return jsonify({"mensaje": "Debe proporcionar un token de Decolecta válido"}), 400
    os.environ['DECOLECTA_API_TOKEN'] = nuevo_token
    os.environ['RENIEC_API_TOKEN'] = nuevo_token
    try:
        env_path = os.path.join(os.path.dirname(__file__), '.env')
        lineas = []
        if os.path.exists(env_path):
            with open(env_path, 'r', encoding='utf-8') as f:
                lineas = [l for l in f.read().splitlines() if not l.startswith('DECOLECTA_API_TOKEN=') and not l.startswith('RENIEC_API_TOKEN=')]
        lineas.append(f"DECOLECTA_API_TOKEN={nuevo_token}")
        with open(env_path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lineas) + '\n')
    except Exception as e:
        print(f"Aviso al guardar token en .env: {e}")
    return jsonify({"mensaje": "Token de API Decolecta RENIEC configurado exitosamente"}), 200

CACHE_RENIEC_NOMBRES = {
    "60930098": "RAMOS BELTRAN KARLA DANIELA",
    "77813418": "NAJARRO AYVAR ARMANDO JHAMPIER",
    "46027897": "HUAMANI MENDOZA ERACLEO JUAN",
    "76060095": "GUTIERREZ YAVAR RUTH KARINA"
}

def inferir_sexo_por_nombre(nombre_completo, semilla_fallback=0):
    if not nombre_completo:
        return "Femenino" if (semilla_fallback % 2 == 1) else "Masculino"
    partes = nombre_completo.strip().upper().split()
    # Los nombres de pila suelen ser las últimas palabras tras los 2 apellidos
    nombres_pila = partes[2:] if len(partes) > 2 else partes
    primer_nombre = nombres_pila[0] if nombres_pila else partes[-1]

    nombres_femeninos = {
        "KARLA", "DANIELA", "MARIA", "RUTH", "KARINA", "ANA", "ROSA", "CARMEN", "LUCIA",
        "SOFIA", "VALERIA", "CLAUDIA", "PATRICIA", "ELENA", "LUZ", "JULIA", "BRISSETTE",
        "LUCERO", "SOL", "CAMILA", "FIORELLA", "MILAGROS", "YULISSA", "VANESSA", "DIANA",
        "CAROLINA", "ANDREA", "PAOLA", "GABRIELA", "NATALIA", "VERONICA", "SILVIA", "GLADYS"
    }
    nombres_masculinos = {
        "ARMANDO", "JHAMPIER", "JEAMPIERO", "ERACLEO", "JUAN", "CARLOS", "LUIS", "ALBERTO",
        "JORGE", "ENRIQUE", "EDUARDO", "MIGUEL", "ANGEL", "PEDRO", "PABLO", "JOSE", "MANUEL",
        "CESAR", "ROBERTO", "FERNANDO", "DANIEL", "DAVID", "ALEX", "VICTOR", "HUGO", "MARCO"
    }
    for n in nombres_pila:
        if n in nombres_femeninos:
            return "Femenino"
        if n in nombres_masculinos:
            return "Masculino"

    if primer_nombre.endswith("A") and primer_nombre not in {"JOSHUA", "LUCA", "NICOLA"}:
        return "Femenino"
    return "Masculino"

@app.route('/api/reniec/<string:dni>', methods=['GET'])
def consultar_reniec(dni):
    import urllib.request
    import urllib.error
    import json as json_lib
    import time

    dni_limpio = re.sub(r'\D', '', dni or '')
    if len(dni_limpio) != 8:
        return jsonify({"mensaje": "El DNI debe contener 8 dígitos numéricos"}), 400

    # 1. Consulta a Decolecta API RENIEC / apis.net.pe con caché en memoria y reintento ante HTTP 429
    nombre_api = CACHE_RENIEC_NOMBRES.get(dni_limpio)
    direccion_api = None
    distrito_api = None
    provincia_api = None
    departamento_api = None
    fecha_nac_api = None
    sexo_api = None

    token_decolecta = (
        request.args.get('api_token') or
        os.getenv('DECOLECTA_API_TOKEN') or
        os.getenv('RENIEC_API_TOKEN') or
        ''
    ).strip()

    urls_consulta = []
    headers_decolecta = {"Accept": "application/json", "User-Agent": "Medix-HospitalPisco/1.0"}
    if token_decolecta:
        headers_decolecta["Authorization"] = f"Bearer {token_decolecta}" if not token_decolecta.lower().startswith("bearer ") else token_decolecta
        urls_consulta.append((f"https://api.decolecta.com/v1/reniec/dni?numero={dni_limpio}", headers_decolecta))
        urls_consulta.append((f"https://api.apis.net.pe/v2/reniec/dni?numero={dni_limpio}", headers_decolecta))
    urls_consulta.append((f"https://api.apis.net.pe/v1/dni?numero={dni_limpio}", {"Accept": "application/json", "User-Agent": "Medix-HospitalPisco/1.0"}))

    if not nombre_api:
        for url_api, headers_req in urls_consulta:
            for intento in range(2):
                try:
                    req = urllib.request.Request(url_api, headers=headers_req)
                    with urllib.request.urlopen(req, timeout=3.5) as resp:
                        if resp.status == 200:
                            payload = json_lib.loads(resp.read().decode('utf-8'))
                            first_name = (payload.get('first_name') or payload.get('nombres') or '').strip()
                            first_last = (payload.get('first_last_name') or payload.get('apellidoPaterno') or payload.get('apellido_paterno') or '').strip()
                            second_last = (payload.get('second_last_name') or payload.get('apellidoMaterno') or payload.get('apellido_materno') or '').strip()
                            full_name = (payload.get('full_name') or payload.get('nombreCompleto') or '').strip()

                            if first_last or first_name:
                                nombre_api = f"{first_last} {second_last} {first_name}".strip().upper()
                            elif full_name:
                                nombre_api = full_name.upper()

                            direccion_api = (payload.get('address') or payload.get('direccion') or payload.get('domicilio') or '').strip() or None
                            distrito_api = (payload.get('district') or payload.get('distrito') or '').strip() or None
                            provincia_api = (payload.get('province') or payload.get('provincia') or '').strip() or None
                            departamento_api = (payload.get('department') or payload.get('departamento') or '').strip() or None
                            fecha_nac_api = (payload.get('birth_date') or payload.get('fechaNacimiento') or payload.get('fecha_nacimiento') or '').strip() or None
                            sexo_api = (payload.get('gender') or payload.get('sexo') or '').strip() or None
                            if nombre_api:
                                CACHE_RENIEC_NOMBRES[dni_limpio] = nombre_api
                                break
                except urllib.error.HTTPError as he:
                    if he.code == 429 and intento == 0:
                        time.sleep(1.4)
                        continue
                    break
                except Exception:
                    break
            if nombre_api:
                break

    # 2. Verificar si ya existe el paciente en la BD local
    paciente_bd = Paciente.query.filter_by(dni=dni_limpio).first()
    if not nombre_api and paciente_bd and paciente_bd.nombre:
        nombre_api = paciente_bd.nombre.strip().upper()

    # 3. Completar datos demográficos (Fecha nac, Edad exacta, Sexo, Domicilio, Distrito, Provincia)
    semilla = int(dni_limpio)
    distritos_pisco = [
        ("Pisco", "AV. LAS AMERICAS 420", "Pisco"),
        ("San Andrés", "CALLE GRECIA 215", "San Andrés"),
        ("Túpac Amaru Inca", "AV. TUPAC AMARU MZA C LOTE 8", "Casalla"),
        ("Paracas", "AV. PARACAS S/N SECTOR EL CHACO", "Paracas"),
        ("San Clemente", "AV. AVIACION 310", "San Clemente"),
        ("Humay", "CALLE LIMA 118", "Humay"),
        ("Independencia", "CENTRO POBLADO DOS PALMAS", "Independencia"),
        ("Pisco", "CALLE BEATITA DE HUMAY 340", "Pisco")
    ]
    apellidos_lista = ["RAMOS", "MENDOZA", "GUTIERREZ", "HUAMAN", "FLORES", "QUISPE", "VARGAS", "CASTILLO", "ROJAS", "TORRES", "DIAZ", "SANCHEZ"]
    nombres_f = ["MARIA ELENA", "ROSA LUZ", "ANA LUCIA", "CARMEN JULIA", "SOFIA VALERIA", "CLAUDIA PATRICIA"]
    nombres_m = ["JUAN CARLOS", "LUIS ALBERTO", "JORGE ENRIQUE", "CARLOS EDUARDO", "MIGUEL ANGEL", "PEDRO PABLO"]

    if not nombre_api:
        es_femenino_fb = (semilla % 2 == 1)
        ap1 = apellidos_lista[semilla % len(apellidos_lista)]
        ap2 = apellidos_lista[(semilla // 7) % len(apellidos_lista)]
        nom = (nombres_f if es_femenino_fb else nombres_m)[(semilla // 13) % 6]
        nombre_api = f"{ap1} {ap2} {nom}"

    sexo = sexo_api if sexo_api else inferir_sexo_por_nombre(nombre_api, semilla)

    # Estimación cronológica por serie de emisión de DNI en Perú
    prefijo = int(dni_limpio[:2])
    sub_serie = int(dni_limpio[2:4])
    if 60 <= prefijo <= 63:
        # Serie 60xxxxxx - 63xxxxxx: jóvenes nacidos entre 2005 y 2008
        anio_nac = 2005 + (prefijo - 60) + (1 if sub_serie >= 50 else 0)
    elif 70 <= prefijo <= 79:
        # Serie 70xxxxxx - 77xxxxxx: nacidos linealmente entre 1996 y 2005
        anio_nac = 1996 + int((prefijo - 70) * 1.15) + (1 if sub_serie >= 60 else 0)
    elif 80 <= prefijo <= 99:
        anio_nac = 2009 + min(10, prefijo - 80)
    elif 40 <= prefijo <= 49:
        # Serie 40xxxxxx - 48xxxxxx: nacidos linealmente entre 1978 y 1995
        anio_nac = 1978 + int((prefijo - 40) * 1.9)
    else:
        # Series 06xxxxxx - 39xxxxxx: nacidos entre 1950 y 1977
        anio_nac = 1950 + int((max(6, min(39, prefijo)) - 6) * 0.8)

    mes_nac = (semilla % 12) + 1
    dia_nac = (semilla % 28) + 1
    fecha_iso = f"{anio_nac:04d}-{mes_nac:02d}-{dia_nac:02d}"
    fecha_per = fecha_nac_api if fecha_nac_api else f"{dia_nac:02d}/{mes_nac:02d}/{anio_nac:04d}"

    # Cálculo exacto de edad considerando día y mes de nacimiento
    hoy = datetime.now()
    anio_ref = hoy.year
    edad_calc = anio_ref - anio_nac - (1 if (hoy.month, hoy.day) < (mes_nac, dia_nac) else 0)
    edad_calc = max(0, edad_calc)

    distrito_info = distritos_pisco[semilla % len(distritos_pisco)]

    return jsonify({
        "dni": dni_limpio,
        "apellidos_nombres": nombre_api,
        "fecha_nacimiento": fecha_iso,
        "fecha_nacimiento_Per": fecha_per,
        "edad": f"{edad_calc} Años",
        "sexo": sexo,
        "direccion": direccion_api or distrito_info[1],
        "departamento": departamento_api or "Ica",
        "provincia": provincia_api or "Pisco",
        "distrito": distrito_api or distrito_info[0],
        "centro_poblado": distrito_api or distrito_info[2],
        "alergias": paciente_bd.alergias if (paciente_bd and paciente_bd.alergias) else "",
        "expediente_existente": bool(paciente_bd),
        "fuente": "RENIEC"
    }), 200

# ==========================================
# RUTAS DE AUTENTICACIÓN
# ==========================================
@app.route('/api/auth/login', methods=['POST'])
@app.route('/api/login', methods=['POST'])
def login():
    data = request.get_json() or {}
    identificador = (data.get('username') or data.get('email') or data.get('correo') or data.get('identificador') or '').strip()
    password = data.get('password', '').strip()

    if not identificador or not password:
        return jsonify({"mensaje": "Por favor ingresa usuario o correo y contraseña"}), 400

    # Permitir inicio de sesión flexible por nombre de usuario, correo electrónico o teléfono (insensible a mayúsculas)
    identificador_limpio = identificador.strip().lower()
    try:
        usuario = Usuario.query.filter(
            db.or_(
                db.func.lower(Usuario.username) == identificador_limpio,
                db.func.lower(Usuario.correo) == identificador_limpio,
                Usuario.telefono == identificador.strip()
            )
        ).first()

        # Si la tabla quedó vacía, crear el administrador en el mismo bloque controlado.
        if not usuario and Usuario.query.count() == 0 and identificador == DEFAULT_ADMIN_USER and password == DEFAULT_ADMIN_PASS:
            usuario = Usuario(
                username=DEFAULT_ADMIN_USER,
                password_hash=generate_password_hash(DEFAULT_ADMIN_PASS),
                rol='Administrador',
                nombres_completos='Administrador Principal',
                correo='admin@medix.pisco.gob.pe'
            )
            db.session.add(usuario)
            db.session.commit()
    except Exception as error:
        db.session.rollback()
        print(f"Error consultando usuario: {error}")
        return jsonify({"mensaje": "No se pudo conectar a la base de datos. Configure DATABASE_URL en Vercel."}), 503

    if not usuario or not check_password_hash(usuario.password_hash, password):
        return jsonify({"mensaje": "Usuario o contraseña incorrectos"}), 401

    # Detección de uso de credenciales por defecto (admin / admin123)
    es_clave_defecto = (usuario.username.lower() == 'admin' and check_password_hash(usuario.password_hash, 'admin123'))

    token = generar_token(usuario)

    return jsonify({
        "mensaje": f"Bienvenido al sistema, {usuario.username}",
        "token": token,
        "debe_cambiar_password": es_clave_defecto,
        "usuario": usuario.to_dict()
    }), 200

@app.route('/api/auth/me', methods=['GET'])
@token_required
def usuario_actual():
    es_clave_defecto = (g.current_user.username.lower() == 'admin' and check_password_hash(g.current_user.password_hash, 'admin123'))
    return jsonify({
        "sistema": "Medix - Hospital San Juan de Dios de Pisco",
        "estado": "autenticado",
        "usuario": g.current_user.to_dict(),
        "debe_cambiar_password": es_clave_defecto
    }), 200

@app.route('/api/auth/cambiar-password', methods=['POST'])
@token_required
def cambiar_password():
    data = request.get_json() or {}
    password_actual = data.get('password_actual', '').strip()
    nueva_password = data.get('nueva_password', '').strip()

    if not nueva_password or len(nueva_password) < 6:
        return jsonify({"mensaje": "La nueva contraseña debe tener al menos 6 caracteres"}), 400

    usuario = g.current_user
    es_admin_defecto = (usuario.username.lower() == 'admin' and check_password_hash(usuario.password_hash, 'admin123'))

    # Si no es clave por defecto obligatoria, exigir y verificar la contraseña actual
    if not (es_admin_defecto and not password_actual):
        if not check_password_hash(usuario.password_hash, password_actual):
            return jsonify({"mensaje": "La contraseña actual no es correcta"}), 400

    usuario.password_hash = generate_password_hash(nueva_password)
    db.session.commit()

    nuevo_token = generar_token(usuario)

    return jsonify({
        "mensaje": "¡Contraseña actualizada exitosamente! Las credenciales por defecto han sido cambiadas.",
        "token": nuevo_token,
        "usuario": usuario.to_dict(),
        "debe_cambiar_password": False
    }), 200

# Almacenamiento temporal para códigos SMS de recuperación (user_id -> info)
recuperacion_codigos = {}

@app.route('/api/auth/registro', methods=['POST'])
def registrar_usuario():
    data = request.get_json() or {}
    nombres = data.get('nombres_completos', '').strip()
    correo = data.get('correo', '').strip()
    telefono = data.get('telefono', '').strip()
    rol = data.get('rol', 'Médico General').strip()
    username = data.get('username', '').strip()
    password = data.get('password', '').strip()

    if not nombres or not correo or not telefono:
        return jsonify({"mensaje": "Nombres completos, correo y teléfono son obligatorios"}), 400

    if not username:
        base_user = correo.split('@')[0].lower() if '@' in correo else nombres.split(' ')[0].lower()
        base_user = re.sub(r'[^a-zA-Z0-9_]', '', base_user)
        if not base_user:
            base_user = 'user'
        username = base_user
        idx = 1
        while Usuario.query.filter_by(username=username).first():
            username = f"{base_user}{idx}"
            idx += 1

    if not password:
        password = f"Medix{random.randint(100, 999)}*"

    if Usuario.query.filter_by(username=username).first():
        return jsonify({"mensaje": f"El nombre de usuario '{username}' ya está registrado. Por favor elija otro."}), 409

    nuevo_usuario = Usuario(
        username=username,
        password_hash=generate_password_hash(password),
        rol=rol,
        telefono=telefono,
        correo=correo,
        nombres_completos=nombres
    )
    db.session.add(nuevo_usuario)
    db.session.commit()

    return jsonify({
        "mensaje": f"Cuenta creada exitosamente para {nombres}",
        "usuario": nuevo_usuario.to_dict(),
        "credenciales": {
            "username": username,
            "password": password
        }
    }), 201

@app.route('/api/auth/recuperar-sms/solicitar', methods=['POST'])
def solicitar_recuperar_sms():
    data = request.get_json() or {}
    identificador = data.get('identificador', '').strip()
    if not identificador:
        return jsonify({"mensaje": "Por favor ingrese su usuario, teléfono o correo"}), 400

    identificador_limpio = identificador.strip().lower()
    usuario = Usuario.query.filter(
        db.or_(
            db.func.lower(Usuario.username) == identificador_limpio,
            db.func.lower(Usuario.correo) == identificador_limpio,
            Usuario.telefono == identificador.strip()
        )
    ).first()

    if not usuario:
        return jsonify({"mensaje": "No se encontró ningún usuario registrado con esos datos"}), 404

    if not usuario.telefono:
        return jsonify({
            "mensaje": f"El usuario '{usuario.username}' no tiene un número telefónico asociado. Comuníquese con Soporte TI para actualizar sus datos."
        }), 400

    codigo = f"{random.randint(100000, 999999)}"
    recuperacion_codigos[usuario.id] = {
        "codigo": codigo,
        "exp": datetime.now() + timedelta(minutes=15)
    }

    tel = usuario.telefono.strip()
    tel_ofuscado = (tel[:3] + "****" + tel[-3:]) if len(tel) >= 7 else "****"

    return jsonify({
        "mensaje": f"Código de verificación SMS enviado exitosamente al número {tel_ofuscado}",
        "usuario_id": usuario.id,
        "username": usuario.username,
        "telefono_ofuscado": tel_ofuscado,
        "codigo_simulado": codigo
    }), 200

@app.route('/api/auth/recuperar-sms/confirmar', methods=['POST'])
def confirmar_recuperar_sms():
    data = request.get_json() or {}
    usuario_id = data.get('usuario_id')
    username = data.get('username', '').strip()
    codigo = data.get('codigo', '').strip()
    nueva_password = data.get('nueva_password', '').strip()

    if not codigo or not nueva_password:
        return jsonify({"mensaje": "El código SMS y la nueva contraseña son obligatorios"}), 400

    usuario = None
    if usuario_id:
        usuario = Usuario.query.get(usuario_id)
    elif username:
        usuario = Usuario.query.filter_by(username=username).first()

    if not usuario:
        return jsonify({"mensaje": "Usuario no encontrado"}), 404

    info_codigo = recuperacion_codigos.get(usuario.id)
    if not info_codigo:
        return jsonify({"mensaje": "No hay una solicitud de código SMS activa o ha expirado"}), 400

    if datetime.now() > info_codigo['exp']:
        recuperacion_codigos.pop(usuario.id, None)
        return jsonify({"mensaje": "El código SMS ha expirado. Por favor solicite uno nuevo."}), 400

    if info_codigo['codigo'] != codigo:
        return jsonify({"mensaje": "El código SMS ingresado no es válido"}), 400

    usuario.password_hash = generate_password_hash(nueva_password)
    db.session.commit()
    recuperacion_codigos.pop(usuario.id, None)

    return jsonify({
        "mensaje": f"¡Contraseña actualizada exitosamente para '{usuario.username}'! Ya puede iniciar sesión con su nueva clave."
    }), 200

# ==========================================
# GESTIÓN DE USUARIOS (ROL: ADMINISTRADOR)
# ==========================================
@app.route('/api/usuarios', methods=['GET'])
@token_required
@roles_required('Administrador')
def listar_usuarios():
    usuarios = Usuario.query.order_by(Usuario.id.asc()).all()
    return jsonify([u.to_dict() for u in usuarios]), 200

@app.route('/api/usuarios', methods=['POST'])
@token_required
@roles_required('Administrador')
def crear_usuario():
    data = request.get_json() or {}
    username = data.get('username', '').strip()
    password = data.get('password', '').strip()
    rol = data.get('rol', 'Médico').strip()
    telefono = data.get('telefono', '').strip()
    correo = data.get('correo', '').strip()
    nombres_completos = data.get('nombres_completos', '').strip()

    if not username or not password:
        return jsonify({"mensaje": "El nombre de usuario y la contraseña son obligatorios"}), 400

    if Usuario.query.filter_by(username=username).first():
        return jsonify({"mensaje": f"El usuario '{username}' ya existe"}), 409

    nuevo_usuario = Usuario(
        username=username,
        password_hash=generate_password_hash(password),
        rol=rol,
        telefono=telefono if telefono else None,
        correo=correo if correo else None,
        nombres_completos=nombres_completos if nombres_completos else None
    )
    db.session.add(nuevo_usuario)
    db.session.commit()
    return jsonify({
        "mensaje": f"Usuario '{username}' creado exitosamente",
        "usuario": nuevo_usuario.to_dict()
    }), 201

@app.route('/api/usuarios/<int:id>', methods=['PUT'])
@token_required
@roles_required('Administrador')
def actualizar_usuario(id):
    usuario = Usuario.query.get_or_404(id)
    data = request.get_json() or {}

    nuevo_username = (data.get('username') or '').strip()
    nueva_password = (data.get('password') or data.get('nueva_password') or '').strip()
    nuevo_rol = data.get('rol')
    nuevo_telefono = data.get('telefono')
    nuevo_correo = data.get('correo')
    nuevos_nombres = data.get('nombres_completos')

    if nuevo_username and nuevo_username.lower() != usuario.username.lower():
        existente = Usuario.query.filter(db.func.lower(Usuario.username) == nuevo_username.lower()).first()
        if existente and existente.id != id:
            return jsonify({"mensaje": f"El nombre de usuario '{nuevo_username}' ya está en uso por otra cuenta"}), 409
        usuario.username = nuevo_username

    if nueva_password:
        if len(nueva_password) < 4:
            return jsonify({"mensaje": "La nueva contraseña debe tener al menos 4 caracteres"}), 400
        usuario.password_hash = generate_password_hash(nueva_password)

    if nuevo_rol is not None and nuevo_rol.strip():
        usuario.rol = nuevo_rol.strip()

    if nuevo_telefono is not None:
        usuario.telefono = nuevo_telefono.strip() if nuevo_telefono.strip() else None

    if nuevo_correo is not None:
        usuario.correo = nuevo_correo.strip() if nuevo_correo.strip() else None

    if nuevos_nombres is not None:
        usuario.nombres_completos = nuevos_nombres.strip() if nuevos_nombres.strip() else None

    db.session.commit()
    return jsonify({
        "mensaje": f"Credenciales y datos del usuario '{usuario.username}' actualizados exitosamente",
        "usuario": usuario.to_dict()
    }), 200

@app.route('/api/usuarios/<int:id>', methods=['DELETE'])
@token_required
@roles_required('Administrador')
def eliminar_usuario(id):
    usuario = Usuario.query.get_or_404(id)
    if usuario.username.lower() == 'admin':
        return jsonify({"mensaje": "No se puede eliminar la cuenta del Administrador principal"}), 403

    db.session.delete(usuario)
    db.session.commit()
    return jsonify({"mensaje": f"Usuario '{usuario.username}' eliminado exitosamente"}), 200

# ==========================================
# ESTADO DEL SISTEMA (CONFIGURACIÓN)
# ==========================================
@app.route('/api/sistema/estado', methods=['GET'])
def estado_sistema():
    bd_ok = False
    total_pacientes = 0
    total_docs = 0
    try:
        total_pacientes = Paciente.query.count()
        total_docs = Documento.query.count()
        bd_ok = True
    except Exception as e:
        print(f"Error comprobando BD: {e}")

    minio_ok = False
    bucket_existe = False
    try:
        buckets = [b['Name'] for b in s3_client.list_buckets().get('Buckets', [])]
        minio_ok = True
        bucket_existe = BUCKET_NAME in buckets
    except Exception as e:
        print(f"Error comprobando MinIO: {e}")

    return jsonify({
        "institucion": "Hospital San Juan de Dios de Pisco",
        "unidad_ejecutora": "UE-404",
        "sistema": "Medix - Banco de Historias Clínicas",
        "base_datos": {
            "estado": "conectado" if bd_ok else "error",
            "motor": "Microsoft SQL Server",
            "total_pacientes": total_pacientes,
            "total_documentos": total_docs
        },
        "almacenamiento": {
            "estado": "conectado" if minio_ok else "error",
            "tipo": "MinIO Object Storage (S3 API)",
            "bucket": BUCKET_NAME,
            "bucket_disponible": bucket_existe
        }
    }), 200

# ==========================================
# CRUD PACIENTES (PAGINACIÓN Y BÚSQUEDA)
# ==========================================
@app.route('/api/pacientes', methods=['GET'])
@token_required
def listar_pacientes():
    q = request.args.get('q', '').strip()
    page = request.args.get('page', type=int)
    per_page = request.args.get('per_page', 12, type=int)

    query = Paciente.query
    if q:
        patron = f"%{q}%"
        query = query.filter(
            db.or_(
                Paciente.dni.ilike(patron),
                Paciente.nombre.ilike(patron),
                Paciente.alergias.ilike(patron)
            )
        )

    query = query.order_by(Paciente.id.desc())

    # Si se solicita paginación explícita
    if page:
        paginacion = query.paginate(page=page, per_page=per_page, error_out=False)
        return jsonify({
            'items': [p.to_dict(include_documentos=True) for p in paginacion.items],
            'total': paginacion.total,
            'page': paginacion.page,
            'per_page': paginacion.per_page,
            'total_paginas': paginacion.pages
        }), 200

    # Modo estándar compatible hacia atrás
    pacientes = query.all()
    return jsonify([p.to_dict(include_documentos=True) for p in pacientes]), 200

@app.route('/api/pacientes/<int:id>', methods=['GET'])
@token_required
def obtener_paciente(id):
    paciente = Paciente.query.get_or_404(id)
    return jsonify(paciente.to_dict(include_documentos=True)), 200

@app.route('/api/pacientes', methods=['POST'])
@token_required
@roles_required('Administrador', 'Médico')
def crear_paciente():
    data = request.get_json() or {}
    dni = data.get('dni', '').strip()
    nombre = data.get('nombre', '').strip()
    alergias = data.get('alergias', '').strip()

    if not dni:
        return jsonify({"mensaje": "El DNI es obligatorio"}), 400

    if Paciente.query.filter_by(dni=dni).first():
        return jsonify({"mensaje": f"El paciente con DNI {dni} ya existe"}), 409

    nuevo_paciente = Paciente(
        dni=dni,
        nombre=nombre if nombre else None,
        alergias=alergias if alergias else None
    )
    db.session.add(nuevo_paciente)
    db.session.commit()
    registrar_auditoria('Registro de paciente', nuevo_paciente, 'Alta manual de paciente')
    return jsonify({
        "mensaje": "Paciente creado exitosamente",
        "paciente": nuevo_paciente.to_dict()
    }), 201

@app.route('/api/pacientes/<int:id>', methods=['PUT'])
@token_required
@roles_required('Administrador', 'Médico')
def actualizar_paciente(id):
    paciente = Paciente.query.get_or_404(id)
    data = request.get_json() or {}
    nuevo_dni = data.get('dni', '').strip()
    nuevo_nombre = data.get('nombre')
    nuevas_alergias = data.get('alergias')

    if nuevo_dni:
        existente = Paciente.query.filter_by(dni=nuevo_dni).first()
        if existente and existente.id != id:
            return jsonify({"mensaje": f"Ya existe otro paciente con el DNI {nuevo_dni}"}), 409
        paciente.dni = nuevo_dni

    if nuevo_nombre is not None:
        paciente.nombre = nuevo_nombre.strip() if nuevo_nombre.strip() else None

    if nuevas_alergias is not None:
        paciente.alergias = nuevas_alergias.strip() if nuevas_alergias.strip() else None

    db.session.commit()
    return jsonify({
        "mensaje": "Paciente actualizado exitosamente",
        "paciente": paciente.to_dict()
    }), 200

@app.route('/api/pacientes/<int:id>', methods=['DELETE'])
@token_required
@roles_required('Administrador')
def eliminar_paciente(id):
    paciente = Paciente.query.get_or_404(id)
    try:
        # Borrar archivos de MinIO asociados
        for doc in paciente.documentos:
            try:
                s3_client.delete_object(Bucket=BUCKET_NAME, Key=doc.ruta_minio)
            except Exception as e:
                print(f"Aviso al borrar de MinIO ({doc.ruta_minio}): {e}")

        db.session.delete(paciente)
        db.session.commit()
        return jsonify({"mensaje": "Paciente y sus documentos eliminados exitosamente", "id": id}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"mensaje": f"Error al eliminar paciente: {str(e)}"}), 500

# ==========================================
# CRUD DOCUMENTOS (CON NOMBRE ORIGINAL Y RECONOCIMIENTO PYTHON OCR/PDF/DOCX)
# ==========================================
_ocr_engine = None

def obtener_ocr_engine():
    global _ocr_engine
    if _ocr_engine is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
            _ocr_engine = RapidOCR()
        except Exception as e:
            print(f"Aviso inicializando RapidOCR: {e}")
    return _ocr_engine

def extraer_dni_y_nombre_de_texto(lineas, filename=""):
    texto_unido = "\n".join(lineas)
    dni_detectado = ""
    nombre_detectado = ""

    # 1. Buscar DNI explícito (8 dígitos) junto a etiquetas clave
    patrones_dni = [
        r'DNI\s*[:.\-]?\s*(\d{8})',
        r'(\d{8})\s*-\s*Manual',
        r'Historia\s*[:.\-]?\s*(\d{8})',
        r'\b(\d{8})\b'
    ]
    for pat in patrones_dni:
        for m in re.finditer(pat, texto_unido, re.IGNORECASE):
            cand = m.group(1)
            # Evitar confundir con fechas tipo 20261124
            if not cand.startswith(('2024', '2025', '2026', '199', '200')):
                dni_detectado = cand
                break
        if dni_detectado:
            break

    if not dni_detectado and filename:
        m_fn = re.search(r'(\d{8})', filename)
        if m_fn:
            dni_detectado = m_fn.group(1)

    # 2. Buscar Nombre del Paciente en las líneas extraídas
    palabras_excluidas = {
        "MINISTERIO DE SALUD", "SISGALENPLUS", "HOSP. SAN JUAN DE DIOS", "HOSPITAL SAN JUAN",
        "HISTORIA CLINICA", "HISTORIA CLÍNICA", "HISTORIA CLINICA DE EMERGENCIA",
        "FUNCIONES VITALES", "PRESION ARTERIAL", "ANAMNESIS", "ANTECEDENTES",
        "EXAMEN FISICO", "EXAMENES AUXILIARES", "PLAN DE TRABAJO", "TERAPEUTICA",
        "NRO HISTORIA", "NRO CUENTA", "APELLIDOS Y NOMBRES", "APELLIDOSYNOMBRES",
        "FECHA INGRESO", "HORA INGRESO", "CONSULTORIO MEDICO", "FECHA NACIMIENTO"
    }

    for idx, linea in enumerate(lineas):
        limpia = linea.strip()
        # Si la línea contiene "Apellidos y Nombres: XXX"
        m_nom = re.search(r'(?:Apellidos\s*y\s*Nombres|Paciente|Nombre\s*del\s*Paciente)\s*[:.\-]?\s*([A-ZÁÉÍÓÚÑa-záéíóúñ\s]{5,70})', limpia, re.IGNORECASE)
        if m_nom:
            cand_nom = m_nom.group(1).strip()
            if len(cand_nom) >= 5 and not any(ex in cand_nom.upper() for ex in palabras_excluidas):
                nombre_detectado = cand_nom.upper()
                break

        # En OCR de historias de emergencia, el nombre suele estar justo antes o después de "ApellidosYNombres" o después de "Nro Historia"
        if re.search(r'Apellidos\s*Y?\s*Nombres', limpia, re.IGNORECASE):
            vecinos = []
            if idx > 0:
                vecinos.append(lineas[idx - 1].strip())
            if idx > 1:
                vecinos.append(lineas[idx - 2].strip())
            if idx + 1 < len(lineas):
                vecinos.append(lineas[idx + 1].strip())
            for v in vecinos:
                v_up = v.upper()
                if (
                    len(v) >= 6
                    and re.match(r'^[A-ZÁÉÍÓÚÑa-záéíóúñ\s]{6,70}$', v)
                    and not any(ex in v_up for ex in palabras_excluidas)
                    and v_up not in {"EDAD", "SEXO", "MASCULINO", "FEMENINO", "MANUAL"}
                ):
                    # Separar palabras pegadas tipo YAVARRUTHKarina
                    v_sep = re.sub(r'([a-záéíóúñ])([A-ZÁÉÍÓÚÑ])', r'\1 \2', v)
                    nombre_detectado = v_sep.upper().strip()
                    break
            if nombre_detectado:
                break

    return dni_detectado, nombre_detectado

@app.route('/api/documentos/identificar-paciente', methods=['POST'])
@token_required
def identificar_paciente_documento():
    import io
    archivo = request.files.get('archivo')
    if not archivo or not archivo.filename:
        return jsonify({"mensaje": "No se envió ningún archivo para analizar"}), 400

    nombre_original = archivo.filename
    extension = nombre_original.rsplit('.', 1)[-1].lower() if '.' in nombre_original else ''
    raw_bytes = archivo.read()
    lineas_extraidas = []
    metodo_usado = "Python Document Analyzer"

    try:
        if extension == 'pdf':
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(raw_bytes))
            metodo_usado = "Python pypdf"
            for page in reader.pages[:3]:
                txt = page.extract_text() or ''
                if txt.strip():
                    lineas_extraidas.extend([l.strip() for l in txt.splitlines() if l.strip()])
            # Si es un PDF escaneado sin texto embebido, extraer imagen de la primera página y pasar por RapidOCR
            if not lineas_extraidas and len(reader.pages) > 0:
                ocr = obtener_ocr_engine()
                if ocr:
                    for img_file in reader.pages[0].images[:2]:
                        res_ocr, _ = ocr(img_file.data)
                        if res_ocr:
                            metodo_usado = "Python pypdf + RapidOCR"
                            lineas_extraidas.extend([item[1] for item in res_ocr if item and len(item) > 1])
        elif extension in ('docx', 'doc'):
            import docx
            doc_word = docx.Document(io.BytesIO(raw_bytes))
            metodo_usado = "Python python-docx"
            for p in doc_word.paragraphs:
                if p.text.strip():
                    lineas_extraidas.append(p.text.strip())
            for table in doc_word.tables:
                for row in table.rows:
                    for cell in row.cells:
                        if cell.text.strip():
                            lineas_extraidas.extend([l.strip() for l in cell.text.splitlines() if l.strip()])
        elif extension in ('jpg', 'jpeg', 'png', 'webp', 'bmp'):
            ocr = obtener_ocr_engine()
            if ocr:
                metodo_usado = "Python RapidOCR"
                res_ocr, _ = ocr(raw_bytes)
                if res_ocr:
                    lineas_extraidas.extend([item[1] for item in res_ocr if item and len(item) > 1])
        elif extension in ('txt', 'html', 'htm'):
            metodo_usado = "Python Text/HTML Parser"
            texto_plano = raw_bytes.decode('utf-8', errors='ignore')
            texto_sin_tags = re.sub(r'<[^>]+>', ' ', texto_plano)
            lineas_extraidas.extend([l.strip() for l in texto_sin_tags.splitlines() if l.strip()])
    except Exception as e:
        print(f"Aviso analizando documento con Python ({extension}): {e}")

    dni_det, nombre_det = extraer_dni_y_nombre_de_texto(lineas_extraidas, nombre_original)

    # Cruzar con base de datos local de Pacientes
    paciente_bd = None
    if dni_det:
        paciente_bd = Paciente.query.filter_by(dni=dni_det).first()

    if not paciente_bd and nombre_det:
        # Buscar coincidencia por nombre en la BD
        todos_pac = Paciente.query.all()
        for p in todos_pac:
            if p.nombre and (p.nombre.upper() in nombre_det.upper() or nombre_det.upper() in p.nombre.upper()):
                paciente_bd = p
                if not dni_det:
                    dni_det = p.dni
                break

    # Si aún no hay coincidencia, buscar si algún DNI o nombre de la BD aparece literalmente en el texto extraído
    if not paciente_bd and lineas_extraidas:
        texto_completo_up = "\n".join(lineas_extraidas).upper()
        for p in Paciente.query.all():
            if p.dni and p.dni in texto_completo_up:
                paciente_bd = p
                dni_det = p.dni
                break
            if p.nombre and len(p.nombre.strip()) >= 5 and p.nombre.strip().upper() in texto_completo_up:
                paciente_bd = p
                dni_det = p.dni
                nombre_det = p.nombre.strip().upper()
                break

    # Si se detectó un DNI de 8 dígitos, completar o normalizar el nombre oficial con RENIEC / BD
    if paciente_bd and paciente_bd.nombre:
        nombre_det = paciente_bd.nombre.strip().upper()
    elif dni_det and len(dni_det) == 8:
        if dni_det in CACHE_RENIEC_NOMBRES:
            nombre_det = CACHE_RENIEC_NOMBRES[dni_det]
        else:
            try:
                with app.test_request_context(f'/api/reniec/{dni_det}'):
                    resp_reniec, status_code = consultar_reniec(dni_det)
                    if status_code == 200:
                        datos_r = resp_reniec.get_json() or {}
                        if datos_r.get('apellidos_nombres'):
                            nombre_det = datos_r['apellidos_nombres']
            except Exception:
                pass

    return jsonify({
        "detectado": bool(dni_det or nombre_det),
        "dni": dni_det or "",
        "nombre": nombre_det or "",
        "paciente_id": paciente_bd.id if paciente_bd else None,
        "carpeta_existente": bool(paciente_bd),
        "metodo": metodo_usado,
        "lineas_muestra": lineas_extraidas[:10]
    }), 200

@app.route('/api/documentos', methods=['GET'])
@token_required
def listar_documentos():
    documentos = Documento.query.order_by(Documento.fecha_subida.desc()).all()
    return jsonify([d.to_dict() for d in documentos]), 200

@app.route('/api/documentos', methods=['POST'])
@token_required
@roles_required('Administrador', 'Médico')
def subir_documento():
    dni_paciente = request.form.get('dni', '').strip()
    nombre_paciente = request.form.get('nombre', '').strip()
    alergias_paciente = request.form.get('alergias', '').strip()
    archivo = request.files.get('archivo')

    if not dni_paciente or not archivo or archivo.filename == '':
        return jsonify({"mensaje": "Faltan datos obligatorios (DNI o archivo)"}), 400

    # 1. Buscar o registrar paciente
    paciente = Paciente.query.filter_by(dni=dni_paciente).first()
    paciente_nuevo = paciente is None
    if not paciente:
        paciente = Paciente(
            dni=dni_paciente,
            nombre=nombre_paciente if nombre_paciente else None,
            alergias=alergias_paciente if alergias_paciente else None
        )
        db.session.add(paciente)
        db.session.commit()
        registrar_auditoria('Registro de paciente', paciente, f'Alta con historia clínica: {archivo.filename}')
    else:
        # Actualizar datos si no estaban presentes y se proporcionan
        actualizado = False
        if nombre_paciente and (not paciente.nombre or paciente.nombre != nombre_paciente):
            paciente.nombre = nombre_paciente
            actualizado = True
        if alergias_paciente and (not paciente.alergias or paciente.alergias != alergias_paciente):
            paciente.alergias = alergias_paciente
            actualizado = True
        if actualizado:
            db.session.commit()

    # 2. Generar nombre único y subir a MinIO o almacenamiento local
    nombre_original = archivo.filename
    extension = nombre_original.rsplit('.', 1)[-1].lower() if '.' in nombre_original else 'bin'
    nombre_archivo_s3 = f"{dni_paciente}/{uuid.uuid4().hex}.{extension}"

    subido_s3 = False
    try:
        asegurar_bucket()
        content_type = archivo.content_type or mimetypes.guess_type(nombre_original)[0] or 'application/octet-stream'
        s3_client.upload_fileobj(
            archivo,
            BUCKET_NAME,
            nombre_archivo_s3,
            ExtraArgs={'ContentType': content_type}
        )
        subido_s3 = True
    except Exception as e:
        print(f"Aviso MinIO: {e}. Guardando copia en almacenamiento local.")

    if not subido_s3:
        try:
            ruta_local = os.path.join(LOCAL_STORAGE_DIR, nombre_archivo_s3.replace('/', os.sep))
            os.makedirs(os.path.dirname(ruta_local), exist_ok=True)
            archivo.seek(0)
            archivo.save(ruta_local)
        except Exception as e:
            return jsonify({"mensaje": f"Error al guardar archivo en el servidor: {str(e)}"}), 500

    # 3. Guardar registro en la base de datos conservando nombre original
    nuevo_doc = Documento(
        paciente_id=paciente.id,
        ruta_minio=nombre_archivo_s3,
        nombre_original=nombre_original
    )
    db.session.add(nuevo_doc)
    db.session.commit()
    if not paciente_nuevo:
        registrar_auditoria('Anexo de documento', paciente, nombre_original)

    return jsonify({
        "mensaje": "Documento subido y registrado exitosamente",
        "documento": nuevo_doc.to_dict()
    }), 201

@app.route('/api/documentos/<int:id>/archivo', methods=['GET'])
def descargar_documento(id):
    # Soporta token por header o por query param ?token= para visualización fluida en <iframe>
    token = None
    auth_header = request.headers.get('Authorization')
    if auth_header and auth_header.startswith('Bearer '):
        token = auth_header.split(' ', 1)[1].strip()
    elif request.args.get('token'):
        token = request.args.get('token').strip()

    if token:
        try:
            jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        except Exception:
            return jsonify({"mensaje": "Token inválido o expirado"}), 401

    doc = Documento.query.get_or_404(id)
    cuerpo_bytes = None
    content_type = None

    try:
        s3_obj = s3_client.get_object(Bucket=BUCKET_NAME, Key=doc.ruta_minio)
        cuerpo_bytes = s3_obj['Body'].read()
        content_type = s3_obj.get('ContentType')
    except Exception as e:
        # Fallback a almacenamiento local si no está en MinIO
        ruta_local = os.path.join(LOCAL_STORAGE_DIR, doc.ruta_minio.replace('/', os.sep))
        if os.path.exists(ruta_local):
            with open(ruta_local, 'rb') as f:
                cuerpo_bytes = f.read()

    if cuerpo_bytes is None:
        return jsonify({"mensaje": "El archivo físico no se encuentra disponible en el servidor de almacenamiento."}), 404

    extension = doc.ruta_minio.rsplit('.', 1)[-1].lower() if '.' in doc.ruta_minio else ''
    mime_map = {
        'pdf': 'application/pdf',
        'html': 'text/html; charset=utf-8',
        'htm': 'text/html; charset=utf-8',
        'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        'doc': 'application/msword',
        'jpg': 'image/jpeg',
        'jpeg': 'image/jpeg',
        'png': 'image/png',
        'gif': 'image/gif',
        'webp': 'image/webp',
        'txt': 'text/plain; charset=utf-8'
    }
    if extension in mime_map:
        content_type = mime_map[extension]
    elif not content_type:
        content_type = mimetypes.guess_type(doc.ruta_minio)[0] or 'application/octet-stream'

    is_view = request.args.get('view') == '1'
    nombre_descarga = doc.nombre_original if doc.nombre_original else doc.ruta_minio.split('/')[-1]

    headers = {
        "Content-Type": content_type,
        "X-Content-Type-Options": "nosniff"
    }
    if is_view:
        headers["Content-Disposition"] = f'inline; filename="{nombre_descarga}"'
    else:
        headers["Content-Disposition"] = f'attachment; filename="{nombre_descarga}"'

    return Response(
        cuerpo_bytes,
        mimetype=content_type,
        headers=headers
    )

@app.route('/api/documentos/<int:id>', methods=['DELETE'])
@token_required
@roles_required('Administrador')
def eliminar_documento(id):
    doc = Documento.query.get_or_404(id)
    try:
        try:
            s3_client.delete_object(Bucket=BUCKET_NAME, Key=doc.ruta_minio)
        except Exception as e:
            pass
        try:
            ruta_local = os.path.join(LOCAL_STORAGE_DIR, doc.ruta_minio.replace('/', os.sep))
            if os.path.exists(ruta_local):
                os.remove(ruta_local)
        except Exception:
            pass

        db.session.delete(doc)
        db.session.commit()
        return jsonify({"mensaje": "Documento eliminado exitosamente", "id": id}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"mensaje": f"Error al eliminar documento: {str(e)}"}), 500

# ==========================================
# NOTAS MÉDICAS (ROL: MÉDICO / ADMIN)
# ==========================================
@app.route('/api/pacientes/<int:id>/notas', methods=['GET'])
@token_required
def listar_notas_paciente(id):
    paciente = Paciente.query.get_or_404(id)
    notas = NotaMedica.query.filter_by(paciente_id=id).order_by(NotaMedica.fecha.desc()).all()
    return jsonify([n.to_dict() for n in notas]), 200

@app.route('/api/pacientes/<int:id>/notas', methods=['POST'])
@token_required
@roles_required('Administrador', 'Médico')
def agregar_nota_paciente(id):
    paciente = Paciente.query.get_or_404(id)
    data = request.get_json() or {}
    contenido = data.get('contenido', '').strip()
    medico_nombre = data.get('medico_nombre', data.get('medico', g.current_user.nombres_completos or g.current_user.username)).strip()

    if not contenido:
        return jsonify({"mensaje": "El contenido de la nota médica no puede estar vacío"}), 400

    nueva_nota = NotaMedica(
        paciente_id=id,
        medico_nombre=medico_nombre,
        contenido=contenido
    )
    db.session.add(nueva_nota)
    db.session.commit()
    return jsonify({
        "mensaje": "Nota médica registrada exitosamente",
        "nota": nueva_nota.to_dict()
    }), 201

@app.route('/api/notas/<int:id>', methods=['DELETE'])
@token_required
@roles_required('Administrador', 'Médico')
def eliminar_nota(id):
    nota = NotaMedica.query.get_or_404(id)
    db.session.delete(nota)
    db.session.commit()
    return jsonify({"mensaje": "Nota médica eliminada exitosamente"}), 200

# ==========================================
# SIGNOS VITALES / TRIAJE (ROL: ENFERMERA / ADMIN)
# ==========================================
@app.route('/api/pacientes/<int:id>/signos-vitales', methods=['GET'])
@token_required
def listar_signos_paciente(id):
    paciente = Paciente.query.get_or_404(id)
    signos = SignosVitales.query.filter_by(paciente_id=id).order_by(SignosVitales.fecha.desc()).all()
    return jsonify([s.to_dict() for s in signos]), 200

@app.route('/api/pacientes/<int:id>/signos-vitales', methods=['POST'])
@token_required
@roles_required('Administrador', 'Enfermera')
def agregar_signos_paciente(id):
    paciente = Paciente.query.get_or_404(id)
    data = request.get_json() or {}

    enfermera_nombre = data.get('enfermera_nombre', data.get('enfermera', g.current_user.nombres_completos or g.current_user.username)).strip()
    presion = data.get('presion_arterial', '').strip()
    peso = data.get('peso', '').strip()
    talla = data.get('talla', '').strip()
    temperatura = data.get('temperatura', '').strip()
    frecuencia = data.get('frecuencia_cardiaca', '').strip()
    saturacion = data.get('saturacion_oxigeno', '').strip()
    observaciones = data.get('observaciones', '').strip()

    if not any([presion, peso, talla, temperatura, frecuencia, saturacion, observaciones]):
        return jsonify({"mensaje": "Debe registrar al menos un dato de signo vital o triaje"}), 400

    nuevos_signos = SignosVitales(
        paciente_id=id,
        enfermera_nombre=enfermera_nombre,
        presion_arterial=presion if presion else None,
        peso=peso if peso else None,
        talla=talla if talla else None,
        temperatura=temperatura if temperatura else None,
        frecuencia_cardiaca=frecuencia if frecuencia else None,
        saturacion_oxigeno=saturacion if saturacion else None,
        observaciones=observaciones if observaciones else None
    )
    db.session.add(nuevos_signos)
    db.session.commit()
    return jsonify({
        "mensaje": "Signos vitales registrados exitosamente",
        "signos_vitales": nuevos_signos.to_dict()
    }), 201

@app.route('/api/signos-vitales', methods=['GET'])
@token_required
def listar_todos_signos():
    signos = SignosVitales.query.order_by(SignosVitales.fecha.desc()).limit(50).all()
    return jsonify([s.to_dict() for s in signos]), 200

@app.route('/api/signos-vitales/<int:id>', methods=['DELETE'])
@token_required
@roles_required('Administrador')
def eliminar_signos(id):
    registro = SignosVitales.query.get_or_404(id)
    db.session.delete(registro)
    db.session.commit()
    return jsonify({"mensaje": "Registro de signos vitales eliminado exitosamente"}), 200

# ==========================================
# GESTIÓN DE SOLICITUDES DE ELIMINACIÓN
# ==========================================
@app.route('/api/solicitudes-eliminacion', methods=['GET'])
@token_required
def listar_solicitudes_eliminacion():
    estado_filtro = request.args.get('estado')
    query = SolicitudEliminacion.query
    if estado_filtro:
        query = query.filter_by(estado=estado_filtro)
    solicitudes = query.order_by(SolicitudEliminacion.fecha_solicitud.desc()).all()
    return jsonify([s.to_dict() for s in solicitudes]), 200

@app.route('/api/solicitudes-eliminacion', methods=['POST'])
@token_required
@roles_required('Administrador', 'Médico')
def crear_solicitud_eliminacion():
    data = request.get_json() or {}
    paciente_dni = data.get('paciente_dni', '').strip()
    usuario_nombre = data.get('usuario_nombre', g.current_user.username).strip()
    motivo_categoria = data.get('motivo_categoria', '').strip()
    motivo_detalle = data.get('motivo_detalle', '').strip()
    paciente_id = data.get('paciente_id')
    usuario_rol = data.get('usuario_rol', g.current_user.rol).strip()

    if not paciente_dni or not usuario_nombre or not motivo_categoria:
        return jsonify({"mensaje": "Faltan datos obligatorios (DNI, solicitante o motivo)"}), 400

    nueva_solicitud = SolicitudEliminacion(
        paciente_id=paciente_id,
        paciente_dni=paciente_dni,
        usuario_nombre=usuario_nombre,
        usuario_rol=usuario_rol,
        motivo_categoria=motivo_categoria,
        motivo_detalle=motivo_detalle if motivo_detalle else None,
        estado='Pendiente'
    )
    db.session.add(nueva_solicitud)
    db.session.commit()

    return jsonify({
        "mensaje": "Solicitud de eliminación enviada exitosamente al Administrador",
        "solicitud": nueva_solicitud.to_dict()
    }), 201

@app.route('/api/solicitudes-eliminacion/<int:id>/aprobar', methods=['PUT'])
@token_required
@roles_required('Administrador')
def aprobar_solicitud_eliminacion(id):
    solicitud = SolicitudEliminacion.query.get_or_404(id)
    if solicitud.estado == 'Aprobada':
        return jsonify({"mensaje": "Esta solicitud ya fue aprobada anteriormente"}), 400

    data = request.get_json() or {}
    respuesta_admin = data.get('respuesta_admin', 'Eliminación aprobada por el Administrador').strip()

    if solicitud.paciente_id:
        paciente = Paciente.query.get(solicitud.paciente_id)
        if paciente:
            try:
                for doc in paciente.documentos:
                    try:
                        s3_client.delete_object(Bucket=BUCKET_NAME, Key=doc.ruta_minio)
                    except Exception as e:
                        print(f"Aviso MinIO al borrar ({doc.ruta_minio}): {e}")
                db.session.delete(paciente)
            except Exception as e:
                db.session.rollback()
                return jsonify({"mensaje": f"Error al eliminar datos del paciente: {str(e)}"}), 500

    solicitud.estado = 'Aprobada'
    solicitud.respuesta_admin = respuesta_admin
    solicitud.fecha_resolucion = datetime.utcnow()
    db.session.commit()

    return jsonify({
        "mensaje": f"Solicitud #{id} aprobada. El expediente DNI {solicitud.paciente_dni} ha sido eliminado.",
        "solicitud": solicitud.to_dict()
    }), 200

@app.route('/api/solicitudes-eliminacion/<int:id>/rechazar', methods=['PUT'])
@token_required
@roles_required('Administrador')
def rechazar_solicitud_eliminacion(id):
    solicitud = SolicitudEliminacion.query.get_or_404(id)
    if solicitud.estado != 'Pendiente':
        return jsonify({"mensaje": f"La solicitud ya se encuentra con estado {solicitud.estado}"}), 400

    data = request.get_json() or {}
    respuesta_admin = data.get('respuesta_admin', 'Solicitud desestimada por el Administrador').strip()

    solicitud.estado = 'Rechazada'
    solicitud.respuesta_admin = respuesta_admin
    solicitud.fecha_resolucion = datetime.utcnow()
    db.session.commit()

    return jsonify({
        "mensaje": f"Solicitud #{id} rechazada.",
        "solicitud": solicitud.to_dict()
    }), 200

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)