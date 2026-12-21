# Arquitectura de trenes

El punto de entrada es `trenes.cli:main`. Los comandos y sus alias se registran en [application.py](../src/trenes/cli/application.py). La interfaz interactiva se carga al ejecutar `trenes interfaz`.

## Dónde hacer un cambio

Todas las rutas de la tabla parten de `src/trenes/`.

| Área | Código | Responsabilidad |
|---|---|---|
| Terminal | `cli/` | Interpretar argumentos, pedir confirmación y presentar tablas o JSON |
| Interfaz interactiva | `tui.py`, `formatting.py` | Gestionar las pantallas y compartir con la CLI el formato de trenes y estados |
| Datos básicos | `core/` | Representar trenes y tarifas, definir y comprobar el formato de los planes, resolver estaciones, interpretar fechas y calcular descuentos |
| Consultas | `operators/`, `browser.py` | Consultar cada operador y convertir sus respuestas en resultados de búsqueda |
| Planificación | `planning/` | Buscar trenes, seleccionar trayectos y comparar precios, presupuestos y fechas |
| Datos locales | `storage/` | Leer y escribir planes, perfiles, personas, historial, caché y copias de Iryo |
| Avisos | `monitoring/` | Detectar cambios, enviar notificaciones y programar consultas |
| Compra y calendario | `purchase.py`, `ics.py` | Preparar compras en la web del operador y exportar viajes |
| Estaciones | `data/` | Distribuir los catálogos JSON que carga `core/stations.py` |

## Cómo se ejecuta un plan

1. `cli/plans.py` interpreta los argumentos de `trenes plan`. Las opciones compartidas y la validación de viajeros están en `cli/common.py`.
2. `core/schedule.py` convierte las reglas semanales en fechas concretas. `planning/planner.py` construye las consultas, comprueba los precios disponibles en caché y pide los que faltan a los operadores.
3. El planificador aplica las restricciones y selecciona trenes. `planning/optimizer.py` compara combinaciones para un presupuesto y `planning/flexible.py` explora fechas cercanas. Los tramos ya comprometidos se conservan.
4. `storage/store.py` guarda el plan. `storage/history.py` registra los precios que usa `planning/advice.py` para recomendar cuándo comprar.
5. `cli/display.py` prepara las tablas. Los comandos con `--json` devuelven datos para otros programas, con importes en céntimos.

## Cómo se ejecuta un aviso

`cli/alerts.py` coordina `trenes vigilar`. Para una consulta puntual, `--una-vez` actualiza el plan y usa `monitoring/watch.py` para comparar los precios anteriores con los nuevos. `monitoring/notifications.py` envía los avisos al escritorio. Las consultas periódicas se instalan y retiran en `monitoring/scheduler.py`, que usa launchd en macOS y cron en Linux.

## Pruebas y distribución

```sh
uv run ruff check
uv run mypy
uv run pytest -q tests/unit
uv run pytest -q tests/integration
uv run pytest -q
uv build
```

`uv run mypy` comprueba los tipos de todo `src/trenes`. Las pruebas unitarias cubren reglas y transformaciones aisladas. Las de integración ejercitan varios módulos juntos, incluidos los comandos y las pantallas. [conftest.py](../tests/conftest.py) usa una carpeta temporal como `TRENES_HOME` y bloquea el arranque de Chrome durante las pruebas. Las respuestas de ejemplo están en `tests/fixtures/`.

Al añadir un comando, registra sus alias en `cli/application.py`, prueba su salida desde `tests/integration/` y actualiza la [referencia](commands.md). Si cambia cómo debe usarlo un agente, revisa también [la guía para agentes](../skills/trenes/SKILL.md).
