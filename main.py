import os
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import date
from typing import Dict, List, Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, field_validator
import uvicorn

load_dotenv()

from database import get_connection, get_database_url, init_db
from security import create_access_token, decode_access_token, hash_password, verify_password
from algoritmo import asignar_reserva, consultar_disponibilidad, horas_solapan

ENVIRONMENT = os.getenv("ENVIRONMENT", "development").lower()
IS_PROD = ENVIRONMENT == "production"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="API GestorMesas Cloud",
    version="2.0.0",
    lifespan=lifespan,
    docs_url=None if IS_PROD else "/docs",
    redoc_url=None,
    openapi_url=None if IS_PROD else "/openapi.json",
)

allowed_origins_env = os.getenv("ALLOWED_ORIGINS", "*").strip()
origins = ["*"] if allowed_origins_env == "*" else [o.strip() for o in allowed_origins_env.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

# ----------------- RATE LIMITING BASICO EN MEMORIA -----------------
_rate_buckets: Dict[str, List[float]] = defaultdict(list)


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    client_ip = request.client.host if request.client else "unknown"
    path = request.url.path
    is_auth = path.startswith("/auth/login") or path.startswith("/auth/register")
    limit = 15 if is_auth else 100
    window = 60.0
    key = f"{client_ip}:{'auth' if is_auth else 'gen'}"
    now = time.time()

    timestamps = [t for t in _rate_buckets[key] if now - t < window]
    if len(timestamps) >= limit:
        return JSONResponse(
            status_code=429,
            content={"detail": "Demasiadas peticiones. Espera un minuto e intentalo de nuevo."},
        )
    timestamps.append(now)
    _rate_buckets[key] = timestamps
    return await call_next(request)


# ----------------- DEPENDENCIAS DE SEGURIDAD JWT -----------------
bearer_scheme = HTTPBearer(auto_error=False)


class CurrentUser(BaseModel):
    id_usuario: int
    rol: str
    id_restaurante: Optional[int] = None


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> CurrentUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token de autenticacion requerido.",
        )
    try:
        payload = decode_access_token(credentials.credentials)
        return CurrentUser(
            id_usuario=int(payload["sub"]),
            rol=str(payload["rol"]).upper(),
            id_restaurante=payload.get("id_restaurante"),
        )
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token invalido o caducado. Vuelve a iniciar sesion.",
        )


def assert_restaurant_owner(conn, id_restaurante: int, user: CurrentUser) -> None:
    if user.rol != "ADMIN":
        raise HTTPException(status_code=403, detail="Solo administradores pueden realizar esta accion.")
    rest = conn.execute(
        "SELECT id_propietario FROM restaurante WHERE id_restaurante = ?",
        (id_restaurante,),
    ).fetchone()
    if not rest:
        raise HTTPException(status_code=404, detail="Restaurante no encontrado.")
    if int(rest["id_propietario"]) != user.id_usuario:
        raise HTTPException(status_code=403, detail="No tienes permiso sobre este restaurante.")


def assert_comedor_owner(conn, id_comedor: int, user: CurrentUser) -> int:
    row = conn.execute(
        """
        SELECT c.id_restaurante, r.id_propietario
        FROM comedor c
        JOIN restaurante r ON c.id_restaurante = r.id_restaurante
        WHERE c.id_comedor = ?
        """,
        (id_comedor,),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Comedor no encontrado.")
    if user.rol != "ADMIN" or int(row["id_propietario"]) != user.id_usuario:
        raise HTTPException(status_code=403, detail="No tienes permiso sobre este comedor.")
    return int(row["id_restaurante"])


# ----------------- MODELOS PYDANTIC VALIDADOS -----------------

class RegisterRequest(BaseModel):
    nombre: str = Field(..., min_length=2, max_length=100)
    email: str = Field(..., min_length=5, max_length=150)
    telefono: str = Field(..., min_length=6, max_length=25)
    password: str = Field(..., min_length=6, max_length=128)
    rol: str = Field(default="CLIENTE")
    nombre_restaurante: Optional[str] = Field(default=None, max_length=120)
    direccion_restaurante: Optional[str] = Field(default=None, max_length=200)
    categoria: Optional[str] = Field(default="Restaurante", max_length=80)

    @field_validator("email")
    @classmethod
    def check_email(cls, v: str) -> str:
        v = v.strip().lower()
        if "@" not in v or "." not in v.split("@")[-1]:
            raise ValueError("Correo electronico no valido")
        return v

    @field_validator("rol")
    @classmethod
    def check_rol(cls, v: str) -> str:
        v = v.strip().upper()
        if v not in ("ADMIN", "CLIENTE"):
            raise ValueError("Rol debe ser ADMIN o CLIENTE")
        return v


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=150)
    password: str = Field(..., min_length=1, max_length=128)


class EscaparateUpdate(BaseModel):
    nombre: str = Field(..., min_length=2, max_length=120)
    direccion: str = Field(..., min_length=2, max_length=200)
    categoria: Optional[str] = Field(default=None, max_length=80)
    precio_estimado: Optional[str] = Field(default=None, max_length=60)
    anuncio_especial: str = Field(default="", max_length=400)


class ComedorCreate(BaseModel):
    nombre: str = Field(..., min_length=2, max_length=80)
    orden_prioridad: int = Field(default=1, ge=1, le=20)
    max_comensales_sala: int = Field(default=25, ge=2, le=300)
    permite_remontes: bool = True
    requiere_aviso: bool = False
    texto_aviso: str = Field(default="", max_length=250)
    num_mesas_iniciales: int = Field(default=3, ge=1, le=20)


class MesaCreate(BaseModel):
    codigo: str = Field(..., min_length=1, max_length=20)
    capacidad_base: int = Field(..., ge=1, le=30)
    capacidad_maxima: int = Field(..., ge=1, le=40)
    admite_carro: bool = False
    admite_trona: bool = True
    pos_x: float = Field(default=0.5, ge=0.05, le=0.95)
    pos_y: float = Field(default=0.5, ge=0.05, le=0.95)


class CombinacionCreate(BaseModel):
    nombre_combo: str = Field(..., min_length=2, max_length=80)
    capacidad_resultante: int = Field(..., ge=2, le=60)
    orden_prioridad: int = Field(default=1, ge=1, le=50)
    ids_mesas: List[int] = Field(..., min_length=2)


class ReservaCreate(BaseModel):
    id_restaurante: int = Field(..., ge=1)
    id_usuario: Optional[int] = None
    nombre_cliente: str = Field(..., min_length=2, max_length=100)
    telefono_cliente: str = Field(..., min_length=3, max_length=25)
    fecha: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    hora_inicio: str = Field(..., pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    num_comensales: int = Field(..., ge=1, le=50)
    necesita_carro: bool = False
    necesita_trona: bool = False
    fijada_manualmente: bool = False
    notas: str = Field(default="", max_length=300)


class ReasignacionManualRequest(BaseModel):
    id_mesa_destino: int = Field(..., ge=1)
    forzar_aforo: bool = False


class ResenaCreate(BaseModel):
    puntuacion: float = Field(..., ge=1.0, le=5.0)
    comentario: str = Field(..., min_length=2, max_length=500)
    fecha: Optional[str] = None


# ----------------- HEALTH CHECK -----------------

@app.get("/health")
def health():
    motor = "postgresql" if get_database_url() else "sqlite"
    return {"status": "ok", "environment": ENVIRONMENT, "database": motor}


# ----------------- ENDPOINTS AUTH -----------------

@app.post("/auth/register")
def register(req: RegisterRequest):
    conn = get_connection()
    try:
        existe = conn.execute(
            "SELECT id_usuario FROM usuario WHERE email = ?", (req.email,)
        ).fetchone()
        if existe:
            raise HTTPException(status_code=400, detail="Ese correo electronico ya esta registrado.")

        id_usuario = conn.insert_returning_id(
            "INSERT INTO usuario (nombre, email, telefono, password_hash, rol) VALUES (?, ?, ?, ?, ?)",
            (req.nombre.strip(), req.email, req.telefono.strip(), hash_password(req.password), req.rol),
            "id_usuario",
        )
        id_restaurante = None

        if req.rol == "ADMIN":
            nombre_rest = (req.nombre_restaurante or "").strip()
            if not nombre_rest:
                raise HTTPException(status_code=400, detail="Indica el nombre de tu restaurante.")
            id_restaurante = conn.insert_returning_id(
                """INSERT INTO restaurante (id_propietario, nombre, categoria, direccion)
                   VALUES (?, ?, ?, ?)""",
                (
                    id_usuario,
                    nombre_rest,
                    (req.categoria or "Restaurante").strip(),
                    (req.direccion_restaurante or "Valladolid").strip(),
                ),
                "id_restaurante",
            )
            id_com = conn.insert_returning_id(
                "INSERT INTO comedor (id_restaurante, nombre, orden_prioridad) VALUES (?, ?, 1)",
                (id_restaurante, "Comedor Principal"),
                "id_comedor",
            )
            for i in range(1, 5):
                conn.execute(
                    """INSERT INTO mesa (id_comedor, codigo, capacidad_base, capacidad_maxima,
                       admite_carro, admite_trona, pos_x, pos_y) VALUES (?, ?, 4, 5, 1, 1, ?, ?)""",
                    (id_com, f"{i}A", 0.25 + ((i - 1) % 2) * 0.5, 0.30 + ((i - 1) // 2) * 0.4),
                )

        conn.commit()
        token = create_access_token(id_usuario=id_usuario, rol=req.rol, id_restaurante=id_restaurante)
        return {
            "id_usuario": id_usuario,
            "nombre": req.nombre.strip(),
            "telefono": req.telefono.strip(),
            "rol": req.rol,
            "id_restaurante": id_restaurante,
            "access_token": token,
            "token_type": "bearer",
        }
    except HTTPException:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        raise HTTPException(status_code=400, detail="No se pudo completar el registro.")
    finally:
        conn.close()


@app.post("/auth/login")
def login(req: LoginRequest):
    conn = get_connection()
    try:
        user = conn.execute(
            "SELECT * FROM usuario WHERE email = ?", (req.email.strip().lower(),)
        ).fetchone()
        if not user or not verify_password(req.password, user["password_hash"]):
            raise HTTPException(status_code=401, detail="Correo o contrasena incorrectos.")

        id_restaurante = None
        if user["rol"] == "ADMIN":
            rest = conn.execute(
                "SELECT id_restaurante FROM restaurante WHERE id_propietario = ?",
                (user["id_usuario"],),
            ).fetchone()
            if rest:
                id_restaurante = int(rest["id_restaurante"])

        token = create_access_token(
            id_usuario=int(user["id_usuario"]),
            rol=user["rol"],
            id_restaurante=id_restaurante,
        )
        return {
            "id_usuario": int(user["id_usuario"]),
            "nombre": user["nombre"],
            "telefono": user["telefono"],
            "rol": user["rol"],
            "id_restaurante": id_restaurante,
            "access_token": token,
            "token_type": "bearer",
        }
    finally:
        conn.close()


@app.get("/auth/me")
def me(user: CurrentUser = Depends(get_current_user)):
    return user


# ----------------- ENDPOINTS RESTAURANTES (PUBLICOS + ESCAPARATE PROTEGIDO) -----------------

@app.get("/restaurantes")
def listar_restaurantes():
    conn = get_connection()
    try:
        avg_expr = (
            "COALESCE(ROUND(CAST(AVG(re.puntuacion) AS numeric), 1), 5.0)"
            if conn.is_postgres
            else "COALESCE(ROUND(AVG(re.puntuacion), 1), 5.0)"
        )
        filas = conn.execute(
            f"""
            SELECT r.*,
                   {avg_expr} AS puntuacion_media,
                   COUNT(re.id_resena) AS total_resenas
            FROM restaurante r
            LEFT JOIN resena re ON r.id_restaurante = re.id_restaurante
            GROUP BY r.id_restaurante
            ORDER BY r.id_restaurante ASC
            """
        ).fetchall()
        resultado = []
        for f in filas:
            d = dict(f)
            d["puntuacion_media"] = float(d["puntuacion_media"])
            d["total_resenas"] = int(d["total_resenas"])
            aviso_row = conn.execute(
                "SELECT COUNT(*) AS total FROM comedor WHERE id_restaurante = ? AND requiere_aviso = 1",
                (f["id_restaurante"],),
            ).fetchone()
            d["tiene_aviso_terraza"] = int(aviso_row["total"]) > 0
            resultado.append(d)
        return resultado
    finally:
        conn.close()


@app.get("/restaurantes/{id_restaurante}")
def detalle_restaurante(id_restaurante: int):
    conn = get_connection()
    try:
        rest = conn.execute(
            "SELECT * FROM restaurante WHERE id_restaurante = ?", (id_restaurante,)
        ).fetchone()
        if not rest:
            raise HTTPException(status_code=404, detail="Restaurante no encontrado.")

        resenas = conn.execute(
            """
            SELECT re.id_resena, u.nombre AS autor, re.puntuacion, re.comentario, re.fecha
            FROM resena re
            JOIN usuario u ON re.id_usuario = u.id_usuario
            WHERE re.id_restaurante = ?
            ORDER BY re.id_resena DESC
            """,
            (id_restaurante,),
        ).fetchall()
        comedores = conn.execute(
            "SELECT * FROM comedor WHERE id_restaurante = ? ORDER BY orden_prioridad ASC",
            (id_restaurante,),
        ).fetchall()

        data = dict(rest)
        data["resenas"] = [dict(r) for r in resenas]
        data["comedores"] = [dict(c) for c in comedores]
        return data
    finally:
        conn.close()


@app.put("/restaurantes/{id_restaurante}")
def actualizar_escaparate(
    id_restaurante: int,
    req: EscaparateUpdate,
    user: CurrentUser = Depends(get_current_user),
):
    conn = get_connection()
    try:
        assert_restaurant_owner(conn, id_restaurante, user)
        conn.execute(
            """
            UPDATE restaurante
            SET nombre = ?, direccion = ?,
                categoria = COALESCE(?, categoria),
                precio_estimado = COALESCE(?, precio_estimado),
                anuncio_especial = ?
            WHERE id_restaurante = ?
            """,
            (
                req.nombre.strip(),
                req.direccion.strip(),
                req.categoria.strip() if req.categoria else None,
                req.precio_estimado.strip() if req.precio_estimado else None,
                req.anuncio_especial.strip(),
                id_restaurante,
            ),
        )
        conn.commit()
        return {"ok": True, "mensaje": "Escaparate actualizado correctamente"}
    finally:
        conn.close()


@app.post("/restaurantes/{id_restaurante}/resenas")
def crear_resena(
    id_restaurante: int,
    req: ResenaCreate,
    user: CurrentUser = Depends(get_current_user),
):
    conn = get_connection()
    try:
        rest = conn.execute(
            "SELECT id_restaurante FROM restaurante WHERE id_restaurante = ?", (id_restaurante,)
        ).fetchone()
        if not rest:
            raise HTTPException(status_code=404, detail="Restaurante no encontrado.")
        fecha_res = req.fecha or date.today().strftime("%Y-%m-%d")
        conn.execute(
            "INSERT INTO resena (id_restaurante, id_usuario, puntuacion, comentario, fecha) VALUES (?, ?, ?, ?, ?)",
            (id_restaurante, user.id_usuario, req.puntuacion, req.comentario.strip(), fecha_res),
        )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


# ----------------- ENDPOINTS COMEDORES, MESAS Y MAPA 2D (ADMIN PROPIETARIO) -----------------

@app.post("/restaurantes/{id_restaurante}/comedores")
def crear_comedor(
    id_restaurante: int,
    req: ComedorCreate,
    user: CurrentUser = Depends(get_current_user),
):
    conn = get_connection()
    try:
        assert_restaurant_owner(conn, id_restaurante, user)
        id_comedor = conn.insert_returning_id(
            """
            INSERT INTO comedor (id_restaurante, nombre, orden_prioridad, max_comensales_sala,
                                 permite_remontes, requiere_aviso, texto_aviso)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                id_restaurante, req.nombre.strip(), req.orden_prioridad, req.max_comensales_sala,
                int(req.permite_remontes), int(req.requiere_aviso), req.texto_aviso.strip(),
            ),
            "id_comedor",
        )
        num_mesas = max(1, min(req.num_mesas_iniciales, 12))
        inicial = req.nombre.strip()[0].upper()
        for i in range(1, num_mesas + 1):
            col = (i - 1) % 3
            fila = (i - 1) // 3
            conn.execute(
                """
                INSERT INTO mesa (id_comedor, codigo, capacidad_base, capacidad_maxima,
                                  admite_carro, admite_trona, pos_x, pos_y)
                VALUES (?, ?, 4, 5, 1, 1, ?, ?)
                """,
                (id_comedor, f"{i}{inicial}", 0.22 + col * 0.28, min(0.85, 0.25 + fila * 0.30)),
            )
        conn.commit()
        return {"ok": True, "id_comedor": id_comedor, "nombre": req.nombre.strip()}
    finally:
        conn.close()


@app.post("/comedores/{id_comedor}/mesas")
def crear_mesa(
    id_comedor: int,
    req: MesaCreate,
    user: CurrentUser = Depends(get_current_user),
):
    if req.capacidad_maxima < req.capacidad_base:
        raise HTTPException(status_code=400, detail="capacidad_maxima no puede ser menor que capacidad_base.")
    conn = get_connection()
    try:
        assert_comedor_owner(conn, id_comedor, user)
        id_mesa = conn.insert_returning_id(
            """
            INSERT INTO mesa (id_comedor, codigo, capacidad_base, capacidad_maxima,
                              admite_carro, admite_trona, pos_x, pos_y)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                id_comedor, req.codigo.strip(), req.capacidad_base, req.capacidad_maxima,
                int(req.admite_carro), int(req.admite_trona), req.pos_x, req.pos_y,
            ),
            "id_mesa",
        )
        conn.commit()
        return {"ok": True, "id_mesa": id_mesa}
    finally:
        conn.close()


@app.post("/comedores/{id_comedor}/combinaciones")
def crear_combinacion(
    id_comedor: int,
    req: CombinacionCreate,
    user: CurrentUser = Depends(get_current_user),
):
    conn = get_connection()
    try:
        assert_comedor_owner(conn, id_comedor, user)
        id_combo = conn.insert_returning_id(
            """
            INSERT INTO combinacion (id_comedor, nombre_combo, capacidad_resultante, orden_prioridad)
            VALUES (?, ?, ?, ?)
            """,
            (id_comedor, req.nombre_combo.strip(), req.capacidad_resultante, req.orden_prioridad),
            "id_combinacion",
        )
        for id_m in req.ids_mesas:
            conn.execute(
                "INSERT INTO combinacion_mesa (id_combinacion, id_mesa) VALUES (?, ?)",
                (id_combo, id_m),
            )
        conn.commit()
        return {"ok": True, "id_combinacion": id_combo}
    finally:
        conn.close()


@app.get("/restaurantes/{id_restaurante}/mapa")
def obtener_mapa_2d(
    id_restaurante: int,
    fecha: str,
    hora: str = "14:00",
    user: CurrentUser = Depends(get_current_user),
):
    conn = get_connection()
    try:
        assert_restaurant_owner(conn, id_restaurante, user)
        rest = conn.execute(
            "SELECT * FROM restaurante WHERE id_restaurante = ?", (id_restaurante,)
        ).fetchone()
        comedores = conn.execute(
            "SELECT * FROM comedor WHERE id_restaurante = ? ORDER BY orden_prioridad ASC",
            (id_restaurante,),
        ).fetchall()

        reservas_dia = conn.execute(
            """
            SELECT r.*, rm.id_mesa,
                   (SELECT COUNT(*) FROM reserva_mesa rm2 WHERE rm2.id_reserva = r.id_reserva) AS num_mesas_reserva
            FROM reserva r
            JOIN reserva_mesa rm ON r.id_reserva = rm.id_reserva
            WHERE r.id_restaurante = ? AND r.fecha = ? AND r.estado != 'CANCELADA'
            """,
            (id_restaurante, fecha),
        ).fetchall()

        salida = []
        for com in comedores:
            mesas = conn.execute(
                "SELECT * FROM mesa WHERE id_comedor = ?", (com["id_comedor"],)
            ).fetchall()
            mesas_estado = []
            for m in mesas:
                reservas_en_mesa = [r for r in reservas_dia if r["id_mesa"] == m["id_mesa"]]
                solapadas = [
                    r for r in reservas_en_mesa
                    if horas_solapan(r["hora_inicio"], hora, rest["minutos_duracion_turno"], bool(com["permite_remontes"]))
                ]
                if not solapadas:
                    estado = "LIBRE"
                    reserva_actual = None
                else:
                    r0 = solapadas[0]
                    if len(reservas_en_mesa) >= 2:
                        estado = "REMONTE"
                    elif int(r0["num_mesas_reserva"]) > 1:
                        estado = "COMBO"
                    else:
                        estado = "OCUPADA"
                    reserva_actual = {
                        "id_reserva": int(r0["id_reserva"]),
                        "nombre_cliente": r0["nombre_cliente"],
                        "hora_inicio": r0["hora_inicio"],
                        "num_comensales": int(r0["num_comensales"]),
                        "fijada_manualmente": bool(r0["fijada_manualmente"]),
                    }

                mesas_estado.append({
                    "id_mesa": int(m["id_mesa"]),
                    "codigo": m["codigo"],
                    "comedor": com["nombre"],
                    "capacidad_base": int(m["capacidad_base"]),
                    "capacidad_maxima": int(m["capacidad_maxima"]),
                    "admite_carro": bool(m["admite_carro"]),
                    "admite_trona": bool(m["admite_trona"]),
                    "pos_x": float(m["pos_x"]),
                    "pos_y": float(m["pos_y"]),
                    "estado": estado,
                    "reserva_actual": reserva_actual,
                })

            salida.append({
                "id_comedor": int(com["id_comedor"]),
                "nombre": com["nombre"],
                "mesas": mesas_estado,
            })

        return {"fecha": fecha, "hora": hora, "comedores": salida}
    finally:
        conn.close()


# ----------------- ENDPOINTS RESERVAS Y ALGORITMO -----------------

@app.get("/restaurantes/{id_restaurante}/reservas")
def listar_reservas_dia(
    id_restaurante: int,
    fecha: str,
    user: CurrentUser = Depends(get_current_user),
):
    conn = get_connection()
    try:
        assert_restaurant_owner(conn, id_restaurante, user)
        agg_expr = (
            "STRING_AGG(m.codigo, '+')"
            if conn.is_postgres
            else "GROUP_CONCAT(m.codigo, '+')"
        )
        filas = conn.execute(
            f"""
            SELECT r.*,
                   {agg_expr} AS mesas_asignadas,
                   MIN(c.nombre) AS comedor_nombre
            FROM reserva r
            LEFT JOIN reserva_mesa rm ON r.id_reserva = rm.id_reserva
            LEFT JOIN mesa m ON rm.id_mesa = m.id_mesa
            LEFT JOIN comedor c ON m.id_comedor = c.id_comedor
            WHERE r.id_restaurante = ? AND r.fecha = ? AND r.estado != 'CANCELADA'
            GROUP BY r.id_reserva
            ORDER BY r.hora_inicio ASC
            """,
            (id_restaurante, fecha),
        ).fetchall()
        return [dict(f) for f in filas]
    finally:
        conn.close()


@app.get("/mis-reservas")
def mis_reservas(user: CurrentUser = Depends(get_current_user)):
    conn = get_connection()
    try:
        agg_expr = (
            "STRING_AGG(m.codigo, '+')"
            if conn.is_postgres
            else "GROUP_CONCAT(m.codigo, '+')"
        )
        filas = conn.execute(
            f"""
            SELECT r.*,
                   rest.nombre AS restaurante_nombre,
                   {agg_expr} AS mesas_asignadas,
                   MIN(c.nombre) AS comedor_nombre
            FROM reserva r
            JOIN restaurante rest ON r.id_restaurante = rest.id_restaurante
            LEFT JOIN reserva_mesa rm ON r.id_reserva = rm.id_reserva
            LEFT JOIN mesa m ON rm.id_mesa = m.id_mesa
            LEFT JOIN comedor c ON m.id_comedor = c.id_comedor
            WHERE r.id_usuario = ? AND r.estado != 'CANCELADA'
            GROUP BY r.id_reserva, rest.nombre
            ORDER BY r.fecha DESC, r.hora_inicio ASC
            """,
            (user.id_usuario,),
        ).fetchall()
        return [dict(f) for f in filas]
    finally:
        conn.close()


@app.get("/restaurantes/{id_restaurante}/disponibilidad")
def obtener_disponibilidad(
    id_restaurante: int,
    fecha: str,
    comensales: int,
    necesita_carro: bool = False,
    necesita_trona: bool = False,
):
    conn = get_connection()
    try:
        horas = consultar_disponibilidad(conn, id_restaurante, fecha, comensales, necesita_carro, necesita_trona)
        return {"fecha": fecha, "comensales": comensales, "franjas_disponibles": horas}
    finally:
        conn.close()


@app.post("/reservas")
def crear_reserva(
    req: ReservaCreate,
    user: CurrentUser = Depends(get_current_user),
):
    conn = get_connection()
    try:
        if user.rol == "ADMIN":
            assert_restaurant_owner(conn, req.id_restaurante, user)
            id_usr = None
            fijada = req.fijada_manualmente
        else:
            # Un cliente nunca puede suplantar id_usuario ni fijar mesas como "intocables"
            id_usr = user.id_usuario
            fijada = False

        res = asignar_reserva(
            conn=conn,
            id_restaurante=req.id_restaurante,
            nombre_cliente=req.nombre_cliente.strip(),
            telefono_cliente=req.telefono_cliente.strip(),
            fecha=req.fecha,
            hora_inicio=req.hora_inicio,
            num_comensales=req.num_comensales,
            necesita_carro=req.necesita_carro,
            necesita_trona=req.necesita_trona,
            fijada_manualmente=fijada,
            notas=req.notas.strip(),
            id_usuario=id_usr,
        )
        if not res["ok"]:
            raise HTTPException(status_code=409, detail=res["error"])
        return res
    finally:
        conn.close()


@app.put("/reservas/{id_reserva}/manual")
def reasignar_manual(
    id_reserva: int,
    req: ReasignacionManualRequest,
    user: CurrentUser = Depends(get_current_user),
):
    conn = get_connection()
    try:
        reserva = conn.execute(
            "SELECT * FROM reserva WHERE id_reserva = ?", (id_reserva,)
        ).fetchone()
        if not reserva:
            raise HTTPException(status_code=404, detail="Reserva no encontrada.")
        assert_restaurant_owner(conn, int(reserva["id_restaurante"]), user)

        mesa = conn.execute(
            """
            SELECT m.*, c.id_restaurante
            FROM mesa m
            JOIN comedor c ON m.id_comedor = c.id_comedor
            WHERE m.id_mesa = ?
            """,
            (req.id_mesa_destino,),
        ).fetchone()
        if not mesa or int(mesa["id_restaurante"]) != int(reserva["id_restaurante"]):
            raise HTTPException(status_code=404, detail="Mesa destino no pertenece a tu restaurante.")

        excede = int(reserva["num_comensales"]) > int(mesa["capacidad_maxima"])
        if excede and not req.forzar_aforo:
            return {
                "ok": False,
                "requiere_confirmacion": True,
                "aviso": f"Capacidad maxima de mesa {mesa['codigo']}: {mesa['capacidad_maxima']} pers. Estas asignando {reserva['num_comensales']}. ¿Forzar aforo?",
            }

        conn.execute("DELETE FROM reserva_mesa WHERE id_reserva = ?", (id_reserva,))
        conn.execute(
            "INSERT INTO reserva_mesa (id_reserva, id_mesa) VALUES (?, ?)",
            (id_reserva, req.id_mesa_destino),
        )
        conn.execute(
            "UPDATE reserva SET fijada_manualmente = 1, aforo_forzado = ? WHERE id_reserva = ?",
            (int(excede), id_reserva),
        )
        conn.commit()
        return {"ok": True, "mesa": mesa["codigo"], "fijada_manualmente": True, "aforo_forzado": excede}
    finally:
        conn.close()


@app.delete("/reservas/{id_reserva}")
def cancelar_reserva(
    id_reserva: int,
    user: CurrentUser = Depends(get_current_user),
):
    conn = get_connection()
    try:
        reserva = conn.execute(
            "SELECT * FROM reserva WHERE id_reserva = ?", (id_reserva,)
        ).fetchone()
        if not reserva:
            raise HTTPException(status_code=404, detail="Reserva no encontrada.")

        if user.rol == "ADMIN":
            assert_restaurant_owner(conn, int(reserva["id_restaurante"]), user)
        else:
            if reserva["id_usuario"] != user.id_usuario:
                raise HTTPException(status_code=403, detail="Solo puedes cancelar tus propias reservas.")

        conn.execute("UPDATE reserva SET estado = 'CANCELADA' WHERE id_reserva = ?", (id_reserva,))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))
    uvicorn.run("main:app", host="0.0.0.0", port=port)
