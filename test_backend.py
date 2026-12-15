import os
import unittest
from datetime import datetime, timedelta
from database import get_connection, init_db
from algoritmo import asignar_reserva
from security import hash_password, verify_password

TEST_DB = "test_cloud_tmp.db"


class TestBackendCloud(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB):
            os.remove(TEST_DB)
        init_db(sqlite_path=TEST_DB, seed=True)
        self.conn = get_connection(sqlite_path=TEST_DB)
        self.fecha_futura = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")
        self.ahora_antes_lock = datetime.strptime(f"{self.fecha_futura} 10:00", "%Y-%m-%d %H:%M")
        self.ahora_en_lock = datetime.strptime(f"{self.fecha_futura} 13:30", "%Y-%m-%d %H:%M")

    def tearDown(self):
        self.conn.close()
        if os.path.exists(TEST_DB):
            os.remove(TEST_DB)

    def test_01_asignacion_optima_y_carrito(self):
        res = asignar_reserva(
            self.conn, 1, "Familia Carro", "600000001", self.fecha_futura, "14:00",
            num_comensales=4, necesita_carro=True, ahora_dt=self.ahora_antes_lock
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["comedor"], "Comedor A")
        self.assertEqual(res["mesas"], ["5A"])

    def test_02_capacidad_estirada(self):
        asignar_reserva(self.conn, 1, "R1", "601", self.fecha_futura, "14:00", 5, ahora_dt=self.ahora_antes_lock)
        asignar_reserva(self.conn, 1, "R2", "602", self.fecha_futura, "14:00", 6, ahora_dt=self.ahora_antes_lock)
        res = asignar_reserva(self.conn, 1, "R3 Estirada", "603", self.fecha_futura, "14:00", 5, ahora_dt=self.ahora_antes_lock)
        self.assertTrue(res["ok"])
        self.assertIn(res["mesas"][0], ["2A", "5A"])

    def test_03_ranking_prioridad_combos(self):
        r1 = asignar_reserva(self.conn, 1, "Grupo 1", "611", self.fecha_futura, "14:00", 8, ahora_dt=self.ahora_antes_lock)
        r2 = asignar_reserva(self.conn, 1, "Grupo 2", "612", self.fecha_futura, "14:00", 8, ahora_dt=self.ahora_antes_lock)
        self.assertEqual(r1["combo"], "Combo 6B+7B")
        self.assertEqual(r2["combo"], "Combo 5B+8B")

    def test_04_remontes_segundo_turno(self):
        r1 = asignar_reserva(self.conn, 1, "Turno 1", "621", self.fecha_futura, "14:00", 8, ahora_dt=self.ahora_antes_lock)
        r2 = asignar_reserva(self.conn, 1, "Turno 2", "622", self.fecha_futura, "15:45", 8, ahora_dt=self.ahora_antes_lock)
        self.assertEqual(r1["combo"], "Combo 6B+7B")
        self.assertEqual(r2["combo"], "Combo 6B+7B")

    def test_05_reubicacion_en_cascada(self):
        r_peq = asignar_reserva(self.conn, 1, "Pareja 1A", "631", self.fecha_futura, "14:00", 5, ahora_dt=self.ahora_antes_lock)
        self.assertEqual(r_peq["mesas"], ["1A"])
        r_grande = asignar_reserva(self.conn, 1, "Grupo 12", "632", self.fecha_futura, "14:00", 12, ahora_dt=self.ahora_antes_lock)
        self.assertTrue(r_grande["ok"])
        self.assertEqual(r_grande["combo"], "Combo 1A+3A")
        self.assertEqual(len(r_grande["reubicaciones"]), 1)

    def test_06_proteccion_mesa_fijada(self):
        asignar_reserva(self.conn, 1, "VIP", "641", self.fecha_futura, "14:00", 5, fijada_manualmente=True, ahora_dt=self.ahora_antes_lock)
        r_grande = asignar_reserva(self.conn, 1, "Grupo 12", "642", self.fecha_futura, "14:00", 12, ahora_dt=self.ahora_antes_lock)
        self.assertFalse(r_grande["ok"])

    def test_07_proteccion_lock_time(self):
        asignar_reserva(self.conn, 1, "Mesa 1A", "651", self.fecha_futura, "14:00", 5, ahora_dt=self.ahora_antes_lock)
        r_grande = asignar_reserva(self.conn, 1, "Tardio", "652", self.fecha_futura, "14:00", 12, ahora_dt=self.ahora_en_lock)
        self.assertFalse(r_grande["ok"])
        self.assertIn("Lock-Time", r_grande["error"])

    def test_08_cupo_cocina(self):
        asignar_reserva(self.conn, 1, "G1", "661", self.fecha_futura, "14:00", 12, ahora_dt=self.ahora_antes_lock)
        asignar_reserva(self.conn, 1, "G2", "662", self.fecha_futura, "14:00", 9, ahora_dt=self.ahora_antes_lock)
        asignar_reserva(self.conn, 1, "G3", "663", self.fecha_futura, "14:00", 8, ahora_dt=self.ahora_antes_lock)
        r_exc = asignar_reserva(self.conn, 1, "G4", "664", self.fecha_futura, "14:00", 6, ahora_dt=self.ahora_antes_lock)
        self.assertFalse(r_exc["ok"])
        self.assertIn("cocina", r_exc["error"].lower())

    def test_09_pbkdf2_salt_aleatorio(self):
        h1 = hash_password("Meson1234!")
        h2 = hash_password("Meson1234!")
        self.assertNotEqual(h1, h2)  # Salt distinto cada vez
        self.assertTrue(verify_password("Meson1234!", h1))
        self.assertFalse(verify_password("otra_clave", h1))

    def test_10_rechazar_fecha_pasada(self):
        res = asignar_reserva(
            self.conn, 1, "Pasado", "600", "2020-01-01", "14:00", 4, ahora_dt=self.ahora_antes_lock
        )
        self.assertFalse(res["ok"])
        self.assertIn("pasadas", res["error"].lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)
