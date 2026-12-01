# Agente de trading (dinero ficticio, precios reales)

Agente de IA que gestiona una cartera **ficticia** de **1000 €** comprando y vendiendo al
**precio real del momento** (Yahoo Finance), con un panel web para ver qué hace y por qué.
Está pensado como paso previo a conectar un broker: la ejecución va en un módulo aparte.

> ⚠️ El dinero es ficticio: no se conecta a ningún broker ni mueve dinero real.
> No es asesoramiento financiero.

## Qué hace

Con el piloto automático, cada 5 minutos el agente:

1. **Comprueba qué bolsas están abiertas** (Madrid 9:00–17:30, Nueva York 15:30–22:00, hora
   española; los festivos los detecta con la sesión que informa Yahoo). Si todo está cerrado, espera.
2. **Lee el mercado**: precio en vivo y cierres diarios de cada valor, convertidos a euros.
   En modo real **nunca opera con precios inventados**: si Yahoo no responde, no negocia ese valor.
3. **Calcula indicadores**: SMA20/SMA50, RSI14, momentum a 20 días, volatilidad.
4. **Decide**:
   - **Claude** (`claude-haiku-5-5` por defecto, ~0,1 céntimos por decisión) si hay
     `ANTHROPIC_API_KEY`, cada `CLAUDE_CADA` ciclos: devuelve órdenes en JSON validado, con su razonamiento.
   - **Reglas** en el resto de ciclos o sin clave: sigue tendencia y momentum, vende debilidad.
5. **Aplica límites de riesgo** que ningún decisor puede saltarse: máx. 25 % por valor, mín. 10 % en
   efectivo, stop-loss −8 %, toma de beneficios parcial +20 % (una vez), 10 días sin recomprar
   tras vender, sin apalancamiento ni cortos, y **freno de pérdidas**: con −25 % sobre el capital
   inicial solo puede vender.
6. **Ejecuta** a través del broker simulado: precio real + deslizamiento de 0,05 % en contra +
   comisión (0,1 %, mínimo 1 €). Todo queda en SQLite (`trading.db`).

| `MODO_MERCADO` | Qué hace |
|---|---|
| `real` (defecto) | Precio del momento, solo con la bolsa abierta. El servidor debe estar encendido |
| `replay` | Recorre el último año sesión a sesión, para probar estrategias en minutos |

Cambiar de modo empieza una cartera nueva (no se mezclan operaciones del histórico y reales).

## Puesta en marcha

**Windows, la forma fácil:** haz doble clic en `iniciar.bat`. Actualiza el código, instala lo
necesario, prepara `.env` (conservando tu clave de Anthropic), abre el navegador y arranca el
agente. Deja la ventana abierta mientras quieras que opere.

Manualmente:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # opcional: añade ANTHROPIC_API_KEY para que decida Claude
python -m uvicorn app.server:app
```

Para que decida Claude, pulsa **🧠 Conectar Claude** en el panel y pega tu clave: se comprueba con una
llamada de prueba y se guarda en `.env` sin reiniciar nada.

Con Claude conectado, los selectores **Modelo** (Haiku, Sonnet u Opus) y **Claude decide** (cada
cuántos ciclos, `CLAUDE_CADA`) cambian el ajuste al momento y lo guardan en `.env`.

Abre <http://localhost:8000>. El piloto automático arranca solo (`AUTO_INICIO=true`) y el agente
opera mientras el servidor siga encendido. **Comprobar ahora** fuerza una comprobación.

> En Windows con restricciones de seguridad usa `python -m pip` y `python -m uvicorn`.

Sin interfaz:

```bash
python -m agente.main                                   # una comprobación en modo real
MODO_MERCADO=replay python -m agente.main --ciclos 120 --reiniciar --reglas   # prueba con histórico
python -m unittest discover tests -v                    # tests
```

## El panel

- Valor de la cartera, rentabilidad, efectivo y máxima caída.
- Comparación con «comprar y mantener» el S&P 500 (SPY) con los mismos 1000 €.
- Posiciones abiertas con P&L y reparto de la cartera.
- **Razonamiento del agente** en cada decisión, incluidas las órdenes bloqueadas por riesgo.
- Tabla de mercado con indicadores y la fuente de cada precio (real o sintético).
- Historial de operaciones con comisión, beneficio realizado y motivo.

## API

| Método | Ruta | |
|---|---|---|
| GET | `/api/estado` | Resumen, posiciones, mercado, avisos |
| GET | `/api/historial` | Evolución del valor y de la referencia |
| GET | `/api/operaciones` | Últimas operaciones |
| GET | `/api/decisiones` | Razonamientos y rechazos |
| POST | `/api/ciclo?n=1` | Comprueba ahora (real) o avanza n sesiones (replay) |
| POST | `/api/auto?activo=true&velocidad=3` | Piloto automático |
| POST | `/api/reiniciar` | Vuelve a 1000 € |
| POST | `/api/ajustes` | `{"modelo": "claude-sonnet-5-5", "claude_cada": 3}`: guarda en `.env` y aplica sin reiniciar |

## Estructura

```
agente/
├── config.py         # variables de entorno
├── mercado.py        # Yahoo Finance / sintético, conversión a EUR, replay
├── indicadores.py    # SMA, RSI, momentum, volatilidad
├── cartera.py        # efectivo, posiciones fraccionadas, comisiones
├── horario.py        # bolsas abiertas/cerradas
├── broker.py         # ejecución de órdenes (hoy: simulado)
├── estrategia.py     # reglas + límites de riesgo
├── claude_agente.py  # decisor con Claude (salida JSON validada)
├── motor.py          # ciclo completo y resumen
├── storage.py        # SQLite
└── main.py           # CLI
app/
├── server.py         # FastAPI + piloto automático
└── static/           # panel (HTML/CSS/JS + Chart.js incluido)
tests/
```

## Red y secretos

- `query1.finance.yahoo.com`: cotizaciones reales (sin clave).
- `api.anthropic.com`: solo si usas Claude; la clave va en `ANTHROPIC_API_KEY`, nunca en el repo.

## Hacia un broker real

El motor solo usa la interfaz `Broker` (`agente/broker.py`: `comprar` y `vender`). El camino previsto:

1. **Ahora**: `BrokerSimulado`, con precios reales y dinero ficticio. Dejarlo funcionando semanas
   o meses y compararlo con «comprar y mantener» el SPY.
2. **Cuenta demo de un broker con API**: nueva clase con la misma interfaz que envía las órdenes
   a la cuenta demo del broker (ejecución real, dinero ficticio).
3. **Dinero real**, solo si lo anterior lo justifica: poco capital, confirmación manual de cada
   orden al principio, freno de pérdidas y botón de parada.
