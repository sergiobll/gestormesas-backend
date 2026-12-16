import os
import unittest
from collections import Counter
from datetime import datetime, timedelta
from database import get_connection, init_db
from algoritmo import asignar_reserva, natural_mesa_key
from security import hash_password, verify_password

TEST_DB = "test_v3_tmp.db"


class TestBackendV3(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB):
            os.remove(TEST_DB)
        init_db(sqlite_path=TEST_DB, seed=True)
        self.conn = get_connection(sqlite_path=TEST_DB)
        self.fecha_futura = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")
        self.ahora_ok = datetime.strptime(f"{self.fecha_futura} 10:00", "%Y-%m-%d %H:%M")

    def tearDown(self):
        self.conn.close()
        if os.path.exists(TEST_DB):
            os.remove(TEST_DB)

    def test_01_movilidad_reducida_y_bloqueo_mesa(self):
        # 2A y 4A no admiten movilidad reducida; 5A si (4/5)
        res = asignar_reserva(
            self.conn, 1, "MovRed", "600", self.fecha_futura, "14:00",
            num_comensales=4, necesita_movilidad_reducida=True, ahora_dt=self.ahora_ok
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["mesas"], ["5A"])

        # Si bloqueamos 1A, 3A y 5A con candado (bloqueada_algoritmo=1), no las toca
        self.conn.execute("UPDATE mesa SET bloqueada_algoritmo = 1 WHERE codigo IN ('1A', '3A', '5A')")
        self.conn.commit()
        res2 = asignar_reserva(
            self.conn, 1, "MovRed2", "601", self.fecha_futura, "14:00",
            num_comensales=4, necesita_movilidad_reducida=True, ahora_dt=self.ahora_ok
        )
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["comedor"], "Comedor B")

    def test_02_combos_ranking_y_cascada(self):
        r1 = asignar_reserva(self.conn, 1, "G1", "611", self.fecha_futura, "14:00", 8, ahora_dt=self.ahora_ok)
        r2 = asignar_reserva(self.conn, 1, "G2", "612", self.fecha_futura, "14:00", 8, ahora_dt=self.ahora_ok)
        self.assertEqual(r1["combo"], "67B")
        self.assertEqual(r2["combo"], "58B")

    def test_03_mesa_fija_elegida_y_aviso_aforo(self):
        mesa_4a = self.conn.execute("SELECT id_mesa FROM mesa WHERE codigo = '4A'").fetchone()["id_mesa"]
        # 4A tiene max 4 -> meter 6 sin forzar debe pedir confirmacion
        r_warn = asignar_reserva(
            self.conn, 1, "Grande", "622", self.fecha_futura, "14:00",
            num_comensales=6, id_mesa_fija=mesa_4a, forzar_aforo=False, ahora_dt=self.ahora_ok
        )
        self.assertFalse(r_warn["ok"])
        self.assertTrue(r_warn.get("requiere_confirmacion"))

        # Con forzar_aforo=True si entra
        r_ok = asignar_reserva(
            self.conn, 1, "Grande", "622", self.fecha_futura, "14:00",
            num_comensales=6, id_mesa_fija=mesa_4a, forzar_aforo=True, ahora_dt=self.ahora_ok
        )
        self.assertTrue(r_ok["ok"])
        self.assertEqual(r_ok["mesas"], ["4A"])

    def test_04_orden_natural_mesas(self):
        cods = ["10A", "2A", "1A", "1B", "10B", "2B"]
        orden = sorted(cods, key=lambda c: natural_mesa_key(1 if c.endswith("A") else 2, c[-1], c))
        self.assertEqual(orden, ["1A", "2A", "10A", "1B", "2B", "10B"])

    def test_05_puntuacion_cero_sin_resenas(self):
        id_u = self.conn.insert_returning_id(
            "INSERT INTO usuario (nombre, email, telefono, password_hash, rol) VALUES (?, ?, ?, ?, ?)",
            ("Nuevo", "nuevo@test.es", "600000", hash_password("123456"), "ADMIN"),
            "id_usuario",
        )
        id_r = self.conn.insert_returning_id(
            "INSERT INTO restaurante (id_propietario, nombre, direccion) VALUES (?, ?, ?)",
            (id_u, "Bar Nuevo", "Valladolid"),
            "id_restaurante",
        )
        row = self.conn.execute(
            "SELECT COALESCE(ROUND(AVG(puntuacion), 1), 0.0) AS media FROM resena WHERE id_restaurante = ?",
            (id_r,),
        ).fetchone()
        self.assertEqual(float(row["media"]), 0.0)


    def test_06_mismo_correo_admin_y_cliente(self):
        email = "compartido@test.es"
        id_a = self.conn.insert_returning_id(
            "INSERT INTO usuario (nombre, email, telefono, password_hash, rol) VALUES (?, ?, ?, ?, ?)",
            ("Sergio Admin", email, "600111222", hash_password("ClaveAdmin1"), "ADMIN"),
            "id_usuario",
        )
        id_c = self.conn.insert_returning_id(
            "INSERT INTO usuario (nombre, email, telefono, password_hash, rol) VALUES (?, ?, ?, ?, ?)",
            ("Sergio Cliente", email, "600111222", hash_password("ClaveCli1"), "CLIENTE"),
            "id_usuario",
        )
        self.assertNotEqual(id_a, id_c)
        # Intentar duplicar mismo email + mismo rol debe fallar
        with self.assertRaises(Exception):
            self.conn.insert_returning_id(
                "INSERT INTO usuario (nombre, email, telefono, password_hash, rol) VALUES (?, ?, ?, ?, ?)",
                ("Duplicado", email, "600111222", hash_password("OtraClave"), "CLIENTE"),
                "id_usuario",
            )


    def test_07_hora_pasada_hoy_rechazada(self):
        hoy_str = datetime.now().strftime("%Y-%m-%d")
        ahora_tarde = datetime.strptime(f"{hoy_str} 16:00", "%Y-%m-%d %H:%M")
        res = asignar_reserva(
            self.conn, 1, "Tarde", "600111222", hoy_str, "14:00", 4, ahora_dt=ahora_tarde
        )
        self.assertFalse(res["ok"])
        self.assertIn("ya ha pasado", res["error"].lower())

    def test_08_candado_solo_si_admin_lo_activa(self):
        mesa_4a = self.conn.execute("SELECT id_mesa FROM mesa WHERE codigo = '4A'").fetchone()["id_mesa"]
        r = asignar_reserva(
            self.conn, 1, "SinCandado", "600", self.fecha_futura, "14:00",
            num_comensales=4, id_mesa_fija=mesa_4a, fijada_manualmente=False, ahora_dt=self.ahora_ok
        )
        self.assertTrue(r["ok"])
        row = self.conn.execute("SELECT fijada_manualmente FROM reserva WHERE id_reserva = ?", (r["id_reserva"],)).fetchone()
        self.assertEqual(int(row["fijada_manualmente"]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
