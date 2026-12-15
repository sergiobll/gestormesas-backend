from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from database import DBConnection

FRANJAS_ESTANDAR = ["13:30", "14:00", "14:15", "14:30", "15:00", "15:15", "15:30"]


def parse_minutos(hora_str: str) -> int:
    h, m = map(int, hora_str.strip().split(":"))
    return h * 60 + m


def horas_solapan(hora1: str, hora2: str, duracion_turno: int, permite_remontes: bool) -> bool:
    if not permite_remontes:
        return True
    return abs(parse_minutos(hora1) - parse_minutos(hora2)) < duracion_turno


def _cargar_reservas_dia(conn: DBConnection, id_restaurante: int, fecha: str):
    return conn.execute(
        """
        SELECT r.*, rm.id_mesa, m.id_comedor
        FROM reserva r
        JOIN reserva_mesa rm ON r.id_reserva = rm.id_reserva
        JOIN mesa m ON rm.id_mesa = m.id_mesa
        WHERE r.id_restaurante = ? AND r.fecha = ? AND r.estado != 'CANCELADA'
        """,
        (id_restaurante, fecha),
    ).fetchall()


def _mesas_ocupadas_y_carga_sala(reservas_dia, comedor_row, hora_inicio: str, duracion_turno: int):
    ocupadas: Dict[int, set] = {}
    comensales_hora = set()
    for r in reservas_dia:
        if r["id_comedor"] != comedor_row["id_comedor"]:
            continue
        if r["hora_inicio"] == hora_inicio:
            comensales_hora.add((r["id_reserva"], r["num_comensales"]))
        if horas_solapan(r["hora_inicio"], hora_inicio, duracion_turno, bool(comedor_row["permite_remontes"])):
            ocupadas.setdefault(r["id_mesa"], set()).add(r["id_reserva"])
    total_sala_hora = sum(c for _, c in comensales_hora)
    return ocupadas, total_sala_hora


def asignar_reserva(
    conn: DBConnection,
    id_restaurante: int,
    nombre_cliente: str,
    telefono_cliente: str,
    fecha: str,
    hora_inicio: str,
    num_comensales: int,
    necesita_carro: bool = False,
    necesita_trona: bool = False,
    fijada_manualmente: bool = False,
    notas: str = "",
    id_usuario: Optional[int] = None,
    ahora_dt: Optional[datetime] = None,
    simular: bool = False,
    permitir_fecha_pasada: bool = False,
) -> Dict[str, Any]:
    """
    Motor de asignacion inteligente en 4 fases con bloqueo transaccional por restaurante.
    """
    if not simular:
        conn.lock_restaurant_tx(id_restaurante)

    # Validar formato de fecha y evitar reservas en dias ya pasados
    try:
        fecha_obj = datetime.strptime(fecha, "%Y-%m-%d").date()
    except ValueError:
        return {"ok": False, "error": "Formato de fecha invalido. Usa YYYY-MM-DD."}

    hoy_ref = ahora_dt.date() if ahora_dt else date.today()
    if not permitir_fecha_pasada and fecha_obj < hoy_ref:
        return {"ok": False, "error": "No se pueden crear reservas en fechas pasadas."}

    rest = conn.execute(
        "SELECT * FROM restaurante WHERE id_restaurante = ?", (id_restaurante,)
    ).fetchone()
    if not rest:
        return {"ok": False, "error": "Restaurante no encontrado."}

    # FASE 1: Cupo maximo de cocina en esa franja
    cocina_actual = int(
        conn.execute(
            """
            SELECT COALESCE(SUM(num_comensales), 0) AS total
            FROM reserva
            WHERE id_restaurante = ? AND fecha = ? AND hora_inicio = ? AND estado != 'CANCELADA'
            """,
            (id_restaurante, fecha, hora_inicio),
        ).fetchone()["total"]
    )

    if cocina_actual + num_comensales > rest["max_comensales_cocina"]:
        return {
            "ok": False,
            "error": f"Cupo maximo de cocina alcanzado a las {hora_inicio} ({cocina_actual}/{rest['max_comensales_cocina']}).",
        }

    # Lock-Time
    if ahora_dt is None:
        ahora_dt = datetime.now()
    try:
        dt_reserva = datetime.strptime(f"{fecha} {hora_inicio}", "%Y-%m-%d %H:%M")
        en_lock_time = (dt_reserva - ahora_dt) < timedelta(minutes=rest["minutos_lock_time"])
    except ValueError:
        en_lock_time = False

    comedores = conn.execute(
        "SELECT * FROM comedor WHERE id_restaurante = ? ORDER BY orden_prioridad ASC",
        (id_restaurante,),
    ).fetchall()
    reservas_dia = _cargar_reservas_dia(conn, id_restaurante, fecha)

    # FASE 2: Mesa individual optima o estirada
    mejor_individual = None
    for com in comedores:
        ocupadas, total_sala_hora = _mesas_ocupadas_y_carga_sala(
            reservas_dia, com, hora_inicio, rest["minutos_duracion_turno"]
        )
        if total_sala_hora + num_comensales > com["max_comensales_sala"]:
            continue

        mesas = conn.execute(
            "SELECT * FROM mesa WHERE id_comedor = ?", (com["id_comedor"],)
        ).fetchall()
        candidatas = []
        for m in mesas:
            if m["id_mesa"] in ocupadas:
                continue
            if necesita_carro and not m["admite_carro"]:
                continue
            if necesita_trona and not m["admite_trona"]:
                continue
            if m["capacidad_maxima"] >= num_comensales:
                usa_estirada = 0 if m["capacidad_base"] >= num_comensales else 1
                capacidad_ref = m["capacidad_base"] if usa_estirada == 0 else m["capacidad_maxima"]
                desperdicio = capacidad_ref - num_comensales
                candidatas.append((usa_estirada, desperdicio, m, com))
        if candidatas:
            candidatas.sort(key=lambda item: (item[0], item[1]))
            mejor_individual = candidatas[0]
            break

    if mejor_individual:
        _, _, mesa_sel, com_sel = mejor_individual
        id_res = None
        if not simular:
            id_res = conn.insert_returning_id(
                """
                INSERT INTO reserva
                (id_restaurante, id_usuario, nombre_cliente, telefono_cliente, fecha, hora_inicio,
                 num_comensales, necesita_carro, necesita_trona, fijada_manualmente, notas)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    id_restaurante, id_usuario, nombre_cliente, telefono_cliente, fecha, hora_inicio,
                    num_comensales, int(necesita_carro), int(necesita_trona), int(fijada_manualmente), notas,
                ),
                "id_reserva",
            )
            conn.execute(
                "INSERT INTO reserva_mesa (id_reserva, id_mesa) VALUES (?, ?)",
                (id_res, mesa_sel["id_mesa"]),
            )
            conn.commit()
        return {
            "ok": True,
            "id_reserva": id_res,
            "comedor": com_sel["nombre"],
            "mesas": [mesa_sel["codigo"]],
            "es_combo": False,
            "combo": None,
            "reubicaciones": [],
            "aviso": com_sel["texto_aviso"] if com_sel["requiere_aviso"] else None,
        }

    # FASE 3: Combos globales respetando ajuste y ranking de prioridad
    combos_candidatos = []
    for com in comedores:
        ocupadas, total_sala_hora = _mesas_ocupadas_y_carga_sala(
            reservas_dia, com, hora_inicio, rest["minutos_duracion_turno"]
        )
        if total_sala_hora + num_comensales > com["max_comensales_sala"]:
            continue

        combos = conn.execute(
            "SELECT * FROM combinacion WHERE id_comedor = ? AND capacidad_resultante >= ?",
            (com["id_comedor"], num_comensales),
        ).fetchall()

        for combo in combos:
            mesas_combo = conn.execute(
                """
                SELECT m.* FROM mesa m
                JOIN combinacion_mesa cm ON m.id_mesa = cm.id_mesa
                WHERE cm.id_combinacion = ?
                """,
                (combo["id_combinacion"],),
            ).fetchall()
            if not mesas_combo:
                continue
            if necesita_carro and not any(m["admite_carro"] for m in mesas_combo):
                continue
            if necesita_trona and not any(m["admite_trona"] for m in mesas_combo):
                continue
            if all(m["id_mesa"] not in ocupadas for m in mesas_combo):
                desperdicio = combo["capacidad_resultante"] - num_comensales
                sobredimensionado = 1 if desperdicio > 2 else 0
                combos_candidatos.append(
                    (sobredimensionado, combo["orden_prioridad"], desperdicio, com["orden_prioridad"], com, combo, mesas_combo)
                )

    if combos_candidatos:
        combos_candidatos.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
        _, _, _, _, com_sel, combo_sel, mesas_combo_sel = combos_candidatos[0]
        id_res = None
        if not simular:
            id_res = conn.insert_returning_id(
                """
                INSERT INTO reserva
                (id_restaurante, id_usuario, nombre_cliente, telefono_cliente, fecha, hora_inicio,
                 num_comensales, necesita_carro, necesita_trona, fijada_manualmente, notas)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    id_restaurante, id_usuario, nombre_cliente, telefono_cliente, fecha, hora_inicio,
                    num_comensales, int(necesita_carro), int(necesita_trona), int(fijada_manualmente), notas,
                ),
                "id_reserva",
            )
            for m in mesas_combo_sel:
                conn.execute(
                    "INSERT INTO reserva_mesa (id_reserva, id_mesa) VALUES (?, ?)",
                    (id_res, m["id_mesa"]),
                )
            conn.commit()
        return {
            "ok": True,
            "id_reserva": id_res,
            "comedor": com_sel["nombre"],
            "mesas": [m["codigo"] for m in mesas_combo_sel],
            "es_combo": True,
            "combo": combo_sel["nombre_combo"],
            "reubicaciones": [],
            "aviso": com_sel["texto_aviso"] if com_sel["requiere_aviso"] else None,
        }

    # FASE 4: Reubicacion dinamica en cascada (solo fuera de Lock-Time)
    if not en_lock_time:
        todas_mesas = conn.execute(
            """
            SELECT m.*, c.permite_remontes, c.nombre AS nombre_comedor
            FROM mesa m
            JOIN comedor c ON m.id_comedor = c.id_comedor
            WHERE c.id_restaurante = ?
            ORDER BY c.orden_prioridad ASC, m.capacidad_base ASC
            """,
            (id_restaurante,),
        ).fetchall()

        for com in comedores:
            ocupadas, total_sala_hora = _mesas_ocupadas_y_carga_sala(
                reservas_dia, com, hora_inicio, rest["minutos_duracion_turno"]
            )
            if total_sala_hora + num_comensales > com["max_comensales_sala"]:
                continue

            combos = conn.execute(
                """
                SELECT * FROM combinacion
                WHERE id_comedor = ? AND capacidad_resultante >= ?
                ORDER BY orden_prioridad ASC, capacidad_resultante ASC
                """,
                (com["id_comedor"], num_comensales),
            ).fetchall()

            for combo in combos:
                mesas_combo = conn.execute(
                    """
                    SELECT m.* FROM mesa m
                    JOIN combinacion_mesa cm ON m.id_mesa = cm.id_mesa
                    WHERE cm.id_combinacion = ?
                    """,
                    (combo["id_combinacion"],),
                ).fetchall()
                if not mesas_combo:
                    continue
                if necesita_carro and not any(m["admite_carro"] for m in mesas_combo):
                    continue
                if necesita_trona and not any(m["admite_trona"] for m in mesas_combo):
                    continue

                ids_combo = {m["id_mesa"] for m in mesas_combo}
                ids_bloqueantes = set()
                for m in mesas_combo:
                    if m["id_mesa"] in ocupadas:
                        ids_bloqueantes.update(ocupadas[m["id_mesa"]])
                if not ids_bloqueantes:
                    continue

                bloqueantes = []
                bloqueada_por_fija = False
                for id_b in ids_bloqueantes:
                    res_b = conn.execute(
                        "SELECT * FROM reserva WHERE id_reserva = ?", (id_b,)
                    ).fetchone()
                    if res_b["fijada_manualmente"]:
                        bloqueada_por_fija = True
                        break
                    bloqueantes.append(res_b)
                if bloqueada_por_fija:
                    continue

                plan_movimientos = []
                mesas_reservadas_temp = set(ids_combo)
                exito = True

                for res_b in bloqueantes:
                    mesa_destino = None
                    for cand in todas_mesas:
                        if cand["id_mesa"] in mesas_reservadas_temp:
                            continue
                        if res_b["necesita_carro"] and not cand["admite_carro"]:
                            continue
                        if res_b["necesita_trona"] and not cand["admite_trona"]:
                            continue
                        if cand["capacidad_maxima"] < res_b["num_comensales"]:
                            continue

                        conflicto = False
                        for r_ex in reservas_dia:
                            if r_ex["id_mesa"] == cand["id_mesa"] and r_ex["id_reserva"] != res_b["id_reserva"]:
                                if horas_solapan(
                                    r_ex["hora_inicio"],
                                    res_b["hora_inicio"],
                                    rest["minutos_duracion_turno"],
                                    bool(cand["permite_remontes"]),
                                ):
                                    conflicto = True
                                    break
                        if not conflicto:
                            mesa_destino = cand
                            break

                    if mesa_destino is None:
                        exito = False
                        break
                    mesas_reservadas_temp.add(mesa_destino["id_mesa"])
                    plan_movimientos.append((res_b, mesa_destino))

                if exito:
                    reubicaciones_log = [
                        f"Reserva #{rb['id_reserva']} ({rb['nombre_cliente']}) reubicada a {md['nombre_comedor']} · Mesa {md['codigo']}"
                        for rb, md in plan_movimientos
                    ]
                    id_res = None
                    if not simular:
                        for res_b, mesa_dest in plan_movimientos:
                            conn.execute(
                                "DELETE FROM reserva_mesa WHERE id_reserva = ?",
                                (res_b["id_reserva"],),
                            )
                            conn.execute(
                                "INSERT INTO reserva_mesa (id_reserva, id_mesa) VALUES (?, ?)",
                                (res_b["id_reserva"], mesa_dest["id_mesa"]),
                            )
                        id_res = conn.insert_returning_id(
                            """
                            INSERT INTO reserva
                            (id_restaurante, id_usuario, nombre_cliente, telefono_cliente, fecha, hora_inicio,
                             num_comensales, necesita_carro, necesita_trona, fijada_manualmente, notas)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                id_restaurante, id_usuario, nombre_cliente, telefono_cliente, fecha, hora_inicio,
                                num_comensales, int(necesita_carro), int(necesita_trona), int(fijada_manualmente), notas,
                            ),
                            "id_reserva",
                        )
                        for m in mesas_combo:
                            conn.execute(
                                "INSERT INTO reserva_mesa (id_reserva, id_mesa) VALUES (?, ?)",
                                (id_res, m["id_mesa"]),
                            )
                        conn.commit()
                    return {
                        "ok": True,
                        "id_reserva": id_res,
                        "comedor": com["nombre"],
                        "mesas": [m["codigo"] for m in mesas_combo],
                        "es_combo": True,
                        "combo": combo["nombre_combo"],
                        "reubicaciones": reubicaciones_log,
                        "aviso": com["texto_aviso"] if com["requiere_aviso"] else None,
                    }

    motivo = "No hay disponibilidad para esa hora y requisitos."
    if en_lock_time:
        motivo += " (Reubicacion automatica bloqueada por estar dentro del Lock-Time)."
    return {"ok": False, "error": motivo}


def consultar_disponibilidad(
    conn: DBConnection,
    id_restaurante: int,
    fecha: str,
    num_comensales: int,
    necesita_carro: bool = False,
    necesita_trona: bool = False,
) -> List[Dict[str, Any]]:
    disponibles = []
    for hora in FRANJAS_ESTANDAR:
        res = asignar_reserva(
            conn=conn,
            id_restaurante=id_restaurante,
            nombre_cliente="Simulacion",
            telefono_cliente="000",
            fecha=fecha,
            hora_inicio=hora,
            num_comensales=num_comensales,
            necesita_carro=necesita_carro,
            necesita_trona=necesita_trona,
            simular=True,
        )
        if res["ok"]:
            disponibles.append({"hora": hora, "aviso": res.get("aviso")})
    return disponibles
