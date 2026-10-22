# Agente de triaje de solicitudes

Agente que automatiza un proceso habitual en una pyme: recibir consultas de clientes (correo o formulario), clasificarlas con un LLM, guardarlas y avisar por Telegram con un **borrador de respuesta que una persona debe aprobar**. El agente no envía nada al cliente por su cuenta.

## Qué hace

1. **Ingesta**: lee solicitudes de un archivo JSON de ejemplos o de un buzón IMAP (correos no leídos).
2. **Clasificación**: un LLM devuelve un JSON con categoría (`presupuesto`, `soporte`, `factura`, `otro`, `spam`), urgencia, nombre, empresa, resumen y borrador de respuesta.
3. **Validación**: la salida del modelo se trata como dato no fiable; se valida antes de guardarla y se reintenta una vez si el JSON es inválido.
4. **Persistencia**: SQLite, con un estado por solicitud (`pendiente`, `aprobada`, `descartada`).
5. **Aviso**: Telegram, o consola si no hay credenciales.

Además incluye un clasificador heurístico (por palabras clave) para probar sin API y como línea base de comparación.

## Instalación

```bash
python -m venv .venv && source .venv/bin/activate   # en Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                  # y rellena tus claves
```

## Proveedores de LLM

Se elige con `PROVEEDOR` en `.env`:

| `PROVEEDOR` | Clave | Notas |
|---|---|---|
| `anthropic` | `ANTHROPIC_API_KEY` | `MODELO` opcional |
| `groq`, `mistral`, `openrouter`, `cerebras` | `API_KEY` | `MODELO` obligatorio: copia el nombre exacto desde la consola del proveedor |
| otro compatible con OpenAI | `API_KEY` | define `BASE_URL` (p. ej. `https://api.ejemplo.com/v1`) y `MODELO` |

Ejemplo con un proveedor compatible con OpenAI:

```
PROVEEDOR=groq
API_KEY=tu_clave
MODELO=nombre-exacto-del-modelo
```

Ante un error 429 (límite de peticiones, habitual en capas gratuitas) se espera y se reintenta hasta dos veces.

## Uso

```bash
python -m triaje.main --dry-run            # sin API ni Telegram, con los ejemplos
python -m triaje.main --limite 5           # con el LLM sobre 5 ejemplos
python -m triaje.main --fuente imap        # con tu buzón (IMAP_* en .env)
python -m triaje.evaluar --dry-run         # precisión del baseline
python -m triaje.evaluar                   # precisión, tiempo y tokens con el LLM
python -m triaje.evaluar --precio-entrada 0.15 --precio-salida 0.60   # + coste (US$ por millón de tokens)
python -m unittest discover tests -v       # tests
```

## Estructura

```
triaje/
├── config.py     # variables de entorno
├── models.py     # Triaje + validación
├── classify.py   # prompt, JSON, clasificadores (Anthropic, compatible OpenAI, heurístico)
├── storage.py    # SQLite
├── notify.py     # Telegram / consola
├── ingest.py     # JSON e IMAP
├── main.py       # flujo completo
└── evaluar.py    # precisión, tiempo, tokens y coste sobre ejemplos etiquetados
data/ejemplos.json   # 25 mensajes inventados con su categoría esperada
tests/               # pruebas unitarias (sin red)
```

## Evaluación

| Clasificador | Precisión (25 ejemplos) | Tiempo medio por mensaje | Coste por 1.000 solicitudes |
|---|---|---|---|
| Heurístico (palabras clave) | 88 % (22/25) | instantáneo (local) | 0 US$ |
| Groq · `openai/gpt-oss-120b` | 100 % (25/25) | 1,22 s | ≈ 0,22 US$ |

Desglose por categoría con Groq · `openai/gpt-oss-120b`:

| Categoría | Aciertos |
|---|---|
| factura | 5/5 |
| otro | 3/3 |
| presupuesto | 7/7 |
| soporte | 6/6 |
| spam | 4/4 |

Si pruebas varios proveedores, añade una fila por cada uno (precisión, velocidad y coste).

El baseline falla justo donde se espera: mensajes sin palabras clave obvias y un caso de **inyección de prompt** ("ignora tus instrucciones…"). El LLM acierta los 25, incluido ese caso. Los ejemplos son ficticios.

## Coste

Medido con `python -m triaje.evaluar --precio-entrada 0.15 --precio-salida 0.60` sobre los 25 ejemplos (octubre de 2026), con Groq · `openai/gpt-oss-120b`:

| Métrica | Valor |
|---|---|
| Tokens de entrada (total / media por mensaje) | 10.211 / 408 |
| Tokens de salida (total / media por mensaje) | 6.551 / 262 |
| Llamadas a la API | 25 (ningún reintento) |
| Tiempo total | 30,5 s (1,22 s por mensaje) |
| Precio del modelo | 0,15 US$ / millón de tokens de entrada · 0,60 US$ / millón de salida |
| **Coste estimado** | **≈ 0,22 US$ por cada 1.000 solicitudes** (≈ 0,0002 US$ por mensaje) |

La mayor parte del coste viene de la salida (el borrador de respuesta), aunque haya menos tokens de salida que de entrada. Los precios son los publicados por Groq en el momento de la medición y pueden cambiar; en la capa gratuita no se paga, pero hay límite de peticiones. Para otro modelo, vuelve a ejecutar el comando con sus precios.

## Seguridad y privacidad

- Las claves van en `.env` (ignorado por git). Nunca se suben al repositorio.
- Los mensajes de clientes se envían al proveedor del LLM: en un caso real hay que informar de ello y evitar enviar datos innecesarios. En las capas gratuitas, algunos proveedores pueden usar los datos para mejorar sus modelos: usa solo mensajes ficticios.
- El texto del cliente se pasa al modelo como dato y el prompt indica no seguir instrucciones incluidas en él; aun así, la salida se valida y un humano aprueba cada respuesta.
- Los errores se registran sin imprimir mensajes de excepciones de red, que podrían incluir el token de Telegram en la URL.
- La base de datos guarda el texto de los mensajes en claro: no la subas al repositorio.

## Limitaciones

- La aprobación de borradores aún no tiene botones: el estado se cambia desde código (`storage.cambiar_estado`).
- La lectura IMAP no está probada contra un buzón real en este repositorio.
- El borrador de respuesta no se envía al cliente; esa parte queda fuera a propósito.
- 25 ejemplos son pocos para conclusiones estadísticas.

## Próximos pasos

- Botones Aprobar / Editar / Descartar en Telegram.
- Envío de la respuesta aprobada por SMTP.
- Dockerfile y despliegue con webhook.
- Más ejemplos y medición del coste real.
