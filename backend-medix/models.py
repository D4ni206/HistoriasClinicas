from datetime import datetime
from extensions import db

class Paciente(db.Model):
    __tablename__ = 'paciente'
    id = db.Column(db.Integer, primary_key=True)
    dni = db.Column(db.String(20), unique=True, nullable=False)
    nombre = db.Column(db.String(150), nullable=True)
    alergias = db.Column(db.String(255), nullable=True)
    documentos = db.relationship('Documento_Escaneado', backref='paciente', cascade='all, delete-orphan', lazy=True)
    notas_medicas = db.relationship('NotaMedica', backref='paciente', cascade='all, delete-orphan', lazy=True, order_by='desc(NotaMedica.fecha)')
    signos_vitales = db.relationship('SignosVitales', backref='paciente', cascade='all, delete-orphan', lazy=True, order_by='desc(SignosVitales.fecha)')

    def to_dict(self, include_documentos=False, include_detalles=True):
        data = {
            'id': self.id,
            'dni': self.dni,
            'nombre': self.nombre or '',
            'alergias': self.alergias or '',
            'total_documentos': len(self.documentos) if self.documentos else 0,
            'total_notas': len(self.notas_medicas) if self.notas_medicas else 0,
            'total_signos': len(self.signos_vitales) if self.signos_vitales else 0
        }
        if include_documentos:
            data['documentos'] = [d.to_dict() for d in self.documentos]
        if include_detalles:
            data['notas_medicas'] = [n.to_dict() for n in self.notas_medicas] if self.notas_medicas else []
            data['signos_vitales'] = [s.to_dict() for s in self.signos_vitales] if self.signos_vitales else []
        return data

class Medico(db.Model):
    __tablename__ = 'medico'
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(100), nullable=False)

class Estado_Paciente(db.Model):
    __tablename__ = 'estado_paciente'
    id = db.Column(db.Integer, primary_key=True)
    nombre_estado = db.Column(db.String(50), unique=True, nullable=False) # Ej: 'Activo', 'Fallecido', 'Inactivo'

class Especialidad(db.Model):
    __tablename__ = 'especialidad'
    id = db.Column(db.Integer, primary_key=True)
    nombre_especialidad = db.Column(db.String(100), unique=True, nullable=False)

class Enfermedad_CIE(db.Model):
    __tablename__ = 'enfermedad_cie'
    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(20), unique=True, nullable=False) # Ej: 'E11' para Diabetes
    descripcion = db.Column(db.String(255), nullable=False)

class Usuario(db.Model):
    __tablename__ = 'usuario'
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    rol = db.Column(db.String(50), nullable=False) # Ej: 'Administrador', 'Médico', 'Pediatra'
    telefono = db.Column(db.String(30), nullable=True)
    correo = db.Column(db.String(120), nullable=True)
    nombres_completos = db.Column(db.String(150), nullable=True)

    def to_dict(self):
        return {
            'id': self.id,
            'username': self.username,
            'rol': self.rol,
            'telefono': self.telefono or '',
            'correo': self.correo or '',
            'nombres_completos': self.nombres_completos or ''
        }

class Documento_Escaneado(db.Model):
    __tablename__ = 'documento_escaneado'
    id = db.Column(db.Integer, primary_key=True)
    ruta_minio = db.Column(db.String(255), nullable=False)
    nombre_original = db.Column(db.String(255), nullable=True)
    fecha_subida = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Llaves foráneas que conectan este documento con el resto del sistema
    paciente_id = db.Column(db.Integer, db.ForeignKey('paciente.id'), nullable=False)
    medico_id = db.Column(db.Integer, db.ForeignKey('medico.id'), nullable=True)
    especialidad_id = db.Column(db.Integer, db.ForeignKey('especialidad.id'), nullable=True)
    enfermedad_id = db.Column(db.Integer, db.ForeignKey('enfermedad_cie.id'), nullable=True)

    def to_dict(self):
        nombre_minio = self.ruta_minio.split('/')[-1] if '/' in self.ruta_minio else self.ruta_minio
        return {
            'id': self.id,
            'ruta_minio': self.ruta_minio,
            'nombre_original': self.nombre_original or nombre_minio,
            'nombre_archivo': self.nombre_original if self.nombre_original else nombre_minio,
            'fecha_subida': self.fecha_subida.strftime('%Y-%m-%d %H:%M:%S') if self.fecha_subida else None,
            'paciente_id': self.paciente_id,
            'paciente_dni': self.paciente.dni if self.paciente else None,
            'paciente_nombre': self.paciente.nombre if self.paciente and self.paciente.nombre else None,
            'medico_id': self.medico_id,
            'especialidad_id': self.especialidad_id,
            'enfermedad_id': self.enfermedad_id
        }

class Auditoria(db.Model):
    __tablename__ = 'auditoria'
    id = db.Column(db.Integer, primary_key=True)
    accion = db.Column(db.String(255), nullable=False) # Ej: 'Subida de documento', 'Lectura de PDF'
    fecha_hora = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Llaves foráneas para saber quién hizo qué
    usuario_id = db.Column(db.Integer, db.ForeignKey('usuario.id'), nullable=False)
    documento_id = db.Column(db.Integer, db.ForeignKey('documento_escaneado.id'), nullable=True)

class AuditoriaRegistro(db.Model):
    """Bitácora de qué usuario registró cada paciente / documento y en qué fecha y hora."""
    __tablename__ = 'auditoria_registro'
    id = db.Column(db.Integer, primary_key=True)
    fecha_hora = db.Column(db.DateTime, default=datetime.now, nullable=False)
    accion = db.Column(db.String(80), nullable=False)  # 'Registro de paciente' | 'Anexo de documento'
    usuario_id = db.Column(db.Integer, nullable=True)
    usuario_username = db.Column(db.String(50), nullable=True)
    usuario_nombre = db.Column(db.String(150), nullable=True)
    usuario_rol = db.Column(db.String(50), nullable=True)
    paciente_id = db.Column(db.Integer, nullable=True)
    paciente_dni = db.Column(db.String(20), nullable=True)
    paciente_nombre = db.Column(db.String(150), nullable=True)
    detalle = db.Column(db.String(255), nullable=True)

    def to_dict(self):
        return {
            'id': self.id,
            'fecha': self.fecha_hora.strftime('%Y-%m-%d') if self.fecha_hora else None,
            'hora': self.fecha_hora.strftime('%H:%M:%S') if self.fecha_hora else None,
            'fecha_hora': self.fecha_hora.strftime('%Y-%m-%d %H:%M:%S') if self.fecha_hora else None,
            'accion': self.accion,
            'usuario_id': self.usuario_id,
            'usuario_username': self.usuario_username or '',
            'usuario_nombre': self.usuario_nombre or '',
            'usuario_rol': self.usuario_rol or '',
            'paciente_id': self.paciente_id,
            'paciente_dni': self.paciente_dni or '',
            'paciente_nombre': self.paciente_nombre or '',
            'detalle': self.detalle or ''
        }

class NotaMedica(db.Model):
    __tablename__ = 'nota_medica'
    id = db.Column(db.Integer, primary_key=True)
    paciente_id = db.Column(db.Integer, db.ForeignKey('paciente.id'), nullable=False)
    medico_nombre = db.Column(db.String(100), nullable=False)
    contenido = db.Column(db.Text, nullable=False)
    fecha = db.Column(db.DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            'id': self.id,
            'paciente_id': self.paciente_id,
            'paciente_dni': self.paciente.dni if self.paciente else None,
            'medico_nombre': self.medico_nombre,
            'contenido': self.contenido,
            'fecha': self.fecha.strftime('%Y-%m-%d %H:%M:%S') if self.fecha else None
        }

class SignosVitales(db.Model):
    __tablename__ = 'signos_vitales'
    id = db.Column(db.Integer, primary_key=True)
    paciente_id = db.Column(db.Integer, db.ForeignKey('paciente.id'), nullable=False)
    enfermera_nombre = db.Column(db.String(100), nullable=False)
    presion_arterial = db.Column(db.String(50), nullable=True)     # Ej: '120/80 mmHg'
    peso = db.Column(db.String(50), nullable=True)                 # Ej: '70.5 kg'
    talla = db.Column(db.String(50), nullable=True)                # Ej: '165 cm'
    temperatura = db.Column(db.String(50), nullable=True)          # Ej: '36.8 °C'
    frecuencia_cardiaca = db.Column(db.String(50), nullable=True)  # Ej: '72 lpm'
    saturacion_oxigeno = db.Column(db.String(50), nullable=True)   # Ej: '98 %'
    observaciones = db.Column(db.Text, nullable=True)
    fecha = db.Column(db.DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            'id': self.id,
            'paciente_id': self.paciente_id,
            'paciente_dni': self.paciente.dni if self.paciente else None,
            'enfermera_nombre': self.enfermera_nombre,
            'presion_arterial': self.presion_arterial,
            'peso': self.peso,
            'talla': self.talla,
            'temperatura': self.temperatura,
            'frecuencia_cardiaca': self.frecuencia_cardiaca,
            'saturacion_oxigeno': self.saturacion_oxigeno,
            'observaciones': self.observaciones,
            'fecha': self.fecha.strftime('%Y-%m-%d %H:%M:%S') if self.fecha else None
        }

class SolicitudEliminacion(db.Model):
    __tablename__ = 'solicitud_eliminacion'
    id = db.Column(db.Integer, primary_key=True)
    paciente_id = db.Column(db.Integer, nullable=True) # ID original del paciente
    paciente_dni = db.Column(db.String(20), nullable=False) # DNI del paciente
    usuario_nombre = db.Column(db.String(100), nullable=False) # Nombre de quien lo envía
    usuario_rol = db.Column(db.String(50), nullable=True) # Rol del remitente
    motivo_categoria = db.Column(db.String(120), nullable=False) # Alternativa seleccionada
    motivo_detalle = db.Column(db.Text, nullable=True) # Detalle o motivo escrito
    fecha_solicitud = db.Column(db.DateTime, default=datetime.utcnow) # Hora y fecha de envío
    estado = db.Column(db.String(20), default='Pendiente') # 'Pendiente', 'Aprobada', 'Rechazada'
    respuesta_admin = db.Column(db.Text, nullable=True)
    fecha_resolucion = db.Column(db.DateTime, nullable=True)

    def to_dict(self):
        return {
            'id': self.id,
            'paciente_id': self.paciente_id,
            'paciente_dni': self.paciente_dni,
            'usuario_nombre': self.usuario_nombre,
            'usuario_rol': self.usuario_rol or 'Médico',
            'motivo_categoria': self.motivo_categoria,
            'motivo_detalle': self.motivo_detalle or '',
            'motivo_completo': f"{self.motivo_categoria}: {self.motivo_detalle}" if self.motivo_detalle else self.motivo_categoria,
            'fecha_solicitud': self.fecha_solicitud.strftime('%Y-%m-%d %H:%M:%S') if self.fecha_solicitud else None,
            'hora_solicitud': self.fecha_solicitud.strftime('%H:%M:%S') if self.fecha_solicitud else None,
            'estado': self.estado,
            'respuesta_admin': self.respuesta_admin,
            'fecha_resolucion': self.fecha_resolucion.strftime('%Y-%m-%d %H:%M:%S') if self.fecha_resolucion else None
        }