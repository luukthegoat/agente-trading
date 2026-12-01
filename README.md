# Agente de trading (simulado)

Agente de IA que gestiona una cartera **ficticia** de **1000 €** con cotizaciones de bolsa reales
(Yahoo Finance) y un panel web para ver en directo qué hace y por qué.

> ⚠️ Todo es simulado (paper trading): no se conecta a ningún broker ni mueve dinero real.
> No es asesoramiento financiero.

## Qué hace

Cada **ciclo** (una sesión de bolsa) el agente:

1. **Lee el mercado**: cierres diarios de cada valor, convertidos a euros (EUR/USD real).
   Si Yahoo no responde, usa series sintéticas y lo avisa en el panel.
2. **Calcula indicadores**: SMA20/SMA50, RSI14, momentum a 20 días, volatilidad.
3. **Decide**:
   - **Claude** (`claude-opus-5-5`) si hay `ANTHROPIC_API_KEY`: recibe cartera + indicadores y devuelve
     órdenes en JSON validado por esquema, con su razonamiento en español (cada `CLAUDE_CADA` sesiones).
   - **Reglas** en el resto de sesiones o sin clave: sigue tendencia y momentum, vende debilidad.
4. **Aplica límites de riesgo** que ningún decisor puede saltarse: máx. 25 % por valor, mín. 10 % en
   efectivo, stop-loss −8 %, toma de beneficios parcial +20 % (una vez), 10 sesiones sin recomprar
   tras vender, sin apalancamiento ni cortos.
5. **Ejecuta** con comisión simulada (0,1 %, mínimo 1 €) y lo guarda todo en SQLite.

Modos de mercado:

| `MODO_MERCADO` | Qué hace |
|---|---|
| `replay` (defecto) | Recorre el último año sesión a sesión: ves meses de operativa en minutos |
| `real` | Cada ciclo descarga el último precio (usa velocidad «Tiempo real») |

## Puesta en marcha

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # opcional: añade ANTHROPIC_API_KEY para que decida Claude
uvicorn app.server:app --reload
```

Abre <http://localhost:8000> y pulsa **▶ Piloto automático** o **Avanzar 1 sesión**.

Sin interfaz:

```bash
python -m agente.main --ciclos 120 --reiniciar          # simula 120 sesiones
python -m agente.main --ciclos 120 --reiniciar --reglas # sin Claude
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
| POST | `/api/ciclo?n=1` | Avanza n sesiones |
| POST | `/api/auto?activo=true&velocidad=3` | Piloto automático |
| POST | `/api/reiniciar` | Vuelve a 1000 € |

## Estructura

```
agente/
├── config.py         # variables de entorno
├── mercado.py        # Yahoo Finance / sintético, conversión a EUR, replay
├── indicadores.py    # SMA, RSI, momentum, volatilidad
├── cartera.py        # efectivo, posiciones fraccionadas, comisiones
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
