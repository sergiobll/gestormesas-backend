import os
import time
from collections import Counter, defaultdict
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
from algoritmo import asignar_reserva, consultar_disponibilidad, horas_solapan, natural_mesa_key

ENVIRONMENT = os.getenv("ENVIRONMENT", "development").lower()
IS_PROD = ENVIRONMENT == "production"

RANGOS_PRECIO_VALIDOS = [
    "0-10 €", "10-20 €", "20-30 €", "30-40 €", "40-50 €",
    "50-60 €", "60-70 €", "70-80 €", "80-90 €", "90-100 €",
]


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db(seed=False)
    yield


app = FastAPI(
    title="API GestorMesas Cloud v3",
    version="3.2.0",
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

# ----------------- RATE LIMITING (ampliado para polling de 5s) -----------------
_rate_buckets: Dict[str, List[float]] = defaultdict(list)


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    client_ip = request.client.host if request.client else "unknown"
    path = request.url.path
    is_auth = path.startswith("/auth/login") or path.startswith("/auth/register")
    limit = 20 if is_auth else 240
    window = 60.0
    key = f"{client_ip}:{'auth' if is_auth else 'gen'}"
    now = time.time()

    timestamps = [t for t in _rate_buckets[key] if now - t < window]
    if len(timestamps) >= limit:
        return JSONResponse(
            status_code=429,
            content={"detail": "Demasiadas peticiones. Espera un momento."},
        )
    timestamps.append(now)
    _rate_buckets[key] = timestamps
    return await call_next(request)


# ----------------- SEGURIDAD JWT -----------------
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
            detail="Sesion caducada. Vuelve a iniciar sesion.",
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


def calcular_precio_moda(conn, id_restaurante: int, fallback: str = "") -> str:
    rows = conn.execute(
        "SELECT rango_precio FROM resena WHERE id_restaurante = ? AND rango_precio IS NOT NULL AND rango_precio != ''",
        (id_restaurante,),
    ).fetchall()
    votos = [r["rango_precio"] for r in rows if r["rango_precio"]]
    if not votos:
        return fallback or "Sin estimar"
    return Counter(votos).most_common(1)[0][0]


# ----------------- MODELOS PYDANTIC -----------------

class RegisterRequest(BaseModel):
    nombre: str = Field(..., min_length=2, max_length=100)
    email: str = Field(..., min_length=5, max_length=150)
    telefono: str = Field(..., min_length=6, max_length=25)
    password: str = Field(..., min_length=6, max_length=128)
    rol: str = Field(default="CLIENTE")
    nombre_restaurante: Optional[str] = Field(default=None, max_length=120)
    direccion_restaurante: Optional[str] = Field(default=None, max_length=200)
    categoria: Optional[str] = Field(default="", max_length=60)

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
    rol: Optional[str] = Field(default=None)


class EscaparateUpdate(BaseModel):
    nombre: str = Field(..., min_length=2, max_length=120)
    direccion: str = Field(..., min_length=2, max_length=200)
    categoria: Optional[str] = Field(default="", max_length=60)
    anuncio_especial: str = Field(default="", max_length=400)
    aviso_reserva: str = Field(default="", max_length=300)


class MediaUploadRequest(BaseModel):
    tipo: str  # "FOTO" o "CARTA"
    imagen_base64: str = Field(..., min_length=20, max_length=2_500_000)

    @field_validator("tipo")
    @classmethod
    def check_tipo(cls, v: str) -> str:
        v = v.strip().upper()
        if v not in ("FOTO", "CARTA"):
            raise ValueError("Tipo debe ser FOTO o CARTA")
        return v


class ComedorCreate(BaseModel):
    nombre: str = Field(..., min_length=1, max_length=80)
    orden_prioridad: int = Field(default=1, ge=1, le=30)
    max_comensales_sala: int = Field(default=30, ge=2, le=300)
    permite_remontes: bool = True
    requiere_aviso: bool = False
    texto_aviso: str = Field(default="", max_length=250)
    num_mesas_iniciales: int = Field(default=4, ge=1, le=30)


class MesaUpdateRequest(BaseModel):
    capacidad_minima: int = Field(..., ge=0, le=30)
    capacidad_maxima: int = Field(..., ge=0, le=40)
    admite_carro: bool = False
    admite_trona: bool = True
    admite_movilidad_reducida: bool = True
    bloqueada_algoritmo: bool = False


class CombinacionCreate(BaseModel):
    nombre_combo: str = Field(..., min_length=2, max_length=80)
    capacidad_minima: int = Field(default=2, ge=1, le=50)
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
    necesita_movilidad_reducida: bool = False
    fijada_manualmente: bool = False
    id_mesa_fija: Optional[int] = None
    forzar_aforo: bool = False
    notas: str = Field(default="", max_length=300)


class ReservaUpdateRequest(BaseModel):
    nombre_cliente: str = Field(..., min_length=2, max_length=100)
    telefono_cliente: str = Field(..., min_length=3, max_length=25)
    hora_inicio: str = Field(..., pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    num_comensales: int = Field(..., ge=1, le=50)
    necesita_carro: bool = False
    necesita_trona: bool = False
    necesita_movilidad_reducida: bool = False
    notas: str = Field(default="", max_length=300)


class IntercambioMesasRequest(BaseModel):
    fecha: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    id_mesa_origen: int = Field(..., ge=1)
    id_mesa_destino: int = Field(..., ge=1)
    id_reserva_origen: int = Field(..., ge=1)
    id_reserva_destino: Optional[int] = None


class ReasignacionManualRequest(BaseModel):
    id_mesa_destino: int = Field(..., ge=1)
    forzar_aforo: bool = False


class ResenaCreate(BaseModel):
    puntuacion: float = Field(..., ge=1.0, le=5.0)
    rango_precio: str = Field(default="", max_length=20)
    comentario: str = Field(..., min_length=2, max_length=500)
    fecha: Optional[str] = None


# ----------------- HEALTH -----------------

@app.get("/health")
def health():
    motor = "postgresql" if get_database_url() else "sqlite"
    return {"status": "ok", "version": "3.2.0", "environment": ENVIRONMENT, "database": motor}


# ----------------- AUTH -----------------

@app.post("/auth/register")
def register(req: RegisterRequest):
    conn = get_connection()
    try:
        existe = conn.execute(
            "SELECT id_usuario FROM usuario WHERE email = ? AND rol = ?", (req.email, req.rol)
        ).fetchone()
        if existe:
            raise HTTPException(status_code=400, detail="Ese correo electrónico ya está registrado en esta aplicación.")

        id_usuario = conn.insert_returning_id(
            "INSERT INTO usuario (nombre, email, telefono, password_hash, rol) VALUES (?, ?, ?, ?, ?)",
            (req.nombre.strip(), req.email, req.telefono.strip(), hash_password(req.password), req.rol),
            "id_usuario",
        )
        id_restaurante = None

        # REGLA NUEVA: Al registrar un ADMIN se crea su restaurante SIN comedores ni mesas predeterminadas
        if req.rol == "ADMIN":
            nombre_rest = (req.nombre_restaurante or "").strip()
            if not nombre_rest:
                raise HTTPException(status_code=400, detail="Indica el nombre de tu restaurante.")
            id_restaurante = conn.insert_returning_id(
                """INSERT INTO restaurante (id_propietario, nombre, categoria, direccion, precio_estimado, anuncio_especial, aviso_reserva)
                   VALUES (?, ?, ?, ?, '', '', '')""",
                (
                    id_usuario,
                    nombre_rest,
                    (req.categoria or "").strip(),
                    (req.direccion_restaurante or "Valladolid").strip(),
                ),
                "id_restaurante",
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
        email_norm = req.email.strip().lower()
        rol_norm = req.rol.strip().upper() if req.rol else None
        if rol_norm in ("ADMIN", "CLIENTE"):
            user = conn.execute(
                "SELECT * FROM usuario WHERE email = ? AND rol = ?",
                (email_norm, rol_norm),
            ).fetchone()
            if not user or not verify_password(req.password, user["password_hash"]):
                raise HTTPException(status_code=401, detail="Correo o contraseña incorrectos.")
        else:
            candidatos = conn.execute(
                "SELECT * FROM usuario WHERE email = ?", (email_norm,)
            ).fetchall()
            user = next((u for u in candidatos if verify_password(req.password, u["password_hash"])), None)
            if not user:
                raise HTTPException(status_code=401, detail="Correo o contraseña incorrectos.")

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


# ----------------- RESTAURANTES, ESCAPARATE, MEDIA Y RESENAS -----------------

@app.get("/restaurantes")
def listar_restaurantes():
    conn = get_connection()
    try:
        # PUNTUACION = 0.0 SI NO HAY RESENAS (no 5.0!)
        avg_expr = (
            "COALESCE(ROUND(CAST(AVG(re.puntuacion) AS numeric), 1), 0.0)"
            if conn.is_postgres
            else "COALESCE(ROUND(AVG(re.puntuacion), 1), 0.0)"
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
            d["precio_estimado"] = calcular_precio_moda(conn, d["id_restaurante"], d.get("precio_estimado") or "")
            # Primera foto como portada si existe
            foto_portada = conn.execute(
                "SELECT imagen_base64 FROM restaurante_media WHERE id_restaurante = ? AND tipo = 'FOTO' ORDER BY id_media ASC LIMIT 1",
                (d["id_restaurante"],),
            ).fetchone()
            d["foto_portada_base64"] = foto_portada["imagen_base64"] if foto_portada else None
            d["tiene_aviso_terraza"] = bool((d.get("aviso_reserva") or "").strip())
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
            SELECT re.id_resena, u.nombre AS autor, re.puntuacion, re.rango_precio, re.comentario, re.fecha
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
        fotos = conn.execute(
            "SELECT id_media, tipo, imagen_base64 FROM restaurante_media WHERE id_restaurante = ? AND tipo = 'FOTO' ORDER BY id_media ASC",
            (id_restaurante,),
        ).fetchall()
        cartas = conn.execute(
            "SELECT id_media, tipo, imagen_base64 FROM restaurante_media WHERE id_restaurante = ? AND tipo = 'CARTA' ORDER BY id_media ASC",
            (id_restaurante,),
        ).fetchall()

        data = dict(rest)
        resenas_list = [dict(r) for r in resenas]
        data["resenas"] = resenas_list
        data["puntuacion_media"] = (
            round(sum(float(r["puntuacion"]) for r in resenas_list) / len(resenas_list), 1)
            if resenas_list else 0.0
        )
        data["total_resenas"] = len(resenas_list)
        data["precio_estimado"] = calcular_precio_moda(conn, id_restaurante, data.get("precio_estimado") or "")
        data["comedores"] = [dict(c) for c in comedores]
        data["fotos"] = [dict(x) for x in fotos]
        data["cartas"] = [dict(x) for x in cartas]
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
            SET nombre = ?, direccion = ?, categoria = ?, anuncio_especial = ?, aviso_reserva = ?
            WHERE id_restaurante = ?
            """,
            (
                req.nombre.strip(),
                req.direccion.strip(),
                (req.categoria or "").strip(),
                req.anuncio_especial.strip(),
                req.aviso_reserva.strip(),
                id_restaurante,
            ),
        )
        conn.commit()
        return {"ok": True, "mensaje": "Escaparate actualizado correctamente"}
    finally:
        conn.close()


@app.post("/restaurantes/{id_restaurante}/media")
def subir_media(
    id_restaurante: int,
    req: MediaUploadRequest,
    user: CurrentUser = Depends(get_current_user),
):
    conn = get_connection()
    try:
        assert_restaurant_owner(conn, id_restaurante, user)
        count_row = conn.execute(
            "SELECT COUNT(*) AS total FROM restaurante_media WHERE id_restaurante = ? AND tipo = ?",
            (id_restaurante, req.tipo),
        ).fetchone()
        if int(count_row["total"]) >= 8:
            raise HTTPException(status_code=400, detail=f"Maximo 8 imagenes de tipo {req.tipo} por restaurante.")
        id_media = conn.insert_returning_id(
            "INSERT INTO restaurante_media (id_restaurante, tipo, imagen_base64, orden) VALUES (?, ?, ?, ?)",
            (id_restaurante, req.tipo, req.imagen_base64, int(count_row["total"])),
            "id_media",
        )
        conn.commit()
        return {"ok": True, "id_media": id_media}
    finally:
        conn.close()


@app.delete("/restaurantes/{id_restaurante}/media/{id_media}")
def borrar_media(
    id_restaurante: int,
    id_media: int,
    user: CurrentUser = Depends(get_current_user),
):
    conn = get_connection()
    try:
        assert_restaurant_owner(conn, id_restaurante, user)
        conn.execute(
            "DELETE FROM restaurante_media WHERE id_media = ? AND id_restaurante = ?",
            (id_media, id_restaurante),
        )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@app.delete("/restaurantes/{id_restaurante}/media-tipo/{tipo}")
def borrar_media_por_tipo(
    id_restaurante: int,
    tipo: str,
    user: CurrentUser = Depends(get_current_user),
):
    tipo_up = tipo.strip().upper()
    if tipo_up not in ("FOTO", "CARTA"):
        raise HTTPException(status_code=400, detail="Tipo invalido.")
    conn = get_connection()
    try:
        assert_restaurant_owner(conn, id_restaurante, user)
        conn.execute(
            "DELETE FROM restaurante_media WHERE id_restaurante = ? AND tipo = ?",
            (id_restaurante, tipo_up),
        )
        conn.commit()
        return {"ok": True}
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
        rango = req.rango_precio.strip()
        conn.execute(
            "INSERT INTO resena (id_restaurante, id_usuario, puntuacion, rango_precio, comentario, fecha) VALUES (?, ?, ?, ?, ?, ?)",
            (id_restaurante, user.id_usuario, req.puntuacion, rango, req.comentario.strip(), fecha_res),
        )
        # Actualizar precio_estimado con la moda real
        moda = calcular_precio_moda(conn, id_restaurante, "")
        if moda and moda != "Sin estimar":
            conn.execute(
                "UPDATE restaurante SET precio_estimado = ? WHERE id_restaurante = ?",
                (moda, id_restaurante),
            )
        conn.commit()
        return {"ok": True, "precio_estimado": moda}
    finally:
        conn.close()


# ----------------- COMEDORES, MESAS, COMBINACIONES Y MAPA 2D -----------------

@app.post("/restaurantes/{id_restaurante}/comedores")
def crear_comedor(
    id_restaurante: int,
    req: ComedorCreate,
    user: CurrentUser = Depends(get_current_user),
):
    """Crea un comedor nuevo con N mesas vacias (capacidad 0) para que el admin las configure."""
    conn = get_connection()
    try:
        assert_restaurant_owner(conn, id_restaurante, user)
        cnt = int(conn.execute(
            "SELECT COUNT(*) AS total FROM comedor WHERE id_restaurante = ?", (id_restaurante,)
        ).fetchone()["total"])
        id_comedor = conn.insert_returning_id(
            """
            INSERT INTO comedor (id_restaurante, nombre, orden_prioridad, max_comensales_sala,
                                 permite_remontes, requiere_aviso, texto_aviso)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                id_restaurante, req.nombre.strip(), cnt + 1, req.max_comensales_sala,
                int(req.permite_remontes), int(req.requiere_aviso), req.texto_aviso.strip(),
            ),
            "id_comedor",
        )
        num_mesas = max(1, min(req.num_mesas_iniciales, 20))
        # Si el nombre es "Comedor A", toma la ultima letra "A"; si es "Terraza", toma "T"
        partes = req.nombre.strip().split()
        sufijo = partes[-1][0].upper() if len(partes) > 1 and len(partes[-1]) == 1 else req.nombre.strip()[0].upper()
        cols = 3 if num_mesas <= 9 else 4
        filas_tot = (num_mesas + cols - 1) // cols

        for i in range(1, num_mesas + 1):
            col = (i - 1) % cols
            fila = (i - 1) // cols
            px = round((col + 0.5) / cols, 3)
            py = round((fila + 0.5) / max(filas_tot, 2), 3)
            conn.execute(
                """
                INSERT INTO mesa (id_comedor, codigo, capacidad_minima, capacidad_base, capacidad_maxima,
                                  admite_carro, admite_trona, admite_movilidad_reducida, bloqueada_algoritmo, pos_x, pos_y)
                VALUES (?, ?, 0, 0, 0, 0, 0, 0, 0, ?, ?)
                """,
                (id_comedor, f"{i}{sufijo}", px, py),
            )
        conn.commit()
        return {"ok": True, "id_comedor": id_comedor, "nombre": req.nombre.strip(), "num_mesas": num_mesas}
    finally:
        conn.close()


@app.put("/mesas/{id_mesa}")
def actualizar_mesa(
    id_mesa: int,
    req: MesaUpdateRequest,
    user: CurrentUser = Depends(get_current_user),
):
    if req.capacidad_maxima < req.capacidad_minima:
        raise HTTPException(status_code=400, detail="El maximo de personas no puede ser menor que el minimo.")
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT m.id_comedor, c.id_restaurante
            FROM mesa m JOIN comedor c ON m.id_comedor = c.id_comedor
            WHERE m.id_mesa = ?
            """,
            (id_mesa,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Mesa no encontrada.")
        assert_restaurant_owner(conn, int(row["id_restaurante"]), user)

        # capacidad_base se guarda como maximo para no perder flexibilidad cuando se configura min/max
        conn.execute(
            """
            UPDATE mesa
            SET capacidad_minima = ?, capacidad_base = ?, capacidad_maxima = ?,
                admite_carro = ?, admite_trona = ?, admite_movilidad_reducida = ?,
                bloqueada_algoritmo = ?
            WHERE id_mesa = ?
            """,
            (
                req.capacidad_minima,
                req.capacidad_maxima,
                req.capacidad_maxima,
                int(req.admite_carro),
                int(req.admite_trona),
                int(req.admite_movilidad_reducida),
                int(req.bloqueada_algoritmo),
                id_mesa,
            ),
        )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@app.post("/comedores/{id_comedor}/combinaciones")
def crear_combinacion(
    id_comedor: int,
    req: CombinacionCreate,
    user: CurrentUser = Depends(get_current_user),
):
    if req.capacidad_resultante < req.capacidad_minima:
        raise HTTPException(status_code=400, detail="Capacidad maxima del combo menor que la minima.")
    conn = get_connection()
    try:
        assert_comedor_owner(conn, id_comedor, user)
        # Evitar duplicados exactos
        ids_unicos = sorted(set(req.ids_mesas))
        if len(ids_unicos) < 2:
            raise HTTPException(status_code=400, detail="Un combo requiere al menos 2 mesas distintas.")

        cnt = int(conn.execute(
            "SELECT COUNT(*) AS total FROM combinacion WHERE id_comedor = ?", (id_comedor,)
        ).fetchone()["total"])
        id_combo = conn.insert_returning_id(
            """
            INSERT INTO combinacion (id_comedor, nombre_combo, capacidad_minima, capacidad_resultante, orden_prioridad)
            VALUES (?, ?, ?, ?, ?)
            """,
            (id_comedor, req.nombre_combo.strip(), req.capacidad_minima, req.capacidad_resultante, cnt + 1),
            "id_combinacion",
        )
        for id_m in ids_unicos:
            conn.execute(
                "INSERT INTO combinacion_mesa (id_combinacion, id_mesa) VALUES (?, ?)",
                (id_combo, id_m),
            )
        conn.commit()
        return {"ok": True, "id_combinacion": id_combo, "nombre_combo": req.nombre_combo.strip()}
    finally:
        conn.close()




@app.delete("/comedores/{id_comedor}")
def eliminar_comedor(
    id_comedor: int,
    user: CurrentUser = Depends(get_current_user),
):
    conn = get_connection()
    try:
        assert_comedor_owner(conn, id_comedor, user)
        conn.execute("DELETE FROM comedor WHERE id_comedor = ?", (id_comedor,))
        conn.commit()
        return {"ok": True, "mensaje": "Comedor eliminado correctamente."}
    finally:
        conn.close()


@app.delete("/combinaciones/{id_combinacion}")
def eliminar_combinacion(
    id_combinacion: int,
    user: CurrentUser = Depends(get_current_user),
):
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT cb.id_comedor, c.id_restaurante, r.id_propietario
            FROM combinacion cb
            JOIN comedor c ON cb.id_comedor = c.id_comedor
            JOIN restaurante r ON c.id_restaurante = r.id_restaurante
            WHERE cb.id_combinacion = ?
            """,
            (id_combinacion,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Combinacion no encontrada.")
        if user.rol != "ADMIN" or int(row["id_propietario"]) != user.id_usuario:
            raise HTTPException(status_code=403, detail="No tienes permiso sobre esta combinacion.")
        conn.execute("DELETE FROM combinacion WHERE id_combinacion = ?", (id_combinacion,))
        conn.commit()
        return {"ok": True, "mensaje": "Combinacion eliminada correctamente."}
    finally:
        conn.close()


@app.get("/restaurantes/{id_restaurante}/mesas")
def listar_todas_las_mesas(
    id_restaurante: int,
    user: CurrentUser = Depends(get_current_user),
):
    """Lista todas las mesas del restaurante ordenadas naturalmente: 1A, 2A..10A, 1B..10B."""
    conn = get_connection()
    try:
        assert_restaurant_owner(conn, id_restaurante, user)
        filas = conn.execute(
            """
            SELECT m.*, c.nombre AS comedor_nombre, c.orden_prioridad
            FROM mesa m
            JOIN comedor c ON m.id_comedor = c.id_comedor
            WHERE c.id_restaurante = ?
            """,
            (id_restaurante,),
        ).fetchall()
        lista = [dict(f) for f in filas]
        lista.sort(key=lambda x: natural_mesa_key(int(x["orden_prioridad"]), x["comedor_nombre"], x["codigo"]))
        return lista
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
            mesas = [dict(x) for x in conn.execute(
                "SELECT * FROM mesa WHERE id_comedor = ?", (com["id_comedor"],)
            ).fetchall()]
            mesas.sort(key=lambda x: natural_mesa_key(int(com["orden_prioridad"]), com["nombre"], x["codigo"]))

            combos_com = []
            for cb_raw in conn.execute(
                "SELECT * FROM combinacion WHERE id_comedor = ? ORDER BY orden_prioridad ASC",
                (com["id_comedor"],),
            ).fetchall():
                cb = dict(cb_raw)
                c_mesas = conn.execute(
                    "SELECT id_mesa FROM combinacion_mesa WHERE id_combinacion = ?",
                    (cb["id_combinacion"],),
                ).fetchall()
                combos_com.append({
                    "id_combinacion": int(cb["id_combinacion"]),
                    "nombre_combo": cb["nombre_combo"],
                    "capacidad_minima": int(cb.get("capacidad_minima", 2)),
                    "capacidad_resultante": int(cb["capacidad_resultante"]),
                    "ids_mesas": [int(x["id_mesa"]) for x in c_mesas],
                })

            mesas_estado = []
            for m in mesas:
                reservas_en_mesa = [r for r in reservas_dia if r["id_mesa"] == m["id_mesa"]]
                solapadas = [
                    r for r in reservas_en_mesa
                    if horas_solapan(r["hora_inicio"], hora, rest["minutos_duracion_turno"], bool(com["permite_remontes"]))
                ]
                if int(m["capacidad_maxima"]) <= 0:
                    estado = "SIN_CONFIGURAR"
                    reserva_actual = None
                elif not solapadas:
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
                    "id_comedor": int(com["id_comedor"]),
                    "capacidad_minima": int(m.get("capacidad_minima", 0)),
                    "capacidad_base": int(m["capacidad_base"]),
                    "capacidad_maxima": int(m["capacidad_maxima"]),
                    "admite_carro": bool(m["admite_carro"]),
                    "admite_trona": bool(m["admite_trona"]),
                    "admite_movilidad_reducida": bool(m.get("admite_movilidad_reducida", 1)),
                    "bloqueada_algoritmo": bool(m.get("bloqueada_algoritmo", 0)),
                    "pos_x": float(m["pos_x"]),
                    "pos_y": float(m["pos_y"]),
                    "estado": estado,
                    "reserva_actual": reserva_actual,
                })

            salida.append({
                "id_comedor": int(com["id_comedor"]),
                "nombre": com["nombre"],
                "mesas": mesas_estado,
                "combinaciones": combos_com,
            })

        return {"fecha": fecha, "hora": hora, "comedores": salida}
    finally:
        conn.close()


# ----------------- RESERVAS, TABLILLA VISUAL E INTERCAMBIO DRAG & DROP -----------------

@app.get("/restaurantes/{id_restaurante}/reservas")
def listar_reservas_dia(
    id_restaurante: int,
    fecha: str,
    user: CurrentUser = Depends(get_current_user),
):
    """Tablilla principal ordenada por hora de llegada y dentro por comedor/mesa."""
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
                   MIN(c.nombre) AS comedor_nombre,
                   MIN(c.orden_prioridad) AS comedor_prioridad
            FROM reserva r
            LEFT JOIN reserva_mesa rm ON r.id_reserva = rm.id_reserva
            LEFT JOIN mesa m ON rm.id_mesa = m.id_mesa
            LEFT JOIN comedor c ON m.id_comedor = c.id_comedor
            WHERE r.id_restaurante = ? AND r.fecha = ? AND r.estado != 'CANCELADA'
            GROUP BY r.id_reserva
            ORDER BY r.hora_inicio ASC, MIN(c.orden_prioridad) ASC, MIN(c.nombre) ASC
            """,
            (id_restaurante, fecha),
        ).fetchall()
        return [dict(f) for f in filas]
    finally:
        conn.close()


@app.get("/restaurantes/{id_restaurante}/tablilla-visual")
def obtener_tablilla_visual(
    id_restaurante: int,
    fecha: str,
    user: CurrentUser = Depends(get_current_user),
):
    """Devuelve TODAS las mesas del restaurante (libres u ocupadas) ordenadas por comedor y numero natural."""
    conn = get_connection()
    try:
        assert_restaurant_owner(conn, id_restaurante, user)
        mesas = [dict(x) for x in conn.execute(
            """
            SELECT m.*, c.nombre AS comedor_nombre, c.orden_prioridad
            FROM mesa m
            JOIN comedor c ON m.id_comedor = c.id_comedor
            WHERE c.id_restaurante = ?
            """,
            (id_restaurante,),
        ).fetchall()]
        mesas.sort(key=lambda x: natural_mesa_key(int(x["orden_prioridad"]), x["comedor_nombre"], x["codigo"]))

        reservas_raw = conn.execute(
            """
            SELECT r.*, rm.id_mesa
            FROM reserva r
            JOIN reserva_mesa rm ON r.id_reserva = rm.id_reserva
            WHERE r.id_restaurante = ? AND r.fecha = ? AND r.estado != 'CANCELADA'
            ORDER BY r.hora_inicio ASC
            """,
            (id_restaurante, fecha),
        ).fetchall()

        # Agrupar reservas por id_reserva para detectar combos activos
        res_por_mesa: Dict[int, List[dict]] = defaultdict(list)
        mesas_por_reserva: Dict[int, List[int]] = defaultdict(list)
        for rr in reservas_raw:
            d = dict(rr)
            res_por_mesa[int(d["id_mesa"])].append(d)
            mesas_por_reserva[int(d["id_reserva"])].append(int(d["id_mesa"]))

        filas_visuales = []
        combos_ya_emitidos = set()

        for m in mesas:
            id_m = int(m["id_mesa"])
            reservas_m = res_por_mesa.get(id_m, [])
            if not reservas_m:
                filas_visuales.append({
                    "id_mesa": id_m,
                    "codigo_mesa": m["codigo"],
                    "comedor_nombre": m["comedor_nombre"],
                    "capacidad_maxima": int(m["capacidad_maxima"]),
                    "es_combo": False,
                    "id_reserva": None,
                    "nombre_cliente": "",
                    "telefono_cliente": "",
                    "hora_inicio": "",
                    "num_comensales": 0,
                    "necesita_carro": False,
                    "necesita_trona": False,
                    "necesita_movilidad_reducida": False,
                    "es_remonte": False,
                    "notas": "",
                })
            else:
                for idx_r, r in enumerate(reservas_m):
                    id_res = int(r["id_reserva"])
                    ids_ms = mesas_por_reserva[id_res]
                    es_combo = len(ids_ms) > 1
                    if es_combo:
                        if id_res in combos_ya_emitidos:
                            continue
                        combos_ya_emitidos.add(id_res)
                        cods = [x["codigo"] for x in mesas if int(x["id_mesa"]) in ids_ms]
                        codigo_mostrar = "+".join(cods)
                        cap_tot = sum(int(x["capacidad_maxima"]) for x in mesas if int(x["id_mesa"]) in ids_ms)
                    else:
                        codigo_mostrar = m["codigo"]
                        cap_tot = int(m["capacidad_maxima"])

                    filas_visuales.append({
                        "id_mesa": id_m,
                        "codigo_mesa": codigo_mostrar,
                        "comedor_nombre": m["comedor_nombre"],
                        "capacidad_maxima": cap_tot,
                        "es_combo": es_combo,
                        "id_reserva": id_res,
                        "nombre_cliente": r["nombre_cliente"],
                        "telefono_cliente": r["telefono_cliente"],
                        "hora_inicio": r["hora_inicio"],
                        "num_comensales": int(r["num_comensales"]),
                        "necesita_carro": bool(r["necesita_carro"]),
                        "necesita_trona": bool(r["necesita_trona"]),
                        "necesita_movilidad_reducida": bool(r.get("necesita_movilidad_reducida", 0)),
                        "es_remonte": idx_r > 0,
                        "notas": r.get("notas") or "",
                    })

        return {"fecha": fecha, "filas": filas_visuales}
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
            id_mesa_fija = req.id_mesa_fija
            forzar = req.forzar_aforo
        else:
            id_usr = user.id_usuario
            fijada = False
            id_mesa_fija = None
            forzar = False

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
            necesita_movilidad_reducida=req.necesita_movilidad_reducida,
            fijada_manualmente=fijada,
            notas=req.notas.strip(),
            id_usuario=id_usr,
            id_mesa_fija=id_mesa_fija,
            forzar_aforo=forzar,
        )
        if not res["ok"]:
            if res.get("requiere_confirmacion"):
                return res
            raise HTTPException(status_code=409, detail=res["error"])
        return res
    finally:
        conn.close()


@app.put("/reservas/{id_reserva}")
def editar_reserva(
    id_reserva: int,
    req: ReservaUpdateRequest,
    user: CurrentUser = Depends(get_current_user),
):
    """Edita todos los datos de una reserva en tiempo real desde la Tablilla Visual."""
    conn = get_connection()
    try:
        res = conn.execute("SELECT * FROM reserva WHERE id_reserva = ?", (id_reserva,)).fetchone()
        if not res:
            raise HTTPException(status_code=404, detail="Reserva no encontrada.")
        assert_restaurant_owner(conn, int(res["id_restaurante"]), user)

        conn.execute(
            """
            UPDATE reserva
            SET nombre_cliente = ?, telefono_cliente = ?, hora_inicio = ?, num_comensales = ?,
                necesita_carro = ?, necesita_trona = ?, necesita_movilidad_reducida = ?, notas = ?
            WHERE id_reserva = ?
            """,
            (
                req.nombre_cliente.strip(),
                req.telefono_cliente.strip(),
                req.hora_inicio,
                req.num_comensales,
                int(req.necesita_carro),
                int(req.necesita_trona),
                int(req.necesita_movilidad_reducida),
                req.notas.strip(),
                id_reserva,
            ),
        )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@app.post("/reservas/intercambiar")
def intercambiar_mesas(
    req: IntercambioMesasRequest,
    user: CurrentUser = Depends(get_current_user),
):
    """Mueve una reserva a otra mesa libre o intercambia dos reservas validando estrictamente la capacidad de ambas mesas."""
    if req.id_mesa_origen == req.id_mesa_destino:
        return {"ok": True, "mensaje": "Misma mesa"}
    conn = get_connection()
    try:
        res_orig = conn.execute("SELECT * FROM reserva WHERE id_reserva = ?", (req.id_reserva_origen,)).fetchone()
        if not res_orig:
            raise HTTPException(status_code=404, detail="Reserva origen no encontrada.")
        id_rest = int(res_orig["id_restaurante"])
        assert_restaurant_owner(conn, id_rest, user)

        mesa_orig = conn.execute(
            "SELECT m.*, c.id_restaurante FROM mesa m JOIN comedor c ON m.id_comedor = c.id_comedor WHERE m.id_mesa = ?",
            (req.id_mesa_origen,),
        ).fetchone()
        mesa_dest = conn.execute(
            "SELECT m.*, c.id_restaurante FROM mesa m JOIN comedor c ON m.id_comedor = c.id_comedor WHERE m.id_mesa = ?",
            (req.id_mesa_destino,),
        ).fetchone()
        if not mesa_orig or not mesa_dest:
            raise HTTPException(status_code=404, detail="Mesa origen o destino no encontrada.")
        if int(mesa_orig["id_restaurante"]) != id_rest or int(mesa_dest["id_restaurante"]) != id_rest:
            raise HTTPException(status_code=403, detail="Las mesas no pertenecen a tu restaurante.")

        cap_dest = int(mesa_dest["capacidad_maxima"])
        cap_orig = int(mesa_orig["capacidad_maxima"])

        if cap_dest > 0 and int(res_orig["num_comensales"]) > cap_dest:
            raise HTTPException(
                status_code=409,
                detail=f"No se puede mover: {res_orig['nombre_cliente']} ({res_orig['num_comensales']} pers.) no cabe en mesa {mesa_dest['codigo']} (max {cap_dest}).",
            )

        if req.id_reserva_destino is not None:
            res_dest = conn.execute("SELECT * FROM reserva WHERE id_reserva = ?", (req.id_reserva_destino,)).fetchone()
            if not res_dest or int(res_dest["id_restaurante"]) != id_rest:
                raise HTTPException(status_code=404, detail="Reserva destino no encontrada.")
            if cap_orig > 0 and int(res_dest["num_comensales"]) > cap_orig:
                raise HTTPException(
                    status_code=409,
                    detail=f"No se puede intercambiar: {res_dest['nombre_cliente']} ({res_dest['num_comensales']} pers.) no cabe en mesa {mesa_orig['codigo']} (max {cap_orig}).",
                )
            # Intercambio atomico
            conn.execute("DELETE FROM reserva_mesa WHERE id_reserva IN (?, ?)", (req.id_reserva_origen, req.id_reserva_destino))
            conn.execute("INSERT INTO reserva_mesa (id_reserva, id_mesa) VALUES (?, ?)", (req.id_reserva_origen, req.id_mesa_destino))
            conn.execute("INSERT INTO reserva_mesa (id_reserva, id_mesa) VALUES (?, ?)", (req.id_reserva_destino, req.id_mesa_origen))
            conn.execute("UPDATE reserva SET fijada_manualmente = 1 WHERE id_reserva IN (?, ?)", (req.id_reserva_origen, req.id_reserva_destino))
            conn.commit()
            return {"ok": True, "mensaje": f"Intercambio completado entre {mesa_orig['codigo']} y {mesa_dest['codigo']}"}

        # Mover a mesa libre
        conn.execute("DELETE FROM reserva_mesa WHERE id_reserva = ?", (req.id_reserva_origen,))
        conn.execute("INSERT INTO reserva_mesa (id_reserva, id_mesa) VALUES (?, ?)", (req.id_reserva_origen, req.id_mesa_destino))
        conn.execute("UPDATE reserva SET fijada_manualmente = 1 WHERE id_reserva = ?", (req.id_reserva_origen,))
        conn.commit()
        return {"ok": True, "mensaje": f"Reserva movida a mesa {mesa_dest['codigo']}"}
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
        reserva = conn.execute("SELECT * FROM reserva WHERE id_reserva = ?", (id_reserva,)).fetchone()
        if not reserva:
            raise HTTPException(status_code=404, detail="Reserva no encontrada.")
        assert_restaurant_owner(conn, int(reserva["id_restaurante"]), user)

        mesa = conn.execute(
            "SELECT m.*, c.id_restaurante FROM mesa m JOIN comedor c ON m.id_comedor = c.id_comedor WHERE m.id_mesa = ?",
            (req.id_mesa_destino,),
        ).fetchone()
        if not mesa or int(mesa["id_restaurante"]) != int(reserva["id_restaurante"]):
            raise HTTPException(status_code=404, detail="Mesa destino no pertenece a tu restaurante.")

        excede = int(mesa["capacidad_maxima"]) > 0 and int(reserva["num_comensales"]) > int(mesa["capacidad_maxima"])
        if excede and not req.forzar_aforo:
            return {
                "ok": False,
                "requiere_confirmacion": True,
                "aviso": f"Capacidad maxima de mesa {mesa['codigo']}: {mesa['capacidad_maxima']} pers. Estas asignando {reserva['num_comensales']}. ¿Forzar aforo?",
            }

        conn.execute("DELETE FROM reserva_mesa WHERE id_reserva = ?", (id_reserva,))
        conn.execute("INSERT INTO reserva_mesa (id_reserva, id_mesa) VALUES (?, ?)", (id_reserva, req.id_mesa_destino))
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
        reserva = conn.execute("SELECT * FROM reserva WHERE id_reserva = ?", (id_reserva,)).fetchone()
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
