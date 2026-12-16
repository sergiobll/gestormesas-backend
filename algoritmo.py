import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from database import DBConnection

FRANJAS_ESTANDAR = ["13:30", "14:00", "14:15", "14:30", "15:00", "15:15", "15:30"]


def natural_mesa_key(comedor_prioridad: int, comedor_nombre: str, codigo: str) -> Tuple:
    """Ordena mesas por comedor y orden natural numerico: 1A, 2A... 10A, 1B..."""
    m = re.match(r"^(\d+)(.*)$", codigo.strip())
    if m:
        return (comedor_prioridad, comedor_nombre.lower(), 0, int(m.group(1)), m.group(2).lower())
    return (comedor_prioridad, comedor_nombre.lower(), 1, 0, codigo.lower())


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


def _mesa_es_valida_algoritmo(m, num_comensales: int, carro: bool, trona: bool, mov_reducida: bool) -> bool:
    if int(m["capacidad_maxima"]) <= 0:
        return False  # Mesa sin configurar (0 personas)
    if int(m.get("bloqueada_algoritmo", 0)):
        return False  # Mesa con candado fijado por el admin
    if carro and not int(m["admite_carro"]):
        return False
    if trona and not int(m["admite_trona"]):
        return False
    if mov_reducida and not int(m.get("admite_movilidad_reducida", 1)):
        return False
    cap_min = int(m.get("capacidad_minima", 0))
    if cap_min > 0 and num_comensales < cap_min:
        return False
    return int(m["capacidad_maxima"]) >= num_comensales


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
    necesita_movilidad_reducida: bool = False,
    fijada_manualmente: bool = False,
    notas: str = "",
    id_usuario: Optional[int] = None,
    id_mesa_fija: Optional[int] = None,
    forzar_aforo: bool = False,
    ahora_dt: Optional[datetime] = None,
    simular: bool = False,
    permitir_fecha_pasada: bool = False,
) -> Dict[str, Any]:
    if not simular:
        conn.lock_restaurant_tx(id_restaurante)

    try:
        fecha_obj = datetime.strptime(fecha, "%Y-%m-%d").date()
    except ValueError:
        return {"ok": False, "error": "Formato de fecha invalido. Usa YYYY-MM-DD."}

    if ahora_dt is None:
        ahora_dt = datetime.now()
    hoy_ref = ahora_dt.date()
    if not permitir_fecha_pasada and fecha_obj < hoy_ref:
        return {"ok": False, "error": "No se pueden crear reservas en fechas pasadas."}
    try:
        dt_reserva_check = datetime.strptime(f"{fecha} {hora_inicio}", "%Y-%m-%d %H:%M")
        if not permitir_fecha_pasada and fecha_obj == hoy_ref and dt_reserva_check <= ahora_dt:
            return {"ok": False, "error": f"La hora {hora_inicio} ya ha pasado para hoy. Elige otra hora o mañana."}
    except ValueError:
        return {"ok": False, "error": "Formato de hora invalido."}

    rest = conn.execute(
        "SELECT * FROM restaurante WHERE id_restaurante = ?", (id_restaurante,)
    ).fetchone()
    if not rest:
        return {"ok": False, "error": "Restaurante no encontrado."}
    rest = dict(rest)

    # MODO MESA FIJA ELEGIDA POR EL ADMIN (desplegable de mesas o boton Reservar mesa en Mapa 2D)
    if id_mesa_fija is not None:
        mesa_row = conn.execute(
            """
            SELECT m.*, c.nombre AS nombre_comedor, c.id_restaurante, c.permite_remontes
            FROM mesa m
            JOIN comedor c ON m.id_comedor = c.id_comedor
            WHERE m.id_mesa = ?
            """,
            (id_mesa_fija,),
        ).fetchone()
        if not mesa_row or int(mesa_row["id_restaurante"]) != id_restaurante:
            return {"ok": False, "error": "La mesa seleccionada no pertenece a este restaurante."}

        # Comprobar solapamiento en esa mesa
        reservas_dia = _cargar_reservas_dia(conn, id_restaurante, fecha)
        for r_ex in reservas_dia:
            if int(r_ex["id_mesa"]) == id_mesa_fija:
                if horas_solapan(r_ex["hora_inicio"], hora_inicio, rest["minutos_duracion_turno"], bool(mesa_row["permite_remontes"])):
                    return {"ok": False, "error": f"La mesa {mesa_row['codigo']} ya esta ocupada a las {r_ex['hora_inicio']}."}

        cap_max = int(mesa_row["capacidad_maxima"])
        excede = cap_max > 0 and num_comensales > cap_max
        if excede and not forzar_aforo:
            return {
                "ok": False,
                "requiere_confirmacion": True,
                "error": f"La mesa {mesa_row['codigo']} tiene capacidad maxima de {cap_max} personas y estas asignando {num_comensales}. ¿Forzar aforo?",
            }

        id_res = None
        if not simular:
            id_res = conn.insert_returning_id(
                """
                INSERT INTO reserva
                (id_restaurante, id_usuario, nombre_cliente, telefono_cliente, fecha, hora_inicio,
                 num_comensales, necesita_carro, necesita_trona, necesita_movilidad_reducida,
                 fijada_manualmente, aforo_forzado, notas)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    id_restaurante, id_usuario, nombre_cliente, telefono_cliente, fecha, hora_inicio,
                    num_comensales, int(necesita_carro), int(necesita_trona), int(necesita_movilidad_reducida),
                    int(fijada_manualmente), int(excede), notas,
                ),
                "id_reserva",
            )
            conn.execute(
                "INSERT INTO reserva_mesa (id_reserva, id_mesa) VALUES (?, ?)",
                (id_res, id_mesa_fija),
            )
            conn.commit()
        return {
            "ok": True,
            "id_reserva": id_res,
            "comedor": mesa_row["nombre_comedor"],
            "mesas": [mesa_row["codigo"]],
            "es_combo": False,
            "combo": None,
            "reubicaciones": [],
            "aviso": rest.get("aviso_reserva") or None,
        }

    # FASE 1: Cupo maximo de cocina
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
    if not comedores:
        return {"ok": False, "error": "Este restaurante aun no tiene comedores ni mesas configuradas."}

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
            m_dict = dict(m)
            if m_dict["id_mesa"] in ocupadas:
                continue
            if not _mesa_es_valida_algoritmo(m_dict, num_comensales, necesita_carro, necesita_trona, necesita_movilidad_reducida):
                continue
            cap_base = int(m_dict["capacidad_base"]) or int(m_dict["capacidad_maxima"])
            usa_estirada = 0 if cap_base >= num_comensales else 1
            capacidad_ref = cap_base if usa_estirada == 0 else int(m_dict["capacidad_maxima"])
            desperdicio = capacidad_ref - num_comensales
            candidatas.append((usa_estirada, desperdicio, m_dict, com))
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
                 num_comensales, necesita_carro, necesita_trona, necesita_movilidad_reducida,
                 fijada_manualmente, notas)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    id_restaurante, id_usuario, nombre_cliente, telefono_cliente, fecha, hora_inicio,
                    num_comensales, int(necesita_carro), int(necesita_trona), int(necesita_movilidad_reducida),
                    int(fijada_manualmente), notas,
                ),
                "id_reserva",
            )
            conn.execute(
                "INSERT INTO reserva_mesa (id_reserva, id_mesa) VALUES (?, ?)",
                (id_res, mesa_sel["id_mesa"]),
            )
            conn.commit()
        aviso_final = com_sel["texto_aviso"] if com_sel["requiere_aviso"] else (rest.get("aviso_reserva") or None)
        return {
            "ok": True,
            "id_reserva": id_res,
            "comedor": com_sel["nombre"],
            "mesas": [mesa_sel["codigo"]],
            "es_combo": False,
            "combo": None,
            "reubicaciones": [],
            "aviso": aviso_final or None,
        }

    # FASE 3: Combos globales por ajuste y ranking de prioridad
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
            c_dict = dict(combo)
            if int(c_dict.get("capacidad_minima", 0)) > num_comensales:
                continue
            mesas_combo = [dict(x) for x in conn.execute(
                """
                SELECT m.* FROM mesa m
                JOIN combinacion_mesa cm ON m.id_mesa = cm.id_mesa
                WHERE cm.id_combinacion = ?
                """,
                (c_dict["id_combinacion"],),
            ).fetchall()]
            if not mesas_combo:
                continue
            if any(int(m.get("bloqueada_algoritmo", 0)) for m in mesas_combo):
                continue
            if necesita_carro and not any(int(m["admite_carro"]) for m in mesas_combo):
                continue
            if necesita_trona and not any(int(m["admite_trona"]) for m in mesas_combo):
                continue
            if necesita_movilidad_reducida and not any(int(m.get("admite_movilidad_reducida", 1)) for m in mesas_combo):
                continue
            if all(m["id_mesa"] not in ocupadas for m in mesas_combo):
                desperdicio = int(c_dict["capacidad_resultante"]) - num_comensales
                sobredimensionado = 1 if desperdicio > 2 else 0
                combos_candidatos.append(
                    (sobredimensionado, int(c_dict["orden_prioridad"]), desperdicio, int(com["orden_prioridad"]), com, c_dict, mesas_combo)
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
                 num_comensales, necesita_carro, necesita_trona, necesita_movilidad_reducida,
                 fijada_manualmente, notas)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    id_restaurante, id_usuario, nombre_cliente, telefono_cliente, fecha, hora_inicio,
                    num_comensales, int(necesita_carro), int(necesita_trona), int(necesita_movilidad_reducida),
                    int(fijada_manualmente), notas,
                ),
                "id_reserva",
            )
            for m in mesas_combo_sel:
                conn.execute(
                    "INSERT INTO reserva_mesa (id_reserva, id_mesa) VALUES (?, ?)",
                    (id_res, m["id_mesa"]),
                )
            conn.commit()
        aviso_final = com_sel["texto_aviso"] if com_sel["requiere_aviso"] else (rest.get("aviso_reserva") or None)
        return {
            "ok": True,
            "id_reserva": id_res,
            "comedor": com_sel["nombre"],
            "mesas": [m["codigo"] for m in mesas_combo_sel],
            "es_combo": True,
            "combo": combo_sel["nombre_combo"],
            "reubicaciones": [],
            "aviso": aviso_final or None,
        }

    # FASE 4: Reubicacion dinamica en cascada
    if not en_lock_time:
        todas_mesas = [dict(x) for x in conn.execute(
            """
            SELECT m.*, c.permite_remontes, c.nombre AS nombre_comedor
            FROM mesa m
            JOIN comedor c ON m.id_comedor = c.id_comedor
            WHERE c.id_restaurante = ?
            ORDER BY c.orden_prioridad ASC, m.capacidad_base ASC
            """,
            (id_restaurante,),
        ).fetchall()]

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
                c_dict = dict(combo)
                if int(c_dict.get("capacidad_minima", 0)) > num_comensales:
                    continue
                mesas_combo = [dict(x) for x in conn.execute(
                    """
                    SELECT m.* FROM mesa m
                    JOIN combinacion_mesa cm ON m.id_mesa = cm.id_mesa
                    WHERE cm.id_combinacion = ?
                    """,
                    (c_dict["id_combinacion"],),
                ).fetchall()]
                if not mesas_combo:
                    continue
                if any(int(m.get("bloqueada_algoritmo", 0)) for m in mesas_combo):
                    continue
                if necesita_carro and not any(int(m["admite_carro"]) for m in mesas_combo):
                    continue
                if necesita_trona and not any(int(m["admite_trona"]) for m in mesas_combo):
                    continue
                if necesita_movilidad_reducida and not any(int(m.get("admite_movilidad_reducida", 1)) for m in mesas_combo):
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
                    res_b = dict(conn.execute(
                        "SELECT * FROM reserva WHERE id_reserva = ?", (id_b,)
                    ).fetchone())
                    if int(res_b["fijada_manualmente"]):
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
                        if not _mesa_es_valida_algoritmo(
                            cand,
                            int(res_b["num_comensales"]),
                            bool(res_b["necesita_carro"]),
                            bool(res_b["necesita_trona"]),
                            bool(res_b.get("necesita_movilidad_reducida", 0)),
                        ):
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
                             num_comensales, necesita_carro, necesita_trona, necesita_movilidad_reducida,
                             fijada_manualmente, notas)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                id_restaurante, id_usuario, nombre_cliente, telefono_cliente, fecha, hora_inicio,
                                num_comensales, int(necesita_carro), int(necesita_trona), int(necesita_movilidad_reducida),
                                int(fijada_manualmente), notas,
                            ),
                            "id_reserva",
                        )
                        for m in mesas_combo:
                            conn.execute(
                                "INSERT INTO reserva_mesa (id_reserva, id_mesa) VALUES (?, ?)",
                                (id_res, m["id_mesa"]),
                            )
                        conn.commit()
                    aviso_final = com["texto_aviso"] if com["requiere_aviso"] else (rest.get("aviso_reserva") or None)
                    return {
                        "ok": True,
                        "id_reserva": id_res,
                        "comedor": com["nombre"],
                        "mesas": [m["codigo"] for m in mesas_combo],
                        "es_combo": True,
                        "combo": c_dict["nombre_combo"],
                        "reubicaciones": reubicaciones_log,
                        "aviso": aviso_final or None,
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
    necesita_movilidad_reducida: bool = False,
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
            necesita_movilidad_reducida=necesita_movilidad_reducida,
            simular=True,
        )
        if res["ok"]:
            disponibles.append({"hora": hora, "aviso": res.get("aviso")})
    return disponibles
