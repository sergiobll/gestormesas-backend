-- =====================================================================
-- ESQUEMA POSTGRESQL v3 PARA SUPABASE — GESTORMESAS (10 TABLAS + RLS)
-- =====================================================================

CREATE TABLE IF NOT EXISTS usuario (
    id_usuario SERIAL PRIMARY KEY,
    nombre TEXT NOT NULL,
    email TEXT NOT NULL,
    telefono TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    rol TEXT NOT NULL CHECK (rol IN ('ADMIN', 'CLIENTE')),
    CONSTRAINT usuario_email_rol_key UNIQUE (email, rol)
);

CREATE TABLE IF NOT EXISTS restaurante (
    id_restaurante SERIAL PRIMARY KEY,
    id_propietario INTEGER NOT NULL REFERENCES usuario(id_usuario) ON DELETE CASCADE,
    nombre TEXT NOT NULL,
    categoria TEXT NOT NULL DEFAULT '',
    direccion TEXT NOT NULL,
    precio_estimado TEXT NOT NULL DEFAULT '',
    anuncio_especial TEXT DEFAULT '',
    aviso_reserva TEXT DEFAULT '',
    color_portada TEXT DEFAULT '#1E3A8A',
    max_comensales_cocina INTEGER NOT NULL DEFAULT 30,
    minutos_lock_time INTEGER NOT NULL DEFAULT 60,
    minutos_duracion_turno INTEGER NOT NULL DEFAULT 105
);

CREATE TABLE IF NOT EXISTS restaurante_media (
    id_media SERIAL PRIMARY KEY,
    id_restaurante INTEGER NOT NULL REFERENCES restaurante(id_restaurante) ON DELETE CASCADE,
    tipo TEXT NOT NULL CHECK (tipo IN ('FOTO', 'CARTA')),
    imagen_base64 TEXT NOT NULL,
    orden INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS resena (
    id_resena SERIAL PRIMARY KEY,
    id_restaurante INTEGER NOT NULL REFERENCES restaurante(id_restaurante) ON DELETE CASCADE,
    id_usuario INTEGER NOT NULL REFERENCES usuario(id_usuario) ON DELETE CASCADE,
    puntuacion DOUBLE PRECISION NOT NULL CHECK (puntuacion >= 1.0 AND puntuacion <= 5.0),
    rango_precio TEXT DEFAULT '',
    comentario TEXT NOT NULL,
    fecha TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS comedor (
    id_comedor SERIAL PRIMARY KEY,
    id_restaurante INTEGER NOT NULL REFERENCES restaurante(id_restaurante) ON DELETE CASCADE,
    nombre TEXT NOT NULL,
    orden_prioridad INTEGER NOT NULL DEFAULT 1,
    max_comensales_sala INTEGER NOT NULL DEFAULT 25,
    permite_remontes INTEGER NOT NULL DEFAULT 1,
    requiere_aviso INTEGER NOT NULL DEFAULT 0,
    texto_aviso TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS mesa (
    id_mesa SERIAL PRIMARY KEY,
    id_comedor INTEGER NOT NULL REFERENCES comedor(id_comedor) ON DELETE CASCADE,
    codigo TEXT NOT NULL,
    capacidad_minima INTEGER NOT NULL DEFAULT 0,
    capacidad_base INTEGER NOT NULL DEFAULT 0,
    capacidad_maxima INTEGER NOT NULL DEFAULT 0,
    admite_carro INTEGER NOT NULL DEFAULT 0,
    admite_trona INTEGER NOT NULL DEFAULT 1,
    admite_movilidad_reducida INTEGER NOT NULL DEFAULT 1,
    bloqueada_algoritmo INTEGER NOT NULL DEFAULT 0,
    pos_x DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    pos_y DOUBLE PRECISION NOT NULL DEFAULT 0.5
);

CREATE TABLE IF NOT EXISTS combinacion (
    id_combinacion SERIAL PRIMARY KEY,
    id_comedor INTEGER NOT NULL REFERENCES comedor(id_comedor) ON DELETE CASCADE,
    nombre_combo TEXT NOT NULL,
    capacidad_minima INTEGER NOT NULL DEFAULT 2,
    capacidad_resultante INTEGER NOT NULL,
    orden_prioridad INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS combinacion_mesa (
    id_combinacion INTEGER NOT NULL REFERENCES combinacion(id_combinacion) ON DELETE CASCADE,
    id_mesa INTEGER NOT NULL REFERENCES mesa(id_mesa) ON DELETE CASCADE,
    PRIMARY KEY (id_combinacion, id_mesa)
);

CREATE TABLE IF NOT EXISTS reserva (
    id_reserva SERIAL PRIMARY KEY,
    id_restaurante INTEGER NOT NULL REFERENCES restaurante(id_restaurante) ON DELETE CASCADE,
    id_usuario INTEGER REFERENCES usuario(id_usuario) ON DELETE SET NULL,
    nombre_cliente TEXT NOT NULL,
    telefono_cliente TEXT NOT NULL,
    fecha TEXT NOT NULL,
    hora_inicio TEXT NOT NULL,
    num_comensales INTEGER NOT NULL,
    necesita_carro INTEGER NOT NULL DEFAULT 0,
    necesita_trona INTEGER NOT NULL DEFAULT 0,
    necesita_movilidad_reducida INTEGER NOT NULL DEFAULT 0,
    fijada_manualmente INTEGER NOT NULL DEFAULT 0,
    aforo_forzado INTEGER NOT NULL DEFAULT 0,
    notas TEXT DEFAULT '',
    estado TEXT NOT NULL DEFAULT 'CONFIRMADA'
);

CREATE TABLE IF NOT EXISTS reserva_mesa (
    id_reserva INTEGER NOT NULL REFERENCES reserva(id_reserva) ON DELETE CASCADE,
    id_mesa INTEGER NOT NULL REFERENCES mesa(id_mesa) ON DELETE CASCADE,
    PRIMARY KEY (id_reserva, id_mesa)
);

CREATE INDEX IF NOT EXISTS idx_reserva_rest_fecha ON reserva(id_restaurante, fecha);
CREATE INDEX IF NOT EXISTS idx_mesa_comedor ON mesa(id_comedor);
CREATE INDEX IF NOT EXISTS idx_comedor_rest ON comedor(id_restaurante);
CREATE INDEX IF NOT EXISTS idx_media_rest_tipo ON restaurante_media(id_restaurante, tipo);

ALTER TABLE usuario ENABLE ROW LEVEL SECURITY;
ALTER TABLE restaurante ENABLE ROW LEVEL SECURITY;
ALTER TABLE restaurante_media ENABLE ROW LEVEL SECURITY;
ALTER TABLE resena ENABLE ROW LEVEL SECURITY;
ALTER TABLE comedor ENABLE ROW LEVEL SECURITY;
ALTER TABLE mesa ENABLE ROW LEVEL SECURITY;
ALTER TABLE combinacion ENABLE ROW LEVEL SECURITY;
ALTER TABLE combinacion_mesa ENABLE ROW LEVEL SECURITY;
ALTER TABLE reserva ENABLE ROW LEVEL SECURITY;
ALTER TABLE reserva_mesa ENABLE ROW LEVEL SECURITY;
