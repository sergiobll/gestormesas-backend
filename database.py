import os
import sqlite3
from datetime import date, timedelta
from typing import Any, Optional, Sequence

try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
except ImportError:
    psycopg2 = None
    RealDictCursor = None

from security import hash_password

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SQLITE_PATH = os.path.join(BASE_DIR, "gestormesas_local.db")
SCHEMA_PG_PATH = os.path.join(BASE_DIR, "schema_postgres.sql")
SCHEMA_SQLITE_PATH = os.path.join(BASE_DIR, "schema_sqlite.sql")
MIGRATION_PG_PATH = os.path.join(BASE_DIR, "migracion_supabase_v3.sql")


class DBConnection:
    def __init__(self, raw_conn: Any, is_postgres: bool):
        self.raw = raw_conn
        self.is_postgres = is_postgres

    def _adapt_sql(self, sql: str) -> str:
        if self.is_postgres:
            return sql.replace("?", "%s")
        return sql

    def execute(self, sql: str, params: Sequence[Any] = ()):
        sql_adapted = self._adapt_sql(sql)
        if self.is_postgres:
            cur = self.raw.cursor(cursor_factory=RealDictCursor)
            cur.execute(sql_adapted, tuple(params))
            return cur
        cur = self.raw.cursor()
        cur.execute(sql_adapted, tuple(params))
        return cur

    def insert_returning_id(self, sql: str, params: Sequence[Any], pk_column: str) -> int:
        if self.is_postgres:
            sql_pg = self._adapt_sql(sql).rstrip().rstrip(";") + f" RETURNING {pk_column}"
            cur = self.raw.cursor(cursor_factory=RealDictCursor)
            cur.execute(sql_pg, tuple(params))
            row = cur.fetchone()
            return int(row[pk_column])
        cur = self.raw.cursor()
        cur.execute(sql, tuple(params))
        return int(cur.lastrowid)

    def lock_restaurant_tx(self, id_restaurante: int) -> None:
        if self.is_postgres:
            cur = self.raw.cursor()
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (int(id_restaurante),))

    def commit(self) -> None:
        self.raw.commit()

    def rollback(self) -> None:
        self.raw.rollback()

    def close(self) -> None:
        self.raw.close()


def get_database_url() -> str:
    url = os.getenv("DATABASE_URL", "").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


def get_connection(sqlite_path: Optional[str] = None) -> DBConnection:
    db_url = "" if sqlite_path else get_database_url()
    if db_url:
        if psycopg2 is None:
            raise RuntimeError("psycopg2-binary no instalado.")
        kwargs = {}
        if "sslmode=" not in db_url:
            kwargs["sslmode"] = "require"
        raw = psycopg2.connect(db_url, **kwargs)
        return DBConnection(raw, is_postgres=True)

    path = sqlite_path or DEFAULT_SQLITE_PATH
    raw = sqlite3.connect(path)
    raw.row_factory = sqlite3.Row
    raw.execute("PRAGMA foreign_keys = ON;")
    return DBConnection(raw, is_postgres=False)


def init_db(sqlite_path: Optional[str] = None, seed: bool = True) -> None:
    conn = get_connection(sqlite_path=sqlite_path)
    try:
        if conn.is_postgres:
            with open(SCHEMA_PG_PATH, "r", encoding="utf-8") as f:
                conn.raw.cursor().execute(f.read())
            # Aplicar migracion idempotente v2 -> v3 automaticamente al arrancar!
            if os.path.exists(MIGRATION_PG_PATH):
                with open(MIGRATION_PG_PATH, "r", encoding="utf-8") as fm:
                    conn.raw.cursor().execute(fm.read())
        else:
            with open(SCHEMA_SQLITE_PATH, "r", encoding="utf-8") as f:
                conn.raw.executescript(f.read())

        if seed:
            row = conn.execute("SELECT COUNT(*) AS total FROM restaurante").fetchone()
            if int(row["total"]) == 0:
                seed_demo_data(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def seed_demo_data(conn: DBConnection) -> None:
    hoy_str = date.today().strftime("%Y-%m-%d")
    manana_str = (date.today() + timedelta(days=1)).strftime("%Y-%m-%d")

    id_admin1 = conn.insert_returning_id(
        "INSERT INTO usuario (nombre, email, telefono, password_hash, rol) VALUES (?, ?, ?, ?, ?)",
        ("Encargada Mesón", "admin@meson.es", "600111222", hash_password("Meson1234!"), "ADMIN"),
        "id_usuario",
    )
    id_admin2 = conn.insert_returning_id(
        "INSERT INTO usuario (nombre, email, telefono, password_hash, rol) VALUES (?, ?, ?, ?, ?)",
        ("Carlos Parrilla", "admin@parrilla.es", "600333444", hash_password("Parrilla1234!"), "ADMIN"),
        "id_usuario",
    )
    id_cliente = conn.insert_returning_id(
        "INSERT INTO usuario (nombre, email, telefono, password_hash, rol) VALUES (?, ?, ?, ?, ?)",
        ("Sergio Cliente", "cliente@demo.es", "675753586", hash_password("Cliente1234!"), "CLIENTE"),
        "id_usuario",
    )

    id_r1 = conn.insert_returning_id(
        """INSERT INTO restaurante
        (id_propietario, nombre, categoria, direccion, precio_estimado, anuncio_especial, aviso_reserva,
         color_portada, max_comensales_cocina, minutos_lock_time, minutos_duracion_turno)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            id_admin1,
            "Mesón del Cerrato",
            "Asador · Cocina Tradicional",
            "Tariego de Cerrato, Palencia",
            "20-30 €",
            "Menú especial de Navidad disponible. Grupos grandes con asignación inteligente de sala.",
            "Según disponibilidad, tu mesa podría ubicarse en nuestra terraza (espacio cubierto y climatizado).",
            "#1E3A8A",
            32,
            60,
            105,
        ),
        "id_restaurante",
    )

    id_com_a = conn.insert_returning_id(
        """INSERT INTO comedor (id_restaurante, nombre, orden_prioridad, max_comensales_sala,
           permite_remontes, requiere_aviso, texto_aviso) VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (id_r1, "Comedor A", 1, 22, 1, 0, ""),
        "id_comedor",
    )
    id_com_b = conn.insert_returning_id(
        """INSERT INTO comedor (id_restaurante, nombre, orden_prioridad, max_comensales_sala,
           permite_remontes, requiere_aviso, texto_aviso) VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (id_r1, "Comedor B", 2, 24, 1, 0, ""),
        "id_comedor",
    )
    id_com_t = conn.insert_returning_id(
        """INSERT INTO comedor (id_restaurante, nombre, orden_prioridad, max_comensales_sala,
           permite_remontes, requiere_aviso, texto_aviso) VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            id_r1,
            "Terraza",
            3,
            16,
            1,
            1,
            "Tu mesa estará ubicada en nuestra terraza (espacio cubierto y climatizado).",
        ),
        "id_comedor",
    )

    ids_a = {}
    for cod, mini, base, maxi, carro, trona, mov, x, y in [
        ("1A", 2, 5, 6, 1, 1, 1, 0.22, 0.25),
        ("2A", 2, 4, 5, 0, 1, 0, 0.52, 0.25),
        ("3A", 3, 6, 7, 1, 1, 1, 0.80, 0.25),
        ("4A", 2, 4, 4, 0, 1, 0, 0.30, 0.65),
        ("5A", 2, 4, 5, 1, 1, 1, 0.70, 0.65),
    ]:
        ids_a[cod] = conn.insert_returning_id(
            """INSERT INTO mesa (id_comedor, codigo, capacidad_minima, capacidad_base, capacidad_maxima,
               admite_carro, admite_trona, admite_movilidad_reducida, bloqueada_algoritmo, pos_x, pos_y)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)""",
            (id_com_a, cod, mini, base, maxi, carro, trona, mov, x, y),
            "id_mesa",
        )

    ids_b = {}
    for cod, mini, base, maxi, carro, trona, mov, x, y in [
        ("6B", 2, 4, 5, 1, 1, 1, 0.22, 0.28),
        ("7B", 2, 4, 4, 0, 1, 1, 0.48, 0.28),
        ("5B", 2, 4, 4, 0, 1, 0, 0.22, 0.68),
        ("8B", 2, 4, 5, 1, 1, 1, 0.48, 0.68),
        ("1B", 2, 5, 6, 1, 1, 1, 0.80, 0.48),
    ]:
        ids_b[cod] = conn.insert_returning_id(
            """INSERT INTO mesa (id_comedor, codigo, capacidad_minima, capacidad_base, capacidad_maxima,
               admite_carro, admite_trona, admite_movilidad_reducida, bloqueada_algoritmo, pos_x, pos_y)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)""",
            (id_com_b, cod, mini, base, maxi, carro, trona, mov, x, y),
            "id_mesa",
        )

    for cod, mini, base, maxi, carro, trona, mov, x, y in [
        ("T1", 2, 4, 4, 1, 1, 1, 0.25, 0.35),
        ("T2", 2, 4, 5, 1, 1, 1, 0.72, 0.35),
        ("T3", 3, 6, 6, 1, 1, 1, 0.50, 0.70),
    ]:
        conn.insert_returning_id(
            """INSERT INTO mesa (id_comedor, codigo, capacidad_minima, capacidad_base, capacidad_maxima,
               admite_carro, admite_trona, admite_movilidad_reducida, bloqueada_algoritmo, pos_x, pos_y)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)""",
            (id_com_t, cod, mini, base, maxi, carro, trona, mov, x, y),
            "id_mesa",
        )

    c1 = conn.insert_returning_id(
        "INSERT INTO combinacion (id_comedor, nombre_combo, capacidad_minima, capacidad_resultante, orden_prioridad) VALUES (?, ?, ?, ?, ?)",
        (id_com_b, "67B", 6, 9, 1),
        "id_combinacion",
    )
    conn.execute("INSERT INTO combinacion_mesa (id_combinacion, id_mesa) VALUES (?, ?)", (c1, ids_b["6B"]))
    conn.execute("INSERT INTO combinacion_mesa (id_combinacion, id_mesa) VALUES (?, ?)", (c1, ids_b["7B"]))

    c2 = conn.insert_returning_id(
        "INSERT INTO combinacion (id_comedor, nombre_combo, capacidad_minima, capacidad_resultante, orden_prioridad) VALUES (?, ?, ?, ?, ?)",
        (id_com_b, "58B", 6, 8, 2),
        "id_combinacion",
    )
    conn.execute("INSERT INTO combinacion_mesa (id_combinacion, id_mesa) VALUES (?, ?)", (c2, ids_b["5B"]))
    conn.execute("INSERT INTO combinacion_mesa (id_combinacion, id_mesa) VALUES (?, ?)", (c2, ids_b["8B"]))

    c3 = conn.insert_returning_id(
        "INSERT INTO combinacion (id_comedor, nombre_combo, capacidad_minima, capacidad_resultante, orden_prioridad) VALUES (?, ?, ?, ?, ?)",
        (id_com_a, "13A", 8, 12, 1),
        "id_combinacion",
    )
    conn.execute("INSERT INTO combinacion_mesa (id_combinacion, id_mesa) VALUES (?, ?)", (c3, ids_a["1A"]))
    conn.execute("INSERT INTO combinacion_mesa (id_combinacion, id_mesa) VALUES (?, ?)", (c3, ids_a["3A"]))

    for fecha_demo in (hoy_str, manana_str):
        id_res1 = conn.insert_returning_id(
            """INSERT INTO reserva (id_restaurante, id_usuario, nombre_cliente, telefono_cliente,
               fecha, hora_inicio, num_comensales, necesita_carro, necesita_trona,
               necesita_movilidad_reducida, fijada_manualmente, notas)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (id_r1, id_cliente, "Carlos Martínez", "612 345 678", fecha_demo, "13:30", 5, 1, 0, 0, 0, "Alergia a frutos secos"),
            "id_reserva",
        )
        conn.execute("INSERT INTO reserva_mesa (id_reserva, id_mesa) VALUES (?, ?)", (id_res1, ids_a["1A"]))

        id_res2 = conn.insert_returning_id(
            """INSERT INTO reserva (id_restaurante, id_usuario, nombre_cliente, telefono_cliente,
               fecha, hora_inicio, num_comensales, necesita_carro, necesita_trona,
               necesita_movilidad_reducida, fijada_manualmente, notas)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (id_r1, None, "Laura Gómez", "655 112 233", fecha_demo, "14:00", 4, 0, 1, 0, 1, "Mesa fijada por encargada"),
            "id_reserva",
        )
        conn.execute("INSERT INTO reserva_mesa (id_reserva, id_mesa) VALUES (?, ?)", (id_res2, ids_a["2A"]))

    conn.execute(
        "INSERT INTO resena (id_restaurante, id_usuario, puntuacion, rango_precio, comentario, fecha) VALUES (?, ?, ?, ?, ?, ?)",
        (id_r1, id_cliente, 5.0, "20-30 €", "Lechazo espectacular y mesa amplia para el carrito.", hoy_str),
    )
    conn.execute(
        "INSERT INTO resena (id_restaurante, id_usuario, puntuacion, rango_precio, comentario, fecha) VALUES (?, ?, ?, ?, ?, ?)",
        (id_r1, id_cliente, 4.6, "20-30 €", "Muy buena organización incluso estando lleno un domingo.", hoy_str),
    )

    id_r2 = conn.insert_returning_id(
        """INSERT INTO restaurante
        (id_propietario, nombre, categoria, direccion, precio_estimado, anuncio_especial, aviso_reserva,
         color_portada, max_comensales_cocina, minutos_lock_time, minutos_duracion_turno)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            id_admin2,
            "La Parrilla de Castilla",
            "Brasería · Carnes a la brasa",
            "Centro, Valladolid",
            "30-40 €",
            "",
            "",
            "#0F172A",
            28,
            45,
            90,
        ),
        "id_restaurante",
    )
    id_com_r2 = conn.insert_returning_id(
        """INSERT INTO comedor (id_restaurante, nombre, orden_prioridad, max_comensales_sala,
           permite_remontes, requiere_aviso, texto_aviso) VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (id_r2, "Salón Principal", 1, 24, 1, 0, ""),
        "id_comedor",
    )
    for cod, mini, base, maxi, x, y in [("1S", 2, 4, 4, 0.25, 0.35), ("2S", 2, 4, 5, 0.55, 0.35), ("3S", 3, 6, 8, 0.40, 0.70)]:
        conn.insert_returning_id(
            """INSERT INTO mesa (id_comedor, codigo, capacidad_minima, capacidad_base, capacidad_maxima,
               admite_carro, admite_trona, admite_movilidad_reducida, bloqueada_algoritmo, pos_x, pos_y)
               VALUES (?, ?, ?, ?, ?, 1, 1, 1, 0, ?, ?)""",
            (id_com_r2, cod, mini, base, maxi, x, y),
            "id_mesa",
        )
    conn.execute(
        "INSERT INTO resena (id_restaurante, id_usuario, puntuacion, rango_precio, comentario, fecha) VALUES (?, ?, ?, ?, ?, ?)",
        (id_r2, id_cliente, 4.7, "30-40 €", "Punto de la carne perfecto y servicio rapidísimo.", hoy_str),
    )
