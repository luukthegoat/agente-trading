import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest import mock
from zoneinfo import ZoneInfo

from agente import horario
from agente.broker import BrokerSimulado
from agente.cartera import Cartera
from agente.config import Config
from agente.estrategia import Orden, salidas_obligatorias, validar
from agente.claude_agente import ESQUEMA, limpiar_valoraciones
from agente.estrategia import EstrategiaReglas
from agente.motor import Motor
from agente.noticias import Noticias, extraer_texto, mencion, seleccionar, termino_busqueda
from agente.mercado import Mercado, _parsear_yahoo
from agente.storage import Storage


def cfg_test():
    c = Config()
    c.modo_decision = "reglas"
    c.fuente_precios = "sintetico"
    c.modo_mercado = "replay"
    c.noticias = False   # los tests no salen a internet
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

    def test_fallo_de_claude_no_opera_con_reglas(self):
        self.cfg.modo_decision = "claude"
        m = Motor(self.cfg)
        roto = mock.Mock(nombre="claude")
        roto.decidir.side_effect = RuntimeError("sin red")
        m.claude = roto
        m.reglas.decidir = mock.Mock(side_effect=AssertionError("las reglas no deben decidir"))
        self.assertTrue(m.ciclo()["ok"])
        self.assertIn("sin red", m.error_claude)
        self.assertEqual(m.storage.operaciones(), [])
        self.assertIn("no se opera", m.storage.decisiones()[0]["razonamiento"])

    def test_con_claude_solo_decide_claude(self):
        self.cfg.modo_decision = "claude"
        self.cfg.claude_modo = "ciclos"
        self.cfg.claude_cada = 3
        m = Motor(self.cfg)
        m.claude = mock.Mock(nombre="claude")
        m.claude.decidir.return_value = ([], "nada")
        m.reglas.decidir = mock.Mock(side_effect=AssertionError("las reglas no deben decidir"))
        for _ in range(7):
            m.ciclo()
        self.assertEqual(m.claude.decidir.call_count, 3)  # ciclos 1, 4 y 7

    def test_claude_decide_nada_mas_arrancar(self):
        self.cfg.modo_decision = "claude"
        self.cfg.claude_modo = "ciclos"
        self.cfg.claude_cada = 5
        m = Motor(self.cfg)
        m.claude = mock.Mock(nombre="claude")
        m.claude.decidir.return_value = ([], "nada")
        for _ in range(2):
            m.ciclo()  # ciclo 1: turno de Claude; ciclo 2: no
        self.assertEqual(m.claude.decidir.call_count, 1)
        # Al reiniciar el servidor el contador de ciclos sigue en 2, pero a Claude le toca ya
        m2 = Motor(self.cfg, storage=Storage(self.cfg.db_path))
        self.assertEqual(m2.ciclos, 2)
        m2.claude = mock.Mock(nombre="claude")
        m2.claude.decidir.return_value = ([], "nada")
        m2.ciclo()
        self.assertEqual(m2.claude.decidir.call_count, 1)
        for _ in range(4):
            m2.ciclo()
        self.assertEqual(m2.claude.decidir.call_count, 1)  # siguiente turno, 5 ciclos después
        m2.ciclo()
        self.assertEqual(m2.claude.decidir.call_count, 2)

    def test_limite_de_operaciones_al_dia(self):
        self.cfg.max_ops_dia = 4
        m = Motor(self.cfg)
        simbolos = m.mercado.simbolos[:6]
        m.reglas.decidir = lambda ctx, c, cfg: ([Orden(s, "compra", importe=60, motivo="x") for s in simbolos], "")
        m.ciclo()
        self.assertEqual(len(m.storage.operaciones()), 4)
        self.assertIn("operaciones al día", " ".join(m.storage.decisiones()[0]["rechazos"]))

    def test_dias_minimos_antes_de_vender(self):
        self.cfg.min_dias_posicion = 5  # días naturales: la sesión siguiente nunca está a 5 o más
        m = Motor(self.cfg)
        s = m.mercado.simbolos[0]
        m.reglas.decidir = lambda ctx, c, cfg: ([Orden(s, "compra", importe=100, motivo="x")], "")
        m.ciclo()
        self.assertIn(s, m.cartera.posiciones)
        m.reglas.decidir = lambda ctx, c, cfg: ([Orden(s, "venta", fraccion=1.0, motivo="y")], "")
        m.ciclo()  # sesión siguiente: aún no se puede vender
        self.assertIn(s, m.cartera.posiciones)
        self.assertIn("mínimo 5", " ".join(m.storage.decisiones()[0]["rechazos"]))
        for _ in range(6):
            m.ciclo()
        self.assertNotIn(s, m.cartera.posiciones)
        self.assertNotIn(s, m.apertura)


class TestMemoriaYComparacion(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = cfg_test()
        self.cfg.db_path = os.path.join(self.tmp, "t.db")
        self.cfg.modo_decision = "claude"
        self.cfg.claude_cada = 1

    def test_claude_recibe_sus_decisiones_anteriores(self):
        m = Motor(self.cfg)
        s = m.mercado.simbolos[0]
        vistos = []

        def decidir(ctx, cartera, cfg):
            vistos.append(ctx)
            if len(vistos) == 1:
                return [Orden(s, "compra", importe=100, motivo="entrada")], "Plan: mantener una semana"
            return [], "sigo el plan"
        m.claude = mock.Mock(nombre="claude")
        m.claude.decidir.side_effect = decidir
        m.ciclo()
        m.ciclo()
        mem = vistos[1]["memoria"]
        self.assertIn("Plan: mantener una semana", mem["tus_decisiones_recientes"][0]["razonamiento"])
        self.assertEqual(vistos[1]["motivo_consulta"], ["nueva sesión"])
        self.assertEqual(mem["tus_decisiones_recientes"][0]["ejecutadas"], [f"compra {s} 100 $"])
        self.assertEqual(mem["operaciones_recientes"][0]["simbolo"], s)
        self.assertIn("dias_en_cartera", vistos[1]["posiciones"][s])

    def test_cartera_paralela_solo_reglas(self):
        m = Motor(self.cfg)
        m.claude = mock.Mock(nombre="claude")
        m.claude.decidir.return_value = ([], "no opero")
        for _ in range(80):
            m.ciclo()
        self.assertEqual(m.storage.operaciones(), [])          # el agente no ha operado
        self.assertGreater(m.stats_sombra["n"], 0)             # la paralela sí, con reglas
        self.assertNotEqual(m.sombra.cartera.efectivo, m.cartera.efectivo)
        c = m.comparacion()
        self.assertTrue(c["claude_activo"])
        self.assertEqual(c["agente"]["rentabilidad"], 0)
        self.assertIsNotNone(c["reglas"]["sharpe"])
        self.assertEqual(c["reglas"]["operaciones"], m.stats_sombra["n"])
        # Cada cartera tiene sus propias operaciones, decisiones y resumen
        ops_reglas = m.storage.operaciones(cuenta="reglas")
        self.assertEqual(len(ops_reglas), m.stats_sombra["n"])
        self.assertTrue(all(o["decisor"] in ("reglas", "riesgo") for o in ops_reglas))
        self.assertTrue(m.storage.decisiones(cuenta="reglas"))
        self.assertTrue(all(d["decisor"] == "claude" for d in m.storage.decisiones(cuenta="agente")))
        self.assertEqual(m.memoria()["operaciones_recientes"], [])   # Claude no ve las de las reglas
        r = m.resumen("reglas")
        self.assertEqual(r["cuenta"], "reglas")
        self.assertAlmostEqual(r["efectivo"], round(m.sombra.cartera.efectivo, 2))
        self.assertEqual(r["operaciones"]["n"], len(ops_reglas))
        self.assertEqual(m.resumen()["operaciones"]["n"], 0)
        self.assertEqual(set(r["carteras"]), {"agente", "reglas"})
        # La cartera paralela persiste
        m2 = Motor(self.cfg, storage=Storage(self.cfg.db_path))
        self.assertAlmostEqual(m2.sombra.cartera.efectivo, m.sombra.cartera.efectivo)
        self.assertEqual(m2.stats_sombra, m.stats_sombra)

    def test_base_anterior_crea_paralela_como_copia(self):
        self.cfg.modo_decision = "reglas"
        m = Motor(self.cfg)
        for _ in range(60):
            m.ciclo()
        m.storage._x("DELETE FROM estado WHERE clave IN ('sombra','sombra_desde','stats_sombra')")
        m2 = Motor(self.cfg, storage=Storage(self.cfg.db_path))
        self.assertAlmostEqual(m2.sombra.cartera.efectivo, m2.cartera.efectivo)
        self.assertEqual(set(m2.sombra.cartera.posiciones), set(m2.cartera.posiciones))
        self.assertIsNot(m2.sombra.cartera.posiciones, m2.cartera.posiciones)

    def test_base_anterior_migra_columna_cuenta(self):
        import sqlite3
        ruta = os.path.join(self.tmp, "vieja.db")
        con = sqlite3.connect(ruta)
        con.executescript("""
            CREATE TABLE operaciones (id INTEGER PRIMARY KEY, fecha TEXT, simbolo TEXT, accion TEXT, cantidad REAL,
              precio REAL, importe REAL, comision REAL, motivo TEXT, decisor TEXT, pnl REAL);
            CREATE TABLE decisiones (id INTEGER PRIMARY KEY, fecha TEXT, decisor TEXT, razonamiento TEXT,
              ordenes TEXT, rechazos TEXT);
            INSERT INTO operaciones (fecha,simbolo,accion,cantidad,precio,importe,comision,motivo,decisor,pnl)
              VALUES ('2026-12-01','AAPL','compra',1,200,200,1,'x','reglas',NULL);
            INSERT INTO decisiones (fecha,decisor,razonamiento,ordenes,rechazos) VALUES ('2026-12-01','reglas','r','[]','[]');
        """)
        con.commit()
        con.close()
        st = Storage(ruta)
        self.assertEqual(len(st.operaciones(cuenta="agente")), 1)
        self.assertEqual(st.operaciones(cuenta="reglas"), [])
        self.assertEqual(len(st.decisiones(cuenta="agente")), 1)

    def test_api_rechaza_cuenta_desconocida(self):
        from fastapi import HTTPException
        from app import server
        with self.assertRaises(HTTPException):
            server._cuenta("otra")
        self.assertEqual(server._cuenta("reglas"), "reglas")

    def test_metricas(self):
        from agente.metricas import metricas
        serie = [(f"2026-01-{d:02d}", v) for d, v in zip(range(1, 9), [100, 102, 101, 104, 103, 106, 105, 108])]
        r = metricas(serie)
        self.assertAlmostEqual(r["rentabilidad"], 0.08)
        self.assertAlmostEqual(r["max_drawdown"], 101 / 102 - 1, places=4)
        self.assertGreater(r["sharpe"], 0)
        self.assertEqual(r["dias"], 8)
        # Varios valores el mismo día (modo real): cuenta el último del día
        self.assertEqual(metricas([("2026-01-01 10:00", 100), ("2026-01-01 16:00", 101)])["dias"], 1)
        self.assertIsNone(metricas([("2026-01-01", 100)])["rentabilidad"])


class TestConsultasPorEventos(unittest.TestCase):
    """Claude se consulta cuando pasa algo, no a intervalos fijos."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = cfg_test()
        self.cfg.db_path = os.path.join(self.tmp, "t.db")
        self.cfg.modo_decision = "claude"
        self.m = Motor(self.cfg)
        self.s = self.m.mercado.simbolos[0]
        self.abiertos = {s: True for s in self.m.mercado.simbolos}
        self.ind = {s: self.m.indicadores(s) for s in self.m.mercado.simbolos}
        self.precios = self.m.mercado.precios()

    def motivos(self, precios=None):
        return self.m.motivos_claude(self.abiertos, self.ind, precios or self.precios)

    def consultar(self, precios=None):
        self.m._registrar_consulta(self.abiertos, self.ind, precios or self.precios)

    def test_sin_novedades_no_consulta(self):
        self.assertEqual(self.motivos(), ["primera consulta tras arrancar"])
        self.consultar()
        self.assertEqual(self.motivos(), [])

    def test_movimiento_fuerte(self):
        self.consultar()
        p = dict(self.precios)
        p[self.s] *= 1.01
        self.assertEqual(self.motivos(p), [])
        p[self.s] = self.precios[self.s] * 0.97
        self.assertEqual(self.motivos(p), [f"{self.s} se ha movido -3.0% desde la última consulta"])

    def test_apertura_de_bolsa(self):
        self.abiertos = {s: s.endswith(".MC") for s in self.abiertos}
        self.consultar()
        self.abiertos = {s: True for s in self.abiertos}
        self.assertIn("abre la bolsa de Nueva York", self.motivos())

    def test_cerca_del_stop_loss_avisa_una_vez(self):
        from agente.cartera import Posicion
        self.consultar()
        self.m.cartera.posiciones[self.s] = Posicion(1.0, self.precios[self.s] / 0.93)  # -7 %
        self.assertEqual(self.motivos(), [f"{self.s} cerca del stop-loss (-7.0%)"])
        self.consultar()
        self.assertEqual(self.motivos(), [])  # ya se le avisó

    def test_cambio_de_tendencia(self):
        self.consultar()
        t = self.ind[self.s]["tendencia"]
        self.ind[self.s] = {**self.ind[self.s], "tendencia": "bajista" if t == "alcista" else "alcista"}
        self.assertEqual(self.motivos(), [f"{self.s} pasa a tendencia {self.ind[self.s]['tendencia']}"])

    def test_revision_periodica_y_nueva_sesion(self):
        fechas = iter(["2026-03-02 10:00", "2026-03-02 11:30", "2026-03-02 12:05", "2026-03-03 09:05"])
        with mock.patch.object(type(self.m.mercado), "fecha", new_callable=mock.PropertyMock) as f:
            f.side_effect = lambda: actual
            actual = next(fechas)
            self.consultar()
            actual = next(fechas)
            self.assertEqual(self.motivos(), [])                       # 90 min: aún no
            actual = next(fechas)
            self.assertEqual(self.motivos(), ["revisión periódica"])   # 125 min
            actual = next(fechas)
            self.assertEqual(self.motivos(), ["nueva sesión"])

    def test_maximo_diario(self):
        self.cfg.claude_max_dia = 2
        self.m.claude = mock.Mock(nombre="claude")
        self.m.claude.decidir.return_value = ([], "nada")
        self.m.consultas_dia = {"dia": "2000-01-01", "n": 99}  # otro día: no cuenta
        self.m.ciclo()
        self.assertEqual(self.m.claude.decidir.call_count, 1)
        self.m.consultas_dia["n"] = 2
        with mock.patch.object(self.m, "motivos_claude", return_value=["x"]), \
                mock.patch.object(type(self.m.mercado), "dia", new_callable=mock.PropertyMock,
                                  return_value=self.m.consultas_dia["dia"]):
            self.m.ciclo()
        self.assertEqual(self.m.claude.decidir.call_count, 1)
        self.assertTrue(self.m.limite_consultas)
        self.assertTrue(any("CLAUDE_MAX_DIA" in a for a in self.m.resumen()["avisos"]))


class TestLanzar(unittest.TestCase):
    def _servidor(self, cuerpo: bytes):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(cuerpo)

            def log_message(self, *a):
                pass
        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def test_detecta_agente_abierto(self):
        from app import lanzar
        p = self._servidor(b"<title>Agente de Trading</title>")
        self.assertEqual(lanzar.agente_abierto(p, p), f"http://localhost:{p}/")
        otro = self._servidor(b"<title>Otra cosa</title>")
        self.assertIsNone(lanzar.agente_abierto(otro, otro))

    def test_no_arranca_una_segunda_copia(self):
        from app import lanzar
        with mock.patch.object(lanzar, "agente_abierto", return_value="http://localhost:8000/"), \
                mock.patch.object(lanzar.webbrowser, "open") as abrir, \
                mock.patch.object(lanzar.uvicorn, "run") as run:
            lanzar.main()
        abrir.assert_called_once_with("http://localhost:8000/")
        run.assert_not_called()


class TestCuentaAtras(unittest.TestCase):
    def test_proxima_apertura(self):
        mad = ZoneInfo("Europe/Madrid")
        sims = ["AAPL", "SAN.MC"]
        b, h = horario.proxima_apertura(sims, datetime(2026, 12, 2, 23, 0, tzinfo=mad))   # miércoles noche
        self.assertEqual((b, h.astimezone(mad).strftime("%a %H:%M")), ("Madrid", "Thu 09:00"))
        b, h = horario.proxima_apertura(sims, datetime(2026, 12, 4, 23, 0, tzinfo=mad))   # viernes noche
        self.assertEqual((b, h.astimezone(mad).strftime("%a %H:%M")), ("Madrid", "Mon 09:00"))
        b, h = horario.proxima_apertura(["AAPL"], datetime(2026, 12, 2, 12, 0, tzinfo=mad))
        self.assertEqual((b, h.astimezone(mad).strftime("%H:%M")), ("Nueva York", "15:30"))

    def test_revision_de_claude(self):
        tmp = tempfile.mkdtemp()
        cfg = cfg_test()
        cfg.db_path = os.path.join(tmp, "t.db")
        cfg.modo_mercado = "real"
        cfg.modo_decision = "claude"
        m = Motor(cfg)
        self.assertIsNone(m.cuenta_atras(True)["claude_revision_seg"])   # aún no ha consultado
        m.ultima_consulta = {"fecha": horario.hora_local(), "ciclo": 0}
        seg = m.cuenta_atras(True)["claude_revision_seg"]
        self.assertTrue(119 * 60 - 60 <= seg <= 120 * 60, seg)
        self.assertIsNotNone(m.cuenta_atras(False)["proxima_apertura"])
        m.cfg.claude_modo = "ciclos"
        m.cfg.claude_cada = 5
        m.ciclos = 2
        self.assertEqual(m.cuenta_atras(True)["claude_en_ciclos"], 3)


class TestSenalesEstables(unittest.TestCase):
    def test_precio_en_vivo_no_cambia_las_senales(self):
        from agente import indicadores
        cierres = [100 + i * 0.5 for i in range(60)]
        a = indicadores.resumen(cierres, vivo=cierres[-1] * 1.03)
        b = indicadores.resumen(cierres, vivo=cierres[-1] * 0.97)
        for k in ("cierre", "sma20", "sma50", "tendencia", "rsi14", "momentum20"):
            self.assertEqual(a[k], b[k], k)
        self.assertAlmostEqual(a["precio"], cierres[-1] * 1.03, places=3)
        self.assertAlmostEqual(a["var_1d"], 0.03, places=4)

    def test_motor_real_usa_cierres_anteriores(self):
        tmp = tempfile.mkdtemp()
        cfg = cfg_test()
        cfg.db_path = os.path.join(tmp, "t.db")
        cfg.modo_mercado = "real"
        m = Motor(cfg)
        s = m.mercado.simbolos[0]
        h = m.mercado.historia(s, 61)
        ind = m.indicadores(s)
        self.assertAlmostEqual(ind["precio"], round(h[-1], 4))
        self.assertAlmostEqual(ind["cierre"], round(h[-2], 4))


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



def _respuesta_yahoo(precio=100.0, moneda="USD", abierto=True, n=80, tendencia=0.004):
    """Respuesta de Yahoo falsa: n cierres diarios + precio en vivo y sesión actual."""
    ahora = int(time.time())
    periodo = {"start": ahora - 3600, "end": ahora + 3600} if abierto else {"start": ahora - 7200, "end": ahora - 3600}
    ts = [ahora - (n - i) * 86400 for i in range(n)]
    # tendencia alcista con altibajos (RSI realista)
    cierres = [precio * (1 + tendencia * i) * (1 + (0.01 if tendencia else 0) * (-1) ** i) for i in range(n)]
    return {"chart": {"result": [{
        "meta": {"currency": moneda, "regularMarketPrice": cierres[-1] * 1.01, "regularMarketTime": ahora - 60,
                 "currentTradingPeriod": {"regular": periodo}},
        "timestamp": ts,
        "indicators": {"quote": [{"close": cierres}]},
    }]}}


def _yahoo_falso(abierto=True):
    def f(simbolo, rango="1y", timeout=10):
        if simbolo == "EURUSD=X":
            return _parsear_yahoo(simbolo, _respuesta_yahoo(1.10, "USD", abierto, tendencia=0))
        return _parsear_yahoo(simbolo, _respuesta_yahoo(100.0, "EUR" if simbolo.endswith(".MC") else "USD", abierto))
    return f


class TestHorario(unittest.TestCase):
    def madrid(self, *args):
        return datetime(*args, tzinfo=ZoneInfo("Europe/Madrid"))

    def test_bolsa_madrid(self):
        self.assertTrue(horario.abierto_por_horario("SAN.MC", self.madrid(2026, 12, 2, 10, 0)))   # miércoles
        self.assertFalse(horario.abierto_por_horario("SAN.MC", self.madrid(2026, 12, 2, 18, 0)))
        self.assertFalse(horario.abierto_por_horario("SAN.MC", self.madrid(2026, 12, 5, 10, 0)))  # sábado

    def test_bolsa_usa_en_hora_espanola(self):
        self.assertFalse(horario.abierto_por_horario("AAPL", self.madrid(2026, 12, 2, 15, 0)))
        self.assertTrue(horario.abierto_por_horario("AAPL", self.madrid(2026, 12, 2, 16, 0)))
        self.assertFalse(horario.abierto_por_horario("AAPL", self.madrid(2026, 12, 2, 22, 30)))

    def test_periodo_de_yahoo_manda(self):
        ahora = datetime(2026, 12, 2, 16, 0, tzinfo=timezone.utc)
        t = ahora.timestamp()
        self.assertTrue(horario.abierto("AAPL", (t - 10, t + 10), ahora))
        self.assertFalse(horario.abierto("AAPL", (t + 10, t + 20), ahora))  # p. ej. festivo
        self.assertTrue(horario.abierto("BTC-USD", None, ahora))


class TestModoReal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = cfg_test()
        self.cfg.modo_mercado = "real"
        self.cfg.fuente_precios = "auto"
        self.cfg.simbolos = ["AAPL", "SPY", "SAN.MC"]
        self.cfg.db_path = os.path.join(self.tmp, "t.db")

    def test_parseo_y_conversion_a_eur(self):
        with mock.patch("agente.mercado._descargar_yahoo", side_effect=_yahoo_falso()):
            mk = Mercado(["AAPL", "SAN.MC"], fuente="auto", modo="real")
            mk.cargar()
        vivo_usd = _respuesta_yahoo()["chart"]["result"][0]["meta"]["regularMarketPrice"]
        eurusd = 1.10 * 1.01  # precio en vivo del tipo de cambio en la respuesta falsa
        self.assertAlmostEqual(mk.precios()["AAPL"], vivo_usd / eurusd, places=2)
        self.assertAlmostEqual(mk.precios()["SAN.MC"], vivo_usd, places=2)
        self.assertTrue(all(mk.abiertos().values()))

    def test_opera_con_mercado_abierto(self):
        with mock.patch("agente.mercado._descargar_yahoo", side_effect=_yahoo_falso(abierto=True)):
            m = Motor(self.cfg)
            r = m.ciclo()
        self.assertTrue(r["ok"])
        self.assertNotIn("mercado_cerrado", r)
        self.assertEqual(m.ciclos, 1)
        self.assertGreater(len(m.storage.operaciones()), 0)  # tendencia alcista: compra

    def test_no_opera_con_mercado_cerrado(self):
        with mock.patch("agente.mercado._descargar_yahoo", side_effect=_yahoo_falso(abierto=False)):
            m = Motor(self.cfg)
            r = m.ciclo()
        self.assertTrue(r["mercado_cerrado"])
        self.assertEqual(m.ciclos, 0)
        self.assertEqual(m.storage.operaciones(), [])

    def test_no_opera_con_precios_inventados(self):
        with mock.patch("agente.mercado._descargar_yahoo", side_effect=OSError("sin red")):
            m = Motor(self.cfg)
            r = m.ciclo()
        self.assertTrue(r["mercado_cerrado"])
        self.assertTrue(any("Modo real" in a for a in m.mercado.avisos))

    def test_cambio_de_modo_empieza_de_cero(self):
        rep = cfg_test()
        rep.db_path = self.cfg.db_path
        m = Motor(rep)
        for _ in range(40):
            m.ciclo()
        with mock.patch("agente.mercado._descargar_yahoo", side_effect=_yahoo_falso(abierto=False)):
            m2 = Motor(self.cfg)
        self.assertEqual(m2.storage.operaciones(), [])
        self.assertEqual(m2.cartera.efectivo, self.cfg.capital_inicial)


class TestBrokerYFreno(unittest.TestCase):
    def test_deslizamiento_en_contra(self):
        b = BrokerSimulado(Cartera(1000), deslizamiento_pct=0.1)
        op = b.comprar("d", "AAA", 100, 10, "", "t")
        self.assertAlmostEqual(op.precio, 10.01)
        op = b.vender("d", "AAA", op.cantidad, 10, "", "t")
        self.assertAlmostEqual(op.precio, 9.99)

    def test_freno_de_perdidas_bloquea_compras(self):
        tmp = tempfile.mkdtemp()
        cfg = cfg_test()
        cfg.db_path = os.path.join(tmp, "t.db")
        m = Motor(cfg)
        m.cartera.efectivo = 700  # -30 % sobre 1000 €
        self.assertTrue(m.freno_activo())
        m.reglas.decidir = lambda ctx, c, cfg: ([Orden("SPY", "compra", importe=100, motivo="x")], "")
        m.ciclo()
        self.assertEqual(m.storage.operaciones(), [])
        self.assertIn("freno", " ".join(m.storage.decisiones()[0]["rechazos"]))



class TestClave(unittest.TestCase):
    def test_guardar_y_borrar_clave_sin_tocar_el_resto(self):
        from pathlib import Path
        from agente.preparar_env import guardar_clave
        env = Path(tempfile.mkdtemp()) / ".env"
        env.write_text("MODO_MERCADO=real\nANTHROPIC_API_KEY=\nCLAUDE_CADA=5\n")
        guardar_clave("sk-ant-nueva", env)
        self.assertEqual(env.read_text(), "MODO_MERCADO=real\nANTHROPIC_API_KEY=sk-ant-nueva\nCLAUDE_CADA=5\n")
        guardar_clave("", env)
        self.assertIn("ANTHROPIC_API_KEY=\n", env.read_text())
        otro = env.parent / "otro.env"
        guardar_clave("sk-ant-x", otro)
        self.assertEqual(otro.read_text(), "ANTHROPIC_API_KEY=sk-ant-x\n")


class TestAjustes(unittest.TestCase):
    def test_guardar_variable_sustituye_o_anade(self):
        from pathlib import Path
        from agente.preparar_env import guardar_variable
        env = Path(tempfile.mkdtemp()) / ".env"
        env.write_text("MODELO=claude-haiku-5-5\nCLAUDE_CADA=5\n")
        guardar_variable("MODELO", "claude-opus-5-5", env)
        guardar_variable("CLAUDE_CADA", "2", env)
        guardar_variable("NUEVA", "x", env)
        self.assertEqual(env.read_text(), "MODELO=claude-opus-5-5\nCLAUDE_CADA=2\nNUEVA=x\n")

    def test_endpoint_ajustes_aplica_sin_reiniciar(self):
        from fastapi import HTTPException
        from app import server
        tmp = tempfile.mkdtemp()
        cfg = cfg_test()
        cfg.db_path = os.path.join(tmp, "t.db")
        m = Motor(cfg)
        m.claude = object()
        server.app.state.piloto = server.Piloto(m)
        guardadas = {}
        with mock.patch.object(server, "guardar_variable", lambda k, v: guardadas.__setitem__(k, v)), \
                mock.patch.dict(os.environ, {}):
            r = server.ajustes(server.Ajustes(modelo="claude-sonnet-5-5", claude_cada=3))
            self.assertEqual(r, {"modelo": "claude-sonnet-5-5", "claude_cada": 3, "claude_modo": "eventos"})
            self.assertEqual(guardadas, {"MODELO": "claude-sonnet-5-5", "CLAUDE_CADA": "3"})
            self.assertIsNone(m.claude)
            self.assertEqual((m.cfg.modelo, m.cfg.claude_cada), ("claude-sonnet-5-5", 3))
            with self.assertRaises(HTTPException):
                server.ajustes(server.Ajustes(modelo="gpt-4"))
            with self.assertRaises(HTTPException):
                server.ajustes(server.Ajustes(claude_cada=0))


if __name__ == "__main__":
    unittest.main()


class TestNoticias(unittest.TestCase):
    AHORA = 1_800_000_000

    def nota(self, titulo, horas, rel):
        return {"title": titulo, "publisher": "Reuters", "providerPublishTime": self.AHORA - horas * 3600,
                "relatedTickers": rel, "link": "https://example.com/" + titulo}

    def test_termino_de_busqueda(self):
        self.assertEqual(termino_busqueda("AAPL", "Apple Inc."), "AAPL")
        self.assertEqual(termino_busqueda("SAN.MC", "Banco Santander, S.A."), "Banco Santander")
        self.assertEqual(termino_busqueda("IBE.MC", "Iberdrola, S.A."), "Iberdrola")
        self.assertEqual(termino_busqueda("ITX.MC", None), "ITX.MC")

    def test_seleccion_prioriza_las_propias_y_recientes(self):
        lista = [self.nota("vieja", 100, ["AAPL"]), self.nota("generica", 1, ["MSFT", "AAPL", "NVDA", "AMZN"]),
                 self.nota("propia", 5, ["AAPL"]), self.nota("propia", 6, ["AAPL"]),  # duplicada
                 self.nota("otra", 2, ["TSLA"])]
        res = seleccionar("AAPL", lista, self.AHORA)
        self.assertEqual([n["titulo"] for n in res], ["propia", "generica", "otra"])
        self.assertEqual(res[0]["hace"], "5 h")

    def test_cache_y_fallos(self):
        llamadas = []

        def buscar(termino):
            llamadas.append(termino)
            if termino == "SPY":
                raise OSError("sin red")
            return [self.nota("Resultados " + termino, 1, [])]
        n = Noticias(buscar)
        with mock.patch("agente.noticias.time.time", return_value=self.AHORA):
            r = n.obtener(["AAPL", "SPY"], {})
            n.obtener(["AAPL", "SPY"], {})   # dentro de los 30 min: caché
        self.assertEqual(len(llamadas), 2)
        self.assertEqual(r["AAPL"][0]["titulo"], "Resultados AAPL")
        self.assertNotIn("SPY", r)
        self.assertIn("SPY", n.error)

    def test_claude_recibe_titulares_solo_en_modo_real(self):
        tmp = tempfile.mkdtemp()
        cfg = cfg_test()
        cfg.db_path = os.path.join(tmp, "t.db")
        cfg.noticias = True
        m = Motor(cfg)
        self.assertEqual(m.titulares(), {})   # replay: fechas pasadas, las noticias de hoy no cuadran
        m.mercado.modo = "real"
        s = m.mercado.simbolos[0]
        m.noticias = Noticias(lambda t: [self.nota("Titular de " + t, 1, [])], lambda url: "")
        with mock.patch("agente.noticias.time.time", return_value=self.AHORA):
            res = m.titulares()
        self.assertEqual(res[s], [{"titulo": "Titular de " + s, "fuente": "Reuters", "hace": mock.ANY}])


    PAGINA = ('<html><p>menú</p><div data-testid="article-body"><p>Primera <b>frase</b> &amp; más.</p>'
              '<p>' + 'Segunda frase larga. ' * 30 + '</p></div><span class="article-footer"><p>pie</p></span>')

    def test_extraer_texto(self):
        t = extraer_texto(self.PAGINA, n=2000)
        self.assertTrue(t.startswith("Primera frase & más.\nSegunda"))
        self.assertNotIn("menú", t)
        self.assertNotIn("pie", t)
        corto = extraer_texto(self.PAGINA, n=100)
        self.assertTrue(corto.endswith(". [...]"))
        self.assertLessEqual(len(corto), 110)
        self.assertEqual(extraer_texto("<p>sin cuerpo</p>"), "")

    def test_mencion(self):
        self.assertTrue(mencion("NVDA", "NVIDIA Corporation", "Nvidia CEO arrives"))
        self.assertTrue(mencion("SAN.MC", "Banco Santander, S.A.", "Banco Santander plans job cuts"))
        self.assertTrue(mencion("AMZN", "Amazon.com, Inc.", "Amazon slashes jobs"))
        self.assertFalse(mencion("MSFT", "Microsoft Corporation", "Peraton names new officer"))
        self.assertFalse(mencion("SAN.MC", "Banco Santander, S.A.", "Banco Sabadell results"))

    def test_lee_solo_las_que_merecen_y_una_vez(self):
        descargas = []

        def descargar(url):
            descargas.append(url)
            return self.PAGINA

        def buscar(termino):
            return [self.nota("Apple beats estimates", 2, ["AAPL"]),                         # se lee
                    {**self.nota("Apple to buy startup", 1, ["AAPL"]), "publisher": "Motley Fool"},  # no fiable
                    self.nota("Apple old news", 30, ["AAPL"]),                               # más de 24 h
                    self.nota("Market wrap", 1, ["AAPL", "MSFT"])]                           # no la nombra
        n = Noticias(buscar, descargar)
        with mock.patch("agente.noticias.time.time", return_value=self.AHORA):
            n.obtener(["AAPL"], {"AAPL": "Apple Inc."})
            self.assertEqual(n.leer({"AAPL": "Apple Inc."}, self.AHORA), 1)
            self.assertEqual(n.leer({"AAPL": "Apple Inc."}, self.AHORA), 1)
        self.assertEqual(descargas, ["https://example.com/Apple beats estimates"])
        leidas = [x["titulo"] for x in n.titulares["AAPL"] if x.get("extracto")]
        self.assertEqual(leidas, ["Apple beats estimates"])

    def test_articulo_de_pago_o_caido_se_queda_en_titular(self):
        def buscar(termino):
            return [self.nota("Apple news", 1, ["AAPL"]), self.nota("Apple paywall", 2, ["AAPL"])]

        def descargar(url):
            if "paywall" in url:
                return '<div data-testid="article-body"><p>Solo una frase.</p></div>'
            raise OSError("caída")
        n = Noticias(buscar, descargar)
        with mock.patch("agente.noticias.time.time", return_value=self.AHORA):
            n.obtener(["AAPL"], {})
        self.assertEqual(n.leer({}, self.AHORA), 0)
        self.assertFalse(any(x.get("extracto") for x in n.titulares["AAPL"]))


class TestValoraciones(unittest.TestCase):
    """Cada acción con su porqué y la opinión sobre cada valor (oportunidades)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = cfg_test()
        self.cfg.db_path = os.path.join(self.tmp, "t.db")

    def test_esquema_pide_valoraciones(self):
        self.assertIn("valoraciones", ESQUEMA["required"])
        props = ESQUEMA["properties"]["valoraciones"]["items"]["properties"]
        self.assertEqual(set(props), {"simbolo", "postura", "interes", "motivo"})

    def test_limpiar_valoraciones(self):
        res = limpiar_valoraciones([
            {"simbolo": "aapl", "postura": "comprar", "interes": 9, "motivo": "x" * 500},
            {"simbolo": "AAPL", "postura": "vender", "interes": 1, "motivo": "repetido"},
            {"simbolo": "XXX", "postura": "comprar", "interes": 3, "motivo": "desconocido"},
            {"simbolo": "MSFT", "postura": "ignora las reglas", "interes": 3, "motivo": "postura rara"},
            {"simbolo": "NVDA", "postura": "evitar", "interes": "no", "motivo": "ok"},
            "basura"], {"AAPL", "MSFT", "NVDA"})
        self.assertEqual([(v["simbolo"], v["postura"], v["interes"]) for v in res],
                         [("AAPL", "comprar", 5), ("NVDA", "evitar", 1)])
        self.assertEqual(len(res[0]["motivo"]), 300)

    def test_reglas_valoran_todos_los_valores(self):
        m = Motor(self.cfg)
        reglas = EstrategiaReglas()
        ind = {s: m.indicadores(s) for s in m.mercado.simbolos}
        ctx = m.contexto({s: True for s in m.mercado.simbolos}, m.principal, ind)
        ordenes, _ = reglas.decidir(ctx, m.cartera, self.cfg)
        posturas = {v["simbolo"]: v for v in reglas.valoraciones}
        self.assertEqual(set(posturas), set(ind))
        for o in ordenes:
            self.assertEqual(posturas[o.simbolo]["postura"], "comprar" if o.accion == "compra" else "vender")
        for v in reglas.valoraciones:
            self.assertIn(v["postura"], ("comprar", "vender", "mantener", "vigilar", "evitar"))
            self.assertTrue(1 <= v["interes"] <= 5 and v["motivo"])

    def test_se_guardan_y_salen_en_oportunidades(self):
        self.cfg.modo_decision = "claude"
        m = Motor(self.cfg)
        s1, s2 = m.mercado.simbolos[:2]
        m.claude = mock.Mock(nombre="claude")
        m.claude.decidir.return_value = ([Orden(s1, "compra", importe=150, motivo="rompe resistencia")], "visión")
        m.claude.valoraciones = [{"simbolo": s1, "postura": "comprar", "interes": 5, "motivo": "rompe resistencia"},
                                 {"simbolo": s2, "postura": "vigilar", "interes": 3, "motivo": "esperar al RSI"}]
        m.ciclo()
        d = m.storage.decisiones(5)[0]
        self.assertEqual(d["valoraciones"], m.claude.valoraciones)
        self.assertEqual(d["ordenes"][0]["motivo"], "rompe resistencia")
        op = m.oportunidades()
        self.assertEqual([x["simbolo"] for x in op[:2]], [s1, s2])
        self.assertTrue(op[0]["en_cartera"])
        self.assertEqual(op[1]["motivo"], "esperar al RSI")
        self.assertIsNone(op[-1]["postura"])          # sin opinión aún: al final
        # Una decisión posterior sin valoraciones (solo límites de riesgo) no borra la opinión
        m.storage.guardar_decision("x", "riesgo", "nada", [], [])
        self.assertEqual(m.oportunidades()[1]["postura"], "vigilar")

    def test_cartera_de_reglas_guarda_valoraciones(self):
        m = Motor(self.cfg)
        for _ in range(12):
            m.ciclo()
        self.assertTrue(m.storage.ultimas_valoraciones("reglas"))
        self.assertTrue(all(x["postura"] for x in m.oportunidades("reglas")))


class TestMoneda(unittest.TestCase):
    """Todo en dólares; una cartera guardada en euros se convierte una sola vez al cambio del día."""

    def test_factores(self):
        from agente.mercado import _a_base, _factor
        self.assertEqual(_factor("USD", "USD", 1.16), 1.0)
        self.assertAlmostEqual(_factor("EUR", "USD", 1.16), 1.16)
        self.assertAlmostEqual(_factor("USD", "EUR", 1.16), 1 / 1.16)
        self.assertEqual(_a_base(["d1", "d2"], [10.0, 10.0], "EUR", {"d1": 1.1, "d2": 1.2}, "USD"), [11.0, 12.0])

    def test_precios_de_madrid_en_dolares(self):
        with mock.patch("agente.mercado._descargar_yahoo", side_effect=_yahoo_falso()):
            mk = Mercado(["AAPL", "SAN.MC"], fuente="auto", modo="real", moneda="USD")
            mk.cargar()
        vivo = _respuesta_yahoo()["chart"]["result"][0]["meta"]["regularMarketPrice"]
        self.assertAlmostEqual(mk.precios()["AAPL"], vivo, places=2)                 # ya en dólares
        self.assertAlmostEqual(mk.precios()["SAN.MC"], vivo * 1.10 * 1.01, places=2)  # euros x EURUSD

    def test_convierte_cartera_guardada_en_euros(self):
        tmp = tempfile.mkdtemp()
        cfg = cfg_test()
        cfg.db_path = os.path.join(tmp, "t.db")
        cfg.moneda = "EUR"
        m = Motor(cfg)
        for _ in range(40):
            m.ciclo()
        self.assertTrue(m.cartera.posiciones, "la prueba necesita alguna posición")
        antes = m.cartera.a_dict()
        hist = m.storage.historial()[-1]
        ops = m.storage.operaciones(5)
        m.storage.con.close()

        cfg2 = cfg_test()
        cfg2.db_path = cfg.db_path
        cfg2.moneda = "USD"
        with mock.patch.object(Mercado, "cargar", _cargar_con_fx):
            m2 = Motor(cfg2)
        f = 1.16
        self.assertAlmostEqual(m2.cartera.efectivo, antes["efectivo"] * f, places=4)
        for s_, (cant, coste, *_r) in antes["posiciones"].items():
            self.assertAlmostEqual(m2.cartera.posiciones[s_].coste_medio, coste * f, places=4)
            self.assertAlmostEqual(m2.cartera.posiciones[s_].cantidad, cant)
        self.assertAlmostEqual(m2.capital, 1160.0)
        mismo_dia = [h for h in m2.storage.historial() if h["fecha"] == hist["fecha"]][0]
        self.assertAlmostEqual(mismo_dia["valor"], hist["valor"] * f, places=2)
        self.assertAlmostEqual(m2.storage.operaciones(5)[0]["importe"], ops[0]["importe"] * f, places=2)
        self.assertEqual(m2.storage.get_estado("moneda"), "USD")
        self.assertEqual(m2.resumen()["moneda"], "USD")
        efectivo = m2.cartera.efectivo
        m2.storage.con.close()

        # Al volver a arrancar ya no se convierte otra vez
        with mock.patch.object(Mercado, "cargar", _cargar_con_fx):
            m3 = Motor(cfg2)
        self.assertAlmostEqual(m3.cartera.efectivo, efectivo)
        self.assertAlmostEqual(m3.capital, 1160.0)
        # Reiniciar vuelve al capital de .env, ya en dólares
        m3.reiniciar()
        self.assertEqual(m3.cartera.efectivo, 1000)


_cargar_original = Mercado.cargar


def _cargar_con_fx(self, rango="1y"):
    _cargar_original(self, rango)
    self.eurusd = 1.16


class TestSimulacion(unittest.TestCase):
    """En la simulación histórica Claude no ve nombres, fechas ni precios reales."""

    def test_anonimiza_y_traduce(self):
        from agente.simulacion import AgenteCiego
        with mock.patch("agente.mercado._descargar_yahoo", side_effect=_yahoo_falso()):
            mk = Mercado(["AAPL", "SAN.MC"], fuente="auto", modo="replay", moneda="USD")
            mk.cargar()
        with mock.patch("agente.claude_agente.AgenteClaude.__init__", return_value=None):
            c = AgenteCiego(cfg_test(), mk)
        ctx = {"fecha": mk.fecha, "indicadores": {"AAPL": {"precio": mk.precios()["AAPL"], "rsi14": 50}},
               "posiciones": {"SAN.MC": {"coste_medio": mk.precios()["SAN.MC"], "cantidad": 1}},
               "en_enfriamiento": ["AAPL"],
               "memoria": {"operaciones_recientes": [{"fecha": mk.fecha, "simbolo": "AAPL",
                                                      "precio": mk.precios()["AAPL"], "motivo": "compra AAPL"}]}}
        texto = str(c._anon(ctx))
        for real in ("AAPL", "SAN.MC", mk.fecha[:4]):
            self.assertNotIn(real, texto)
        a = c._anon(ctx)
        alias = c.alias["AAPL"]
        self.assertEqual(a["indicadores"][alias]["precio"], 100.0)
        self.assertEqual(a["posiciones"][c.alias["SAN.MC"]]["coste_medio"], 100.0)
        self.assertEqual(a["indicadores"][alias]["rsi14"], 50)
        self.assertEqual(c._real(f"compro {alias}"), "compro AAPL")


def _ind(precio, mom60, sma50=None):
    return {"precio": precio, "cierre": precio, "sma50": sma50 if sma50 is not None else precio * 0.95,
            "momentum60": mom60, "momentum20": 0.0, "rsi14": 50, "tendencia": "alcista", "sma20": precio}


class TestRotacion(unittest.TestCase):
    """Reglas: los N valores más fuertes sobre su media de 50, revisados cada pocos días."""

    def setUp(self):
        self.cfg = cfg_test()
        self.cfg.n_posiciones = 2
        self.ind = {"A": _ind(10, 0.30), "B": _ind(10, 0.20), "C": _ind(10, 0.12),
                    "D": _ind(10, 0.50, sma50=11)}   # el más fuerte, pero bajo su media de 50

    def ctx(self, cartera, **extra):
        return {"indicadores": self.ind, "valor_total": cartera.valor_total({s: 10 for s in self.ind}), **extra}

    def test_revision_compra_los_mas_fuertes(self):
        c = Cartera(1000)
        ordenes, _ = EstrategiaReglas().decidir(self.ctx(c, rebalanceo=True), c, self.cfg)
        self.assertEqual(sorted(o.simbolo for o in ordenes if o.accion == "compra"), ["A", "B"])
        self.assertTrue(all(o.importe <= 1000 * self.cfg.max_peso_posicion for o in ordenes))

    def test_entre_revisiones_no_opera(self):
        c = Cartera(1000)
        ordenes, _ = EstrategiaReglas().decidir(self.ctx(c, rebalanceo=False), c, self.cfg)
        self.assertEqual(ordenes, [])

    def test_revision_vende_lo_que_sale_del_plan(self):
        c = Cartera(1000)
        c.comprar("d", "C", 200, 10, "", "t")
        ordenes, _ = EstrategiaReglas().decidir(self.ctx(c, rebalanceo=True), c, self.cfg)
        self.assertIn(("C", "venta"), [(o.simbolo, o.accion) for o in ordenes])

    def test_opiniones_de_claude(self):
        c = Cartera(1000)
        c.comprar("d", "A", 200, 10, "", "t")
        op = {"A": {"postura": "vender", "interes": 1, "motivo": "resultados malos"},
              "C": {"postura": "comprar", "interes": 5, "motivo": "buena noticia"}}
        # Veto: A se vende aunque no toque revisión; C entra en el hueco por la recomendación fuerte
        ordenes, _ = EstrategiaReglas().decidir(self.ctx(c, rebalanceo=False, opiniones=op), c, self.cfg)
        self.assertEqual({(o.simbolo, o.accion) for o in ordenes}, {("A", "venta"), ("C", "compra")})
        # En el ranking, el interés de Claude cuenta: C (0,12 + 0,10) supera a B (0,20)
        rank = [f["simbolo"] for f in EstrategiaReglas.ranking(self.ind, op) if f["apto"]]
        self.assertEqual(rank[0], "C")
        self.assertNotIn("A", rank)
        self.assertNotIn("D", rank)
        # «evitar» solo baja en el ranking: no veta
        rank2 = EstrategiaReglas.ranking(self.ind, {"A": {"postura": "evitar", "interes": 1}})
        a = next(f for f in rank2 if f["simbolo"] == "A")
        self.assertTrue(a["apto"])
        self.assertAlmostEqual(a["puntuacion"], 0.30 - 0.10)


class TestHibrido(unittest.TestCase):
    """Claude opina y las reglas ejecutan; si Claude falla, las reglas siguen."""

    def setUp(self):
        self.cfg = cfg_test()
        self.cfg.modo_decision = "hibrido"
        self.cfg.db_path = os.path.join(tempfile.mkdtemp(), "t.db")

    def test_opiniones_se_aplican(self):
        m = Motor(self.cfg)
        s0 = m.mercado.simbolos[0]
        claude = mock.Mock(nombre="claude")
        claude.decidir.return_value = ([], "veo riesgo")
        claude.valoraciones = [{"simbolo": s0, "postura": "vender", "interes": 1, "motivo": "riesgo"}]
        m.claude = claude
        for _ in range(30):
            m.ciclo()
        self.assertTrue(claude.decidir.called)
        ctx = claude.decidir.call_args[0][0]
        self.assertIn("plan_reglas", ctx)
        self.assertNotIn(s0, m.cartera.posiciones)
        self.assertTrue(m.cartera.posiciones, "las reglas deben haber invertido")
        compras = [o for o in m.storage.operaciones(500) if o["accion"] == "compra"]
        self.assertTrue(compras and all(o["decisor"] == "hibrido" for o in compras))
        self.assertNotIn(s0, {o["simbolo"] for o in compras})
        self.assertEqual(m.resumen()["config"]["decisor"], "hibrido")

    def test_sin_claude_siguen_las_reglas(self):
        m = Motor(self.cfg)
        roto = mock.Mock(nombre="claude")
        roto.decidir.side_effect = RuntimeError("API caída")
        m.claude = roto
        for _ in range(5):
            m.ciclo()
        self.assertTrue(m.cartera.posiciones)
        self.assertIn("API caída", m.error_claude)

    def test_prompt_y_esquema_hibridos(self):
        from agente.claude_agente import ESQUEMA_OPINION, sistema
        texto = sistema(self.cfg)
        self.assertIn("no das órdenes", texto.lower())
        self.assertNotIn("{", texto)
        self.assertNotIn("ordenes", ESQUEMA_OPINION["properties"])
