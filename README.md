# Agente de trading (dinero ficticio, precios reales)

Agente de IA que gestiona una cartera **ficticia** (`CAPITAL_INICIAL`, en dólares) comprando y vendiendo al
**precio real del momento** (Yahoo Finance), con un panel web para ver qué hace y por qué.
Está pensado como paso previo a conectar un broker: la ejecución va en un módulo aparte.

> ⚠️ El dinero es ficticio: no se conecta a ningún broker ni mueve dinero real.
> No es asesoramiento financiero.

## Qué hace

Con el piloto automático, cada 5 minutos el agente:

1. **Comprueba qué bolsas están abiertas** (Madrid 9:00–17:30, Nueva York 15:30–22:00, hora
   española; los festivos los detecta con la sesión que informa Yahoo). Si todo está cerrado, espera.
2. **Lee el mercado**: precio en vivo y cierres diarios de cada valor, convertidos a dólares (los de Madrid, al tipo de cambio EUR/USD del día).
   `MONEDA=EUR` lo deja todo en euros. Al cambiar de moneda, la cartera guardada y su historial
   se convierten al tipo de cambio de ese momento.
   En modo real **nunca opera con precios inventados**: si Yahoo no responde, no negocia ese valor.
3. **Calcula indicadores**: SMA20/SMA50, RSI14, momentum a 20 y 60 sesiones, volatilidad. Se calculan con los
   **cierres de días anteriores**, así que no cambian durante la sesión; el precio en vivo solo se usa
   para ejecutar y para el stop-loss.
4. **Decide: Claude opina y las reglas ejecutan** (modo híbrido, `MODO_DECISION=auto` o `hibrido`):
   - **Las reglas** llevan la cartera con una **rotación por momentum**: cada 14 días
     (`REBALANCEO_DIAS`) revisan el plan y se quedan con los **4 valores** (`N_POSICIONES`) con más
     momentum a 60 sesiones que cotizan por encima de su media de 50, a partes iguales (~23 % cada
     uno). Entre revisiones no operan: pocas comisiones y no persiguen el ruido. La revisión espera
     a que estén abiertas las dos bolsas, para vender y comprar a la vez.
   - **Claude** (`claude-haiku-5-5` por defecto) no da órdenes: da su **opinión sobre cada valor**
     (postura e interés de 1 a 5), con indicadores, el ranking de las reglas y noticias, y el
     sistema la aplica:
     - «vender» o «evitar» saca el valor del plan y, si está en cartera, se vende ya;
     - el interés sube o baja el valor en el ranking (cada punto sobre 3 = 5 puntos de momentum);
     - «comprar» con interés 4–5 compra ya si hay hueco y el valor está sobre su media de 50.

     Sus opiniones valen 5 días. Si Claude falla o no hay clave, las reglas siguen solas.
     Se le consulta **cuando hay novedades** (`CLAUDE_MODO=eventos`):
     - al arrancar y al empezar cada sesión;
     - cuando abre una bolsa;
     - si un valor se mueve un 2 % o más desde la última consulta (`UMBRAL_MOVIMIENTO_PCT`);
     - si una posición está a 2 puntos del stop-loss o de la toma de beneficios;
     - si un valor cambia de tendencia;
     - y, aunque no pase nada, cada 2 horas (`CLAUDE_REVISION_MIN`).

     Como mucho 12 veces al día (`CLAUDE_MAX_DIA`).

     **Noticias**: en cada consulta (solo en modo real) Claude recibe hasta 3 titulares de los
     últimos 3 días por valor, sacados gratis del buscador de Yahoo Finance y refrescados como
     mucho cada 30 min. Los valores de EE. UU. se buscan por ticker y los demás por nombre de
     empresa. Se le pide contrastarlos con los indicadores y no operar solo por un titular.
     De las noticias de fuentes fiables (agencias, prensa económica, comunicados oficiales; no
     blogs de opinión) de las últimas 24 h que nombran a la empresa, lee además el principio del
     artículo (unos 2.000 caracteres, como mucho 4 por consulta, cada uno se descarga una sola
     vez). Los artículos de pago se quedan en titular. Se ven en el panel en «Noticias que ve
     Claude», con la marca «leída» en los que ha leído.
     `NOTICIAS=false` las desactiva. La cartera de solo reglas no usa noticias.
   - Otros modos: `MODO_DECISION=reglas` (solo la rotación) o `claude` (Claude da las órdenes
     él solo; en la simulación de 2 años fue demasiado prudente y se quedó casi todo en efectivo).
   - **Por qué así**: en el histórico de 2022 a 2026 la rotación por momentum ganó al SPY con menos
     caída. Las reglas anteriores (comprar fuerza a diario) perdían dinero en comisiones. Claude solo
     con precios fue prudente de más. Juntos, cada uno hace lo que mejor se le da: las reglas,
     estar invertido en lo que sube; Claude, ver lo que los números no dicen.
5. **Aplica límites de riesgo** que ningún decisor puede saltarse: máx. 25 % por valor, mín. 5 % en
   efectivo (`MIN_EFECTIVO_PCT`), stop-loss −8 %, toma de beneficios parcial +20 % (una vez), 10 días sin recomprar
   tras vender, sin apalancamiento ni cortos, **máx. 8 operaciones al día** (`MAX_OPERACIONES_DIA`),
   **3 días mínimos en cartera** antes de vender salvo stop-loss (`MIN_DIAS_POSICION`), y
   **freno de pérdidas**: con −25 % sobre el capital inicial solo puede vender.
6. **Recuerda**: a Claude se le pasan sus últimas 5 opiniones y las
   últimas 10 operaciones, para que siga un plan en vez de empezar de cero en cada turno.
7. **Ejecuta** a través del broker simulado: precio real + deslizamiento de 0,05 % en contra +
   comisión (0,1 %, mínimo 1 $). Todo queda en SQLite (`trading.db`).
8. **Compara**: en paralelo lleva una segunda cartera que parte del mismo punto y con los mismos
   precios y límites, pero que **solo sigue las reglas**. El panel muestra para el agente, esa cartera
   y el SPY la rentabilidad, la caída máxima, la volatilidad, el Sharpe, las operaciones y las
   comisiones. Es la forma de saber si Claude compensa lo que cuesta. Para medirlo desde cero,
   pulsa **Reiniciar** al conectar Claude.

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

Con Claude conectado, los selectores **Modelo** (Haiku, Sonnet u Opus) y **Claude decide** («cuando
haya novedades» o cada N ciclos) cambian el ajuste al momento y lo guardan en `.env`. Con Claude conectado, las reglas
dejan de decidir y entre dos turnos de Claude solo actúan el stop-loss y la toma de beneficios.

Abre <http://localhost:8000>. El piloto automático arranca solo (`AUTO_INICIO=true`) y el agente
opera mientras el servidor siga encendido. **Comprobar ahora** fuerza una comprobación.

> En Windows con restricciones de seguridad usa `python -m pip` y `python -m uvicorn`.

Sin interfaz:

```bash
python -m agente.main                                   # una comprobación en modo real
MODO_MERCADO=replay python -m agente.main --ciclos 120 --reiniciar --reglas   # prueba con histórico
python -m unittest discover tests -v                    # tests
```

### Simulación de años anteriores (backtest)

```bash
python -m agente.simulacion --anos 2                 # híbrido (principal) frente a solo reglas y el SPY
python -m agente.simulacion --anos 2 --solo-claude   # Claude da las órdenes él solo
python -m agente.simulacion --anos 2 --reglas        # solo reglas, sin gastar API
python -m agente.simulacion --anos 2 --capital 10839 # con otro capital
```

Recorre el histórico real sesión a sesión. Cada decisor solo ve los cierres hasta ese día. Claude
los recibe **a ciegas**, para que no use lo que sabe de cómo fue el mercado:
- los valores van con nombres ocultos (VALOR_A, VALOR_B...);
- no hay fechas, solo el número de sesión;
- los precios están reescalados a base 100.

No hay noticias, porque Yahoo solo da las de los últimos días. Hace una consulta a Claude por
sesión, unas 500 en dos años. Los resultados (JSON y base de datos) quedan en `simulaciones/`.

## El panel

- Valor de la cartera, rentabilidad, efectivo y máxima caída.
- Comparación con «comprar y mantener» el S&P 500 (SPY) con el mismo capital.
- **¿Aporta algo Claude?**: el agente frente a la cartera paralela de solo reglas y al SPY.
- **Dos pestañas, una por cartera**: «🧠 Agente» y «📐 Solo reglas». Cada una muestra su valor,
  posiciones, razonamientos y operaciones; las dos deciden por su cuenta con los mismos precios.
- **Cuenta atrás**: cuánto falta para la próxima comprobación del mercado, para la próxima
  revisión de Claude (antes si hay novedades) y, con las bolsas cerradas, para la próxima apertura.
  Las operaciones no tienen hora fija: solo se hacen si el decisor ve motivo.
- Posiciones abiertas con P&L y reparto de la cartera.
- **Qué ha hecho y por qué**: en cada decisión, cada compra y venta con su explicación, las
  posiciones que mantiene y por qué, las órdenes que los límites de riesgo no dejaron pasar y
  la visión general del decisor.
- **Oportunidades**: la última opinión del decisor sobre cada valor (comprar, vigilar,
  mantener, vender o evitar), con su interés de 1 a 5 y el motivo, de más a menos interesante.
- Tabla de mercado con indicadores y la fuente de cada precio (real o sintético).
- Historial de operaciones con comisión, beneficio realizado y motivo.

## API

| Método | Ruta | |
|---|---|---|
| GET | `/api/estado?cuenta=agente` | Resumen, posiciones, mercado, avisos (`cuenta=reglas` para la paralela) |
| GET | `/api/historial` | Evolución del valor y de la referencia |
| GET | `/api/operaciones?cuenta=agente` | Últimas operaciones de esa cartera |
| GET | `/api/decisiones?cuenta=agente` | Razonamientos y rechazos de esa cartera |
| GET | `/api/oportunidades?cuenta=agente` | Última opinión del decisor sobre cada valor |
| POST | `/api/ciclo?n=1` | Comprueba ahora (real) o avanza n sesiones (replay) |
| POST | `/api/auto?activo=true&velocidad=3` | Piloto automático |
| POST | `/api/reiniciar` | Vuelve al capital inicial |
| POST | `/api/ajustes` | `{"modelo": "claude-sonnet-5-5", "claude_modo": "eventos"}` (o `"ciclos"` con `"claude_cada": 3`): guarda en `.env` y aplica sin reiniciar |

## Estructura

```
agente/
├── config.py         # variables de entorno
├── mercado.py        # Yahoo Finance / sintético, conversión a USD/EUR, replay
├── indicadores.py    # SMA, RSI, momentum, volatilidad
├── cartera.py        # efectivo, posiciones fraccionadas, comisiones
├── horario.py        # bolsas abiertas/cerradas
├── broker.py         # ejecución de órdenes (hoy: simulado)
├── estrategia.py     # reglas + límites de riesgo
├── claude_agente.py  # decisor con Claude (salida JSON validada)
├── noticias.py       # titulares y principio de artículos de Yahoo Finance para Claude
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
