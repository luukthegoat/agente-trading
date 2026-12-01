import os
import tempfile
import unittest
from unittest import mock

from agente.cartera import Cartera
from agente.config import Config
from agente.estrategia import Orden, salidas_obligatorias, validar
from agente.motor import Motor
from agente.mercado import Mercado
from agente.storage import Storage


def cfg_test():
    c = Config()
    c.modo_decision = "reglas"
    c.fuente_precios = "sintetico"
    return c


class TestCartera(unittest.TestCase):
    def test_compra_y_venta_con_comisiones(self):
        c = Cartera(1000)
        c.comprar("d", "AAA", 200, 10, "", "t")
        self.assertAlmostEqual(c.efectivo, 799)  # 200 + 1 € de comisión mínima
        self.assertAlmostEqual(c.posiciones["AAA"].cantidad, 20)
        op = c.vender("d", "AAA", 20, 11, "", "t")
        self.assertNotIn("AAA", c.posiciones)
        self.assertAlmostEqual(op.pnl, 220 - 1 - 201)
        self.assertAlmostEqual(c.efectivo, 799 + 219)

    def test_no_compra_sin_efectivo(self):
        with self.assertRaises(ValueError):
            Cartera(100).comprar("d", "AAA", 100, 10, "", "t")


class TestRiesgo(unittest.TestCase):
    def test_limita_peso_y_efectivo(self):
        cfg = cfg_test()
        c = Cartera(1000)
        validas, _ = validar([Orden("AAA", "compra", importe=900)], c, {"AAA": 10}, cfg)
        self.assertEqual(len(validas), 1)
        self.assertLessEqual(validas[0].importe, 250)

    def test_rechaza_venta_sin_posicion_y_simbolo_desconocido(self):
        cfg = cfg_test()
        validas, rechazos = validar([Orden("AAA", "venta", fraccion=1), Orden("ZZZ", "compra", importe=100)],
                                    Cartera(1000), {"AAA": 10}, cfg)
        self.assertEqual(validas, [])
        self.assertEqual(len(rechazos), 2)

    def test_stop_loss_y_take_profit_una_vez(self):
        cfg = cfg_test()
        c = Cartera(1000)
        c.comprar("d", "AAA", 200, 10, "", "t")
        c.comprar("d", "BBB", 200, 10, "", "t")
        ords = {o.simbolo: o for o in salidas_obligatorias(c, {"AAA": 9.0, "BBB": 12.5}, cfg)}
        self.assertEqual(ords["AAA"].fraccion, 1.0)
        self.assertEqual(ords["BBB"].fraccion, 0.5)
        c.vender("d", "BBB", c.posiciones["BBB"].cantidad / 2, 12.5, "", "t")
        self.assertEqual(salidas_obligatorias(c, {"AAA": 10, "BBB": 12.5}, cfg), [])

    def test_venta_parcial_pequena_pasa_a_total(self):
        cfg = cfg_test()
        c = Cartera(1000)
        c.comprar("d", "AAA", 40, 10, "", "t")
        validas, _ = validar([Orden("AAA", "venta", fraccion=0.5)], c, {"AAA": 10}, cfg)
        self.assertEqual(validas[0].fraccion, 1.0)


class TestMotor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = cfg_test()
        self.cfg.db_path = os.path.join(self.tmp, "t.db")

    def test_simulacion_completa_respeta_limites(self):
        m = Motor(self.cfg)
        for _ in range(150):
            m.ciclo()
            precios = m.mercado.precios()
            total = m.cartera.valor_total(precios)
            self.assertGreaterEqual(m.cartera.efectivo, -1e-6)
            for p in m.cartera.posiciones.values():
                self.assertGreater(p.cantidad, 0)
        r = m.resumen()
        self.assertEqual(r["ciclos"], 150)
        self.assertGreater(len(m.storage.historial()), 100)
        self.assertGreater(total, 0)

    def test_estado_persiste(self):
        m = Motor(self.cfg)
        for _ in range(30):
            m.ciclo()
        valor = m.resumen()["valor_total"]
        m2 = Motor(self.cfg, storage=Storage(self.cfg.db_path))
        self.assertEqual(m2.ciclos, 30)
        self.assertAlmostEqual(m2.resumen()["valor_total"], valor, places=2)

    def test_fallo_de_claude_usa_reglas(self):
        self.cfg.modo_decision = "claude"
        m = Motor(self.cfg)
        roto = mock.Mock(nombre="claude")
        roto.decidir.side_effect = RuntimeError("sin red")
        m.claude = roto
        self.assertTrue(m.ciclo()["ok"])
        self.assertIn("sin red", m.error_claude)


class TestMercado(unittest.TestCase):
    def test_sintetico_alineado_en_eur(self):
        mk = Mercado(["AAA", "BBB"], fuente="sintetico")
        mk.cargar()
        self.assertEqual(len(mk.matriz["AAA"]), len(mk.fechas))
        self.assertTrue(all(v > 0 for v in mk.precios().values()))

    def test_auto_cae_a_sintetico_sin_red(self):
        with mock.patch("agente.mercado._descargar_yahoo", side_effect=OSError("bloqueado")):
            mk = Mercado(["AAA"], fuente="auto")
            mk.cargar()
        self.assertEqual(mk.fuentes()["AAA"], "sintetico")
        self.assertTrue(mk.avisos)


if __name__ == "__main__":
    unittest.main()
