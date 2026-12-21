<div align="center">

# trenes

Busca, planifica y compra trenes de Renfe, Ouigo e Iryo desde la terminal.

<a href="https://github.com/pdsdm/trenes-cli/blob/main/docs/assets/demo.mp4"><img src="https://raw.githubusercontent.com/pdsdm/trenes-cli/main/docs/assets/demo.gif" alt="Sesión de terminal: busca trenes de Madrid a Barcelona, planifica cuatro fines de semana, añade los precios de Iryo, ajusta el presupuesto y abre la compra" width="100%"></a>

<sub>Los precios son de ejemplo. <a href="https://github.com/pdsdm/trenes-cli/blob/main/docs/assets/demo.mp4">Vídeo en MP4</a></sub>

</div>

Para ir a Barcelona los cuatro fines de semana de febrero compras ocho trenes. En las webs repites la búsqueda para cada fecha. Con `trenes` escribes la regla:

```sh
trenes plan Madrid Barcelona --ida viernes@tarde --vuelta domingo@tarde --mes febrero --nombre feb
```

La CLI calcula las fechas, consulta Renfe y Ouigo, y elige un tren para cada trayecto según precio, duración y transbordos. Puedes cambiar los que no te gusten. Luego `trenes comprar feb` abre la web del operador y pagas allí.

> [!NOTE]
> Proyecto no oficial, sin relación con Renfe, Ouigo o Iryo. Sus webs pueden cambiar en cualquier momento.

## Instalar

Necesitas Python 3.12 o posterior, [uv](https://docs.astral.sh/uv/) y Google Chrome, en macOS o Linux. Chrome se usa para buscar en Iryo, y en Ouigo solo si su web cambia de formato.

```sh
uv tool install git+https://github.com/pdsdm/trenes-cli
trenes --help
```

## Primeros pasos

Busca los trenes de un día:

```sh
trenes buscar Madrid Barcelona -d viernes --desde 16:00
```

Guarda los datos de quien viaja. La CLI usa su descuento en los planes:

```sh
trenes personas añadir ana --nombre Ana --apellidos "García López" --descuento familia-general
trenes personas completar ana
trenes personas añadir leo --nombre Leo --apellidos "García López" --nacimiento 01/06/2024
```

Con la fecha de nacimiento, la CLI sabe si cada persona es adulto, niño (4 a 13 años) o bebé (0 a 3 años) el día del viaje. Un niño o un bebé no necesita documento. Para buscar sin personas guardadas, usa `--ninos` y `--bebes`:

```sh
trenes buscar Madrid Barcelona -d viernes --adultos 2 --ninos 1 --bebes 1
trenes plan Madrid Barcelona --ida viernes@tarde --mes febrero --para ana,leo --nombre familia
```

`completar` pregunta el email, el teléfono, la fecha de nacimiento, el documento y el carné de descuento. Son opcionales. La compra guiada de Ouigo usa el email y el teléfono. Las de Renfe e Iryo usan también el documento. Con familia numerosa, las dos usan el documento, la comunidad y el número del carné.
También pregunta si el viajero necesita asistencia (movilidad reducida, acompañante, Renfe Atendo) y si tiene carné joven. Ninguna de esas respuestas cambia el precio.

Crea un plan para el mes y ábrelo para cambiar trenes con el teclado:

```sh
trenes plan Madrid Barcelona --ida viernes@tarde --vuelta domingo@noche --mes febrero \
  --para ana --nombre feb
trenes interfaz feb
```

`trenes` sin argumentos abre la misma pantalla en una terminal. En la lista de planes, `n` busca trenes. `g` guarda la búsqueda como plan. Dentro de un plan, `p` sale y ejecuta `trenes comprar`.

Algunos comandos también tienen nombres en inglés:

```sh
trenes search Madrid Barcelona -d friday --after 16:00
trenes plan Madrid Barcelona --out friday@afternoon --back sunday@night --month 2027-02 --for ana --name february
trenes buy february
```

Si haces el mismo viaje cada mes, guarda ese plan como perfil. `usar` crea el plan del mes siguiente:

```sh
trenes perfiles guardar casa feb --presupuesto 250 --objetivo 30
trenes perfiles usar casa
```

## Guía de comandos

Consulta la [referencia completa](docs/commands.md) o ejecuta `trenes COMANDO --help` para ver sus opciones.

| Quiero… | Ejemplo |
|---|---|
| [Ver los precios de un mes](docs/commands.md#precios-de-un-mes) | `trenes precios Madrid Barcelona --mes febrero` |
| [Comparar días cercanos](docs/commands.md#fechas-flexibles) | `trenes cambios feb` |
| [Ajustar el presupuesto](docs/commands.md#presupuesto-avisos-y-calendario) | `trenes optimizar feb --presupuesto 250` |
| [Recibir un aviso si baja el precio](docs/commands.md#avisos-de-precios) | `trenes vigilar feb --ahorro 15%` |
| [Consultar el historial](docs/commands.md#presupuesto-avisos-y-calendario) | `trenes historial feb` |
| [Revisar el plan en el navegador](docs/commands.md#web-local) | `trenes web` |

## Comprar

`trenes comprar feb` vuelve a comprobar los precios, pregunta qué extras necesitas y abre la web del operador. En Ouigo, Iryo y la web nueva de Renfe, si el plan usa personas guardadas, rellena la web y se para en el pago. Tú confirmas la compra y pagas allí. La CLI no guarda datos bancarios. Abrir el enlace completo de Ouigo puede crear una reserva temporal.

Consulta [cómo registrar una compra](docs/commands.md#comprar), los [descuentos](docs/commands.md#descuentos) y las [particularidades de cada operador](docs/commands.md#operadores).

## Agentes de IA

Hay dos formas de dar la CLI a un agente: un plugin para Claude Code, o el servidor MCP para cualquier cliente.

Plugin de Claude Code. Incluye la skill y el servidor MCP. Necesita [uv](https://docs.astral.sh/uv/):

```sh
claude plugin marketplace add pdsdm/trenes-cli
claude plugin install trenes@trenes-cli
```

Servidor MCP para otros clientes (Claude Desktop, Cursor, VS Code…). Añade esto a su configuración:

```json
{"mcpServers": {"trenes": {"command": "uvx", "args": ["--from", "trenes[mcp] @ git+https://github.com/pdsdm/trenes-cli", "trenes", "mcp"]}}}
```

Si ya tienes `trenes` instalado con el extra `mcp`, usa `{"command": "trenes", "args": ["mcp"]}`. Más datos en [Servidor MCP](docs/commands.md#servidor-mcp).

[`skills/trenes/SKILL.md`](skills/trenes/SKILL.md) enseña a un agente a usar la CLI sin MCP. Para copiarla a mano:

```sh
git clone https://github.com/pdsdm/trenes-cli
mkdir -p ~/.claude/skills
cp -r trenes-cli/skills/trenes ~/.claude/skills/
```

Después pide, por ejemplo: «Busca trenes a Barcelona todos los viernes de febrero por menos de 250 €».

## Límites

- Niños y bebés cuentan en los precios. La compra guiada solo los rellena en Ouigo, en Iryo y en la web nueva de Renfe, y solo si son personas guardadas con fecha de nacimiento (`--para`). En Iryo y en la web antigua de Renfe, el precio de un niño es una estimación (`≈`). El asiento exacto lo eliges en la web.
- La compra guiada de Iryo está probada en la web hasta la página de Pago, sin pagar: un adulto, dos adultos, ida y vuelta, familia numerosa general, un niño y un bebé, mascota y asiento de ventana. La familia numerosa especial solo llegó a Pasajeros. La maleta, los extras y el asiento en la vuelta, y más de dos adultos, no se han probado. Mira `docs/commands.md`.
- Un descuento por persona.
- Una compra admite 9 viajeros.
- Las condiciones de un operador pueden prohibir la búsqueda automática. Las [condiciones de Ouigo](https://www.ouigo.com/es/condiciones-generales-de-venta-ouigo) prohíben los robots que extraen contenido. Usa `--operadores renfe,iryo` para no consultar Ouigo.
- Iryo usa una ventana de Chrome con su propio perfil (`~/.config/trenes/iryo-chrome`). La CLI carga la página una vez y después pide solo la búsqueda de cada día: un mes tarda unos 12 segundos. La ventana se minimiza cuando llega la primera respuesta. Si Iryo pide comprobar que eres una persona, la CLI te lo dice: marca tú la casilla en esa ventana. La CLI hace como máximo 300 consultas cada 30 minutos, entre todos los comandos. Si Iryo rechaza una consulta, la CLI espera 30 minutos.
- `trenes tarifas` compara lo que incluye cada tarifa, pero no todas sus condiciones. Léelas en la web antes de pagar.

## Datos

Los planes, los perfiles, los viajeros, el historial, los precios recientes y los que copias de Iryo están en `~/.config/trenes`. Solo tu usuario puede leerlos. No hay servidor ni telemetría. `trenes personas lista` oculta el número de documento, salvo los tres últimos caracteres. Un enlace de compra de Ouigo contiene los nombres de los viajeros, su tipo de descuento y el número del carné.

## Desarrollo

La [guía de arquitectura](docs/architecture.md) explica dónde está cada función y cómo ejecutar las pruebas. La [hoja de ruta](docs/roadmap.md) recoge las próximas mejoras.

```sh
git clone https://github.com/pdsdm/trenes-cli
cd trenes-cli
uv run pytest
uv run trenes --help
```

## Créditos

Partes del código vienen de [renfe-cli](https://github.com/luisgonzaleznf/renfe-cli), de Luis González, y de [ouigo-iryo](https://github.com/zheng2026/ouigo-iryo), de Jade Zheng. Los dos usan la licencia MIT. Mira `licenses/`.

## Licencia

[MIT](LICENSE).

mcp-name: io.github.pdsdm/trenes
