import json
import unittest
from types import SimpleNamespace

from triaje.classify import (
    ClasificadorHeuristico,
    ClasificadorLLM,
    ClasificadorOpenAICompatible,
    crear_clasificador,
    extraer_json,
)
from triaje.config import Config
from triaje.evaluar import coste_por_mil, evaluar
from triaje.models import Triaje
from triaje.storage import abrir, cambiar_estado, guardar, pendientes

VALIDO = {
    "categoria": "soporte",
    "urgencia": "alta",
    "nombre": "Elena",
    "empresa": "",
    "resumen": "No puede iniciar sesión.",
    "borrador_respuesta": "Hola Elena, lo revisamos.",
}


class TestModelo(unittest.TestCase):
    def test_valido(self):
        self.assertEqual(Triaje.desde_dict(VALIDO).categoria, "soporte")

    def test_categoria_invalida(self):
        with self.assertRaises(ValueError):
            Triaje.desde_dict({**VALIDO, "categoria": "inventada"})

    def test_urgencia_invalida(self):
        with self.assertRaises(ValueError):
            Triaje.desde_dict({**VALIDO, "urgencia": "máxima"})

    def test_resumen_obligatorio(self):
        with self.assertRaises(ValueError):
            Triaje.desde_dict({**VALIDO, "resumen": "  "})

    def test_no_es_objeto(self):
        with self.assertRaises(ValueError):
            Triaje.desde_dict(["no", "objeto"])


class TestExtraerJson(unittest.TestCase):
    def test_con_bloque_de_codigo(self):
        self.assertEqual(extraer_json('```json\n{"a": 1}\n```'), {"a": 1})

    def test_con_texto_alrededor(self):
        self.assertEqual(extraer_json('Aquí va: {"a": 1} listo'), {"a": 1})

    def test_sin_json(self):
        with self.assertRaises(ValueError):
            extraer_json("no hay nada")


class FalsoCliente:
    """Simula la API: responde con las salidas indicadas, en orden."""

    def __init__(self, salidas):
        self._salidas = list(salidas)
        self.llamadas = 0
        self.messages = self

    def create(self, **_):
        self.llamadas += 1
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self._salidas.pop(0))])


class TestClasificadorLLM(unittest.TestCase):
    def test_reintenta_si_el_json_es_invalido(self):
        cliente = FalsoCliente(["esto no es json", json.dumps(VALIDO)])
        resultado = ClasificadorLLM(cliente=cliente).clasificar("a@b.example", "Asunto", "Texto")
        self.assertEqual(resultado.categoria, "soporte")
        self.assertEqual(cliente.llamadas, 2)

    def test_falla_tras_los_intentos(self):
        cliente = FalsoCliente(["mal", "mal"])
        with self.assertRaises(ValueError):
            ClasificadorLLM(cliente=cliente).clasificar("a@b.example", "Asunto", "Texto")

    def test_exige_clave_sin_cliente(self):
        with self.assertRaises(ValueError):
            ClasificadorLLM(api_key="")


def respuesta_openai(texto):
    return {"choices": [{"message": {"content": texto}}]}


class TestOpenAICompatible(unittest.TestCase):
    def crear(self, respuestas):
        self.enviadas = []
        pendientes_ = list(respuestas)

        def enviar(url, cabeceras, carga):
            self.enviadas.append((url, cabeceras, carga))
            return pendientes_.pop(0)

        return ClasificadorOpenAICompatible("https://api.ejemplo.test/v1/", "clave", "modelo-x", enviar=enviar)

    def test_clasifica_y_construye_la_peticion(self):
        clasificador = self.crear([respuesta_openai(json.dumps(VALIDO))])
        resultado = clasificador.clasificar("a@b.example", "Asunto", "Texto")
        url, cabeceras, carga = self.enviadas[0]
        self.assertEqual(resultado.categoria, "soporte")
        self.assertEqual(url, "https://api.ejemplo.test/v1/chat/completions")
        self.assertEqual(cabeceras["Authorization"], "Bearer clave")
        self.assertEqual(carga["model"], "modelo-x")
        self.assertEqual(carga["messages"][0]["role"], "system")

    def test_reintenta_con_respuesta_rara(self):
        clasificador = self.crear([{"error": "algo"}, respuesta_openai(json.dumps(VALIDO))])
        self.assertEqual(clasificador.clasificar("a@b.example", "A", "T").categoria, "soporte")
        self.assertEqual(len(self.enviadas), 2)

    def test_cuenta_tokens(self):
        respuesta = {**respuesta_openai(json.dumps(VALIDO)), "usage": {"prompt_tokens": 120, "completion_tokens": 30}}
        clasificador = self.crear([{"error": "algo"}, respuesta])
        clasificador.clasificar("a@b.example", "A", "T")
        self.assertEqual(clasificador.uso, {"llamadas": 2, "entrada": 120, "salida": 30})

    def test_exige_modelo_y_clave(self):
        with self.assertRaises(ValueError):
            ClasificadorOpenAICompatible("https://x.test/v1", "clave", "")
        with self.assertRaises(ValueError):
            ClasificadorOpenAICompatible("https://x.test/v1", "", "modelo")


class TestFactoria(unittest.TestCase):
    def test_dry_run(self):
        self.assertIsInstance(crear_clasificador(Config(), dry_run=True), ClasificadorHeuristico)

    def test_proveedor_conocido(self):
        config = Config(proveedor="groq", api_key="clave", modelo="modelo-x")
        self.assertIsInstance(crear_clasificador(config), ClasificadorOpenAICompatible)

    def test_proveedor_desconocido(self):
        with self.assertRaises(ValueError):
            crear_clasificador(Config(proveedor="inventado", api_key="clave", modelo="m"))

    def test_base_url_propia(self):
        config = Config(proveedor="mi-proveedor", base_url="https://x.test/v1", api_key="k", modelo="m")
        self.assertIsInstance(crear_clasificador(config), ClasificadorOpenAICompatible)

    def test_anthropic_exige_clave(self):
        with self.assertRaises(ValueError):
            crear_clasificador(Config(proveedor="anthropic"))


class TestHeuristico(unittest.TestCase):
    def setUp(self):
        self.clasificador = ClasificadorHeuristico()

    def test_spam(self):
        t = self.clasificador.clasificar("X <x@y.example>", "Premio", "Has ganado. Haz clic aquí.")
        self.assertEqual(t.categoria, "spam")
        self.assertEqual(t.borrador_respuesta, "")

    def test_factura(self):
        t = self.clasificador.clasificar("Ana <a@b.example>", "Factura", "No me llegó la factura.")
        self.assertEqual((t.categoria, t.nombre), ("factura", "Ana"))

    def test_urgencia_alta(self):
        t = self.clasificador.clasificar("a@b.example", "Web caída", "La web está caída ahora mismo, hay un error.")
        self.assertEqual(t.urgencia, "alta")


class TestStorage(unittest.TestCase):
    def test_guardar_y_cambiar_estado(self):
        conexion = abrir(":memory:")
        id_ = guardar(conexion, "a@b.example", "Asunto", "Texto", Triaje.desde_dict(VALIDO))
        self.assertEqual(len(pendientes(conexion)), 1)
        cambiar_estado(conexion, id_, "aprobada")
        self.assertEqual(len(pendientes(conexion)), 0)

    def test_estado_invalido(self):
        conexion = abrir(":memory:")
        with self.assertRaises(ValueError):
            cambiar_estado(conexion, 1, "otro")


class TestEvaluacion(unittest.TestCase):
    def test_baseline_heuristico(self):
        with open("data/ejemplos.json", encoding="utf-8") as archivo:
            ejemplos = json.load(archivo)
        resultado = evaluar(ClasificadorHeuristico(), ejemplos)
        self.assertEqual(resultado["total"], len(ejemplos))
        self.assertGreaterEqual(resultado["precision"], 0.8)
        self.assertEqual(resultado["uso"], {})

    def test_coste_por_mil(self):
        # 10 solicitudes, 10.000 tokens de entrada y 2.000 de salida a 1 y 2 US$/millón
        uso = {"llamadas": 10, "entrada": 10_000, "salida": 2_000}
        self.assertAlmostEqual(coste_por_mil(uso, 10, 1.0, 2.0), 1.4)


if __name__ == "__main__":
    unittest.main()
