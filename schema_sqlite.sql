PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS usuario (
    id_usuario INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre TEXT NOT NULL,
    email TEXT NOT NULL,
    telefono TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    rol TEXT NOT NULL CHECK (rol IN ('ADMIN', 'CLIENTE')),
    UNIQUE (email, rol)
);

CREATE TABLE IF NOT EXISTS restaurante (
    id_restaurante INTEGER PRIMARY KEY AUTOINCREMENT,
    id_propietario INTEGER NOT NULL,
    nombre TEXT NOT NULL,
    categoria TEXT NOT NULL DEFAULT '',
    direccion TEXT NOT NULL,
    precio_estimado TEXT NOT NULL DEFAULT '',
    anuncio_especial TEXT DEFAULT '',
    aviso_reserva TEXT DEFAULT '',
    color_portada TEXT DEFAULT '#1E3A8A',
    max_comensales_cocina INTEGER NOT NULL DEFAULT 30,
    minutos_lock_time INTEGER NOT NULL DEFAULT 60,
    minutos_duracion_turno INTEGER NOT NULL DEFAULT 105,
    FOREIGN KEY (id_propietario) REFERENCES usuario(id_usuario) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS restaurante_media (
    id_media INTEGER PRIMARY KEY AUTOINCREMENT,
    id_restaurante INTEGER NOT NULL,
    tipo TEXT NOT NULL CHECK (tipo IN ('FOTO', 'CARTA')),
    imagen_base64 TEXT NOT NULL,
    orden INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (id_restaurante) REFERENCES restaurante(id_restaurante) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS resena (
    id_resena INTEGER PRIMARY KEY AUTOINCREMENT,
    id_restaurante INTEGER NOT NULL,
    id_usuario INTEGER NOT NULL,
    puntuacion REAL NOT NULL CHECK (puntuacion >= 1.0 AND puntuacion <= 5.0),
    rango_precio TEXT DEFAULT '',
    comentario TEXT NOT NULL,
    fecha TEXT NOT NULL,
    FOREIGN KEY (id_restaurante) REFERENCES restaurante(id_restaurante) ON DELETE CASCADE,
    FOREIGN KEY (id_usuario) REFERENCES usuario(id_usuario) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS comedor (
    id_comedor INTEGER PRIMARY KEY AUTOINCREMENT,
    id_restaurante INTEGER NOT NULL,
    nombre TEXT NOT NULL,
    orden_prioridad INTEGER NOT NULL DEFAULT 1,
    max_comensales_sala INTEGER NOT NULL DEFAULT 25,
    permite_remontes INTEGER NOT NULL DEFAULT 1,
    requiere_aviso INTEGER NOT NULL DEFAULT 0,
    texto_aviso TEXT DEFAULT '',
    FOREIGN KEY (id_restaurante) REFERENCES restaurante(id_restaurante) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS mesa (
    id_mesa INTEGER PRIMARY KEY AUTOINCREMENT,
    id_comedor INTEGER NOT NULL,
    codigo TEXT NOT NULL,
    capacidad_minima INTEGER NOT NULL DEFAULT 0,
    capacidad_base INTEGER NOT NULL DEFAULT 0,
    capacidad_maxima INTEGER NOT NULL DEFAULT 0,
    admite_carro INTEGER NOT NULL DEFAULT 0,
    admite_trona INTEGER NOT NULL DEFAULT 1,
    admite_movilidad_reducida INTEGER NOT NULL DEFAULT 1,
    bloqueada_algoritmo INTEGER NOT NULL DEFAULT 0,
    pos_x REAL NOT NULL DEFAULT 0.5,
    pos_y REAL NOT NULL DEFAULT 0.5,
    FOREIGN KEY (id_comedor) REFERENCES comedor(id_comedor) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS combinacion (
    id_combinacion INTEGER PRIMARY KEY AUTOINCREMENT,
    id_comedor INTEGER NOT NULL,
    nombre_combo TEXT NOT NULL,
    capacidad_minima INTEGER NOT NULL DEFAULT 2,
    capacidad_resultante INTEGER NOT NULL,
    orden_prioridad INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (id_comedor) REFERENCES comedor(id_comedor) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS combinacion_mesa (
    id_combinacion INTEGER NOT NULL,
    id_mesa INTEGER NOT NULL,
    PRIMARY KEY (id_combinacion, id_mesa),
    FOREIGN KEY (id_combinacion) REFERENCES combinacion(id_combinacion) ON DELETE CASCADE,
    FOREIGN KEY (id_mesa) REFERENCES mesa(id_mesa) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS reserva (
    id_reserva INTEGER PRIMARY KEY AUTOINCREMENT,
    id_restaurante INTEGER NOT NULL,
    id_usuario INTEGER,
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
    estado TEXT NOT NULL DEFAULT 'CONFIRMADA',
    FOREIGN KEY (id_restaurante) REFERENCES restaurante(id_restaurante) ON DELETE CASCADE,
    FOREIGN KEY (id_usuario) REFERENCES usuario(id_usuario) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS reserva_mesa (
    id_reserva INTEGER NOT NULL,
    id_mesa INTEGER NOT NULL,
    PRIMARY KEY (id_reserva, id_mesa),
    FOREIGN KEY (id_reserva) REFERENCES reserva(id_reserva) ON DELETE CASCADE,
    FOREIGN KEY (id_mesa) REFERENCES mesa(id_mesa) ON DELETE CASCADE
);
