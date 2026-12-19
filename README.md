<div align="center">

# trenes

Busca, planifica y compra trenes de Renfe, Ouigo e Iryo desde la terminal.

<a href="docs/demo.mp4"><img src="docs/demo.gif" alt="Sesión de terminal: busca trenes de Madrid a Barcelona, planifica cuatro fines de semana, añade los precios de Iryo, ajusta el presupuesto y abre la compra" width="100%"></a>

<sub>Los precios son de ejemplo. <a href="docs/demo.mp4">Vídeo en MP4</a></sub>

</div>

Para ir a Barcelona los cuatro fines de semana de febrero compras ocho trenes. En las webs repites la búsqueda para cada fecha. Con `trenes` escribes la regla:

```sh
trenes plan Madrid Barcelona --ida viernes@tarde --vuelta domingo@tarde --mes febrero --nombre feb
```

La CLI calcula las fechas, consulta Renfe y Ouigo, y elige un tren para cada trayecto según precio, duración y transbordos. Puedes cambiar los que no te gusten. Luego `trenes comprar feb` abre la web del operador y pagas allí.

> [!NOTE]
> Proyecto no oficial, sin relación con Renfe, Ouigo o Iryo. Sus webs pueden cambiar en cualquier momento.

## Instalar

Necesitas Python 3.12, [uv](https://docs.astral.sh/uv/) y Google Chrome, en macOS o Linux. Chrome se usa para buscar en Iryo, y en Ouigo solo si su web cambia de formato.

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
```

Crea un plan para el mes y ábrelo para cambiar trenes con el teclado:

```sh
trenes plan Madrid Barcelona --ida viernes@tarde --vuelta domingo@noche --mes febrero \
  --para ana --nombre feb
trenes interfaz feb
```

Los comandos también tienen nombres en inglés:

```sh
trenes search Madrid Barcelona -d friday --after 16:00
trenes plan Madrid Barcelona --out friday@afternoon --back sunday@night --month 2027-02 --for ana --name feb
trenes buy feb
```

Si haces el mismo viaje cada mes, guarda ese plan como perfil. `usar` crea el plan del mes siguiente:

```sh
trenes perfiles guardar casa feb --presupuesto 250 --objetivo 30
trenes perfiles usar casa
```

Abre las compras:

```sh
trenes comprar feb
```

## Comandos

| Comando | Para qué sirve |
|---|---|
| `trenes buscar` | Busca una fecha, o una ida y vuelta |
| `trenes precios` | Muestra el precio más bajo de cada día de un mes |
| `trenes estaciones` | Busca una estación o su código |
| `trenes plan` | Planifica el mismo viaje en muchas fechas |
| `trenes encontrar` | Crea un plan y busca fechas cercanas más baratas |
| `trenes planes` | Lista los planes guardados |
| `trenes ver` | Muestra un plan, o todos los trenes de un viaje |
| `trenes editar` | Salta un viaje o elige otro tren |
| `trenes actualizar` | Consulta otra vez los precios |
| `trenes iryo` | Añade los precios de Iryo que copias de su web |
| `trenes comparar` | Compara combinaciones, de la más barata a la más cómoda |
| `trenes optimizar` | Busca los viajes más cómodos dentro de un presupuesto |
| `trenes cambios` | Busca fechas cercanas más baratas para un plan |
| `trenes historial` | Muestra cómo han cambiado los precios |
| `trenes aconsejar` | Dice si un precio es bajo, normal o caro |
| `trenes vigilar` | Consulta los precios cada pocas horas y avisa |
| `trenes interfaz` | Abre los planes en una pantalla interactiva |
| `trenes comprar` | Abre cada compra lista para que pagues |
| `trenes marcar` | Apunta a mano el resultado de una compra |
| `trenes calendario` | Crea un archivo `.ics` con los trenes pagados |
| `trenes perfiles` | Repite los mismos viajes otro mes |
| `trenes personas` | Gestiona los viajeros guardados |

`trenes COMANDO --help` muestra todas las opciones. Los nombres en inglés (`search`, `buy`, `--back`…) también funcionan.

<details>
<summary><b>Buscar y planificar: ejemplos, franjas y opciones</b></summary>

```sh
trenes buscar Madrid Barcelona -d 5/2 -r 7/2 --adultos 2 --descuento familia-general,ninguno
trenes plan Madrid Barcelona --ida viernes@tarde --vuelta domingo@noche --mes febrero \
  --para ana --max 60 --nombre feb
trenes ver feb --viaje 2
trenes editar feb --viaje 2 --vuelta renfe:20:30
trenes editar feb --viaje 3 --saltar
trenes marcar feb --viaje 1 --estado pagado --localizador ABC123
```

- Franjas: `16:00-21:00`, o `madrugada` (00:00-05:59), `mañana` (06:00-13:59), `tarde` (14:00-21:00), `noche` (19:00-23:59) y `cualquiera`. `tarde` y `noche` coinciden de 19:00 a 21:00.
- Fechas: `2027-02-05`, `5/2`, `viernes`, `hoy`, `mañana`. Meses: `febrero` o `2027-02`.
- `--max` es por persona y trayecto, con el descuento incluido. `editar` no acepta un tren más caro sin `--sin-maximo`. Esa opción solo quita el límite de precio.
- `--prefiere` es `mejor`, `precio`, `rapido`, `primero` o `ultimo`. `mejor` suma al precio 12 € por hora de viaje y 10 € por transbordo, por persona, y 3 € por cada pago.
- `--directo` muestra solo trenes sin transbordo.
- `buscar` oculta una conexión si otro tren es mejor en hora, precio y transbordos. `--todo` la muestra. `--abrir iryo` abre la web del operador. `--iryo` la abre y lee el precio cuando copias la página.
- `buscar` y `plan` guardan los precios de Renfe y Ouigo durante 15 minutos, igual que `precios`. Los de Iryo se guardan 12 horas. Si repites la misma búsqueda, la CLI usa esos precios y muestra la hora de la consulta. Con `--actualizar` consulta otra vez. `trenes actualizar`, `vigilar` y `comprar` siempre consultan otra vez. En Iryo, `actualizar` y `vigilar` usan el precio guardado si llegan al [límite](#límites).
- `--tiempos` muestra el número de consultas y lo que tardan.
- Los totales son para todos los viajeros.
- `--json` funciona en `buscar`, `precios`, `plan`, `ver`, `editar`, `actualizar`, `aconsejar`, `planes` y `estaciones`. Los precios van en céntimos.

</details>

<details>
<summary><b>Presupuesto, avisos y calendario</b></summary>

```sh
trenes plan Madrid Barcelona --ida viernes@tarde --vuelta domingo@tarde --mes febrero \
  --para ana --llega-antes 23:00 --nombre casa
trenes comparar casa
trenes optimizar casa --presupuesto 250 --aplicar
trenes historial casa
trenes aconsejar casa
trenes aconsejar casa --viaje 2
trenes vigilar casa --cada 6
trenes vigilar casa --objetivo 30
trenes vigilar casa --ahorro 15%
trenes vigilar casa --minimos
trenes vigilar casa --flexible 1
trenes vigilar casa --parar
trenes calendario casa
trenes interfaz casa
```

- `--presupuesto` es para todo el plan y todos los viajeros. `optimizar` busca menos horas, menos transbordos y menos pagos sin pasar de ese total. Sin `--aplicar` solo muestra el resultado. Si faltan precios, muestra un subtotal y los viajes pendientes. Para guardar un plan incompleto, añade `--aplicar --parcial`. Si ya has comprado un tramo, conserva esa compra y solo cambia el otro.
- `--llega-antes` es la última hora de llegada de cada trayecto. `editar` tampoco acepta un tren que llega más tarde.
- `historial` usa los precios que guardas con `plan`, `actualizar`, `iryo`, `precios` y `vigilar`. No predice precios.
- `aconsejar` compara cada tren pendiente con la mediana de los precios que has guardado: misma ruta, sentido, operador, viajeros y descuentos. Si hay datos, compara solo con la misma antelación, día de la semana y franja. Dice `Comprar` si el precio está un 10 % o más por debajo de la mediana, y `Caro` si está un 10 % o más por encima. Necesita 10 trenes que salen en 5 días distintos. No hace consultas: antes usa `trenes actualizar`. Si faltan datos, `trenes precios` con la misma ruta y los mismos viajeros guarda los de un mes.
- `vigilar` usa launchd en macOS y cron en Linux. El ordenador tiene que estar encendido y conectado. La primera consulta empieza al activarlo. `--una-vez` consulta ahora, sin activar nada. `trenes vigilar` sin plan muestra la última consulta correcta y los fallos. Si ya has comprado un tramo, avisa de los cambios del otro.
- `vigilar --objetivo 30` avisa una sola vez cuando el precio de un viaje llega a 30 € o menos, y otra vez si baja más. El precio es el del viaje en el plan, ida y vuelta, para todos los viajeros. Si ya has comprado un tramo, cuenta solo el otro. No avisa de otras subidas y bajadas, pero sí si un tren se agota. El objetivo queda guardado en el plan. `--objetivo 0` lo quita.
- `vigilar --ahorro 10` avisa cuando un viaje baja 10 € o más desde el precio inicial. `--ahorro 15%` usa un porcentaje. El precio inicial es el del plan al activar la opción, y no cambia aunque el precio suba después. Si cambias las fechas o los viajeros, o compras un tramo, se toma otro precio inicial. Sigue las mismas reglas que `--objetivo`, y puedes usar las dos opciones a la vez. `--ahorro 0` lo quita.
- `vigilar --minimos` avisa también cuando un tren del plan cuesta menos que el mínimo que has guardado para la misma ruta, sentido, operador, viajeros y descuentos. Necesita los mismos datos que `aconsejar`: 10 trenes que salen en 5 días distintos. No cambia los demás avisos. `--sin-minimos` lo quita.
- `vigilar --flexible 1` busca también un día antes y después de cada fecha. Avisa una sola vez si merece la pena cambiar, con las mismas reglas que `cambios`, y otra vez si baja más. Con `--ahorro`, el cambio tiene que ahorrar al menos esa cantidad. No cambia el plan: muestra el comando para revisarlo. Hace más consultas, y en Iryo cuentan para el [límite](#límites). `--flexible 0` lo quita.
- `perfiles guardar` copia la ruta, los días, las franjas, los viajeros y las demás opciones de un plan, pero no los trenes elegidos. `perfiles usar casa` crea `casa-2027-03` y no repite las semanas que ya están en otro plan del perfil. Con `--mes` eliges el mes. No cambia los planes anteriores, no compra y no activa `vigilar`: muestra el comando. Usa el descuento actual de cada persona guardada.
- `calendario` crea un archivo `.ics` con los trenes pagados. `--todo` incluye los demás.
- `interfaz` abre una pantalla para revisar y cambiar planes con el teclado. Marca con `!` los viajes que debes revisar, y `n` va al siguiente. Si un viaje puede costar menos, muestra el ahorro y `c` elige esos trenes. `u` deshace tus cambios, uno a uno, hasta que sales. No deshace compras. `b` pone el presupuesto del plan y muestra cuánto queda. `optimizar --aplicar` y los perfiles también lo guardan. Las compras se hacen con `trenes comprar`.

</details>

<details>
<summary><b>Precios de un mes</b></summary>

```sh
trenes precios Madrid Barcelona --mes febrero
trenes precios Madrid Barcelona --mes febrero --franja tarde --ida-y-vuelta
trenes precios Madrid Barcelona --mes febrero --dias viernes,domingo
trenes precios Madrid Barcelona --mes febrero --detalle
trenes precios Madrid Barcelona --mes febrero --iryo
trenes precios Madrid Barcelona --mes febrero --operadores renfe
```

- Cada día muestra el precio más bajo, para todos los viajeros. El más barato del mes sale en verde.
- `--dias viernes,domingo` consulta solo esos días de la semana. Hace menos consultas y termina antes.
- `--detalle` muestra una línea por día, con el precio de cada operador y la hora de salida.
- Sin precio, el día dice por qué: `sin plazas`, `sin trenes`, `fallo` o `sin consultar`. `≈` marca un precio calculado.
- Consulta cada operador una vez por día y sentido. En Iryo busca 12 días y para. Repite el comando a partir de la hora que muestra, y sigue donde paró. Con `--completo` espera y sigue solo: un mes tarda alrededor de 1 hora. Ctrl+C para, y los precios quedan guardados. `--completo` también funciona en `plan` y `actualizar`. Son muchas consultas: lee antes los [límites](#límites). Con `--operadores renfe` consulta solo Renfe.
- `--iryo` abre las páginas de Iryo de cada día, en grupos de 8, para que las copies. Con `t` + Intro terminas antes. Lo que copias aquí, en `buscar --iryo` o en `trenes iryo` vale 12 horas para todas las búsquedas.
- Si un operador rechaza una consulta, la CLI deja de preguntarle.
- `trenes calendario` es otra cosa: guarda los trenes de un plan en un archivo `.ics`.

</details>

<details>
<summary><b>Fechas flexibles</b></summary>

```sh
trenes encontrar Madrid Barcelona --ida viernes@tarde --vuelta domingo@noche --mes febrero \
  --flexible 1 --presupuesto 250 --nombre feb
trenes cambios feb
trenes cambios feb --viaje 2
trenes cambios feb --viaje 2 --vuelta 2027-02-15 --aplicar
trenes cambios feb --aplicar
```

- `encontrar` crea un plan con las fechas originales. Después busca las mismas franjas los días cercanos y muestra los cambios que ahorran.
- `--flexible` es el número de días antes o después de cada fecha, de 0 a 3. Por defecto, 1.
- `cambios` hace lo mismo con un plan guardado. Con `--viaje` muestra todas las fechas de ese viaje. El plan solo cambia con `--aplicar`.
- Sin `--viaje`, `--aplicar` guarda la mejor combinación. Los viajes no se solapan y los tramos comprados no cambian.
- Un cambio se recomienda si ahorra más de 15 € por persona y día movido, contando también las horas de tren, los transbordos y los pagos.
- Las fechas nuevas se buscan en todos los operadores del plan. Son muchas consultas: lee antes los [límites](#límites). Con `--operadores renfe` consulta solo Renfe.

</details>

## Descuentos

| Descuento | Renfe | Ouigo | Iryo |
|---|---|---|---|
| `familia-general` | 20 % | 20 % | 20 % |
| `familia-especial` | 50 % | 50 % | 50 % |
| `dorada` | 25 %. Avant en fin de semana y regionales, 40 %. Avlo, nada | No | No |
| `estudiante` (ISIC) | No | 10 % | No |

- Ouigo da el precio final y el enlace ya lleva el descuento.
- En Renfe e Iryo la CLI calcula el precio y lo marca con `≈`. Añades el descuento en la web, y allí ves el precio final.
- La familia numerosa no tiene descuento de Renfe en los trenes entre España y Francia.
- La CLI no pide ni guarda el número del carné. Lo escribes en la web.

## Operadores

| | Precios | Enlace de compra |
|---|---|---|
| Renfe | Automáticos | Ruta y fechas. Eliges personas, descuento y tren |
| Ouigo | Automáticos | Trenes, tarifa, viajeros, nombres y descuento |
| Iryo | Automáticos, con Chrome y un límite. También puedes copiar la página | Ruta y fecha |

Iryo puede bloquear la búsqueda automática en cualquier momento. Si falla o faltan precios, cópialos tú. `trenes iryo` abre a la vez todas las páginas del plan en tu navegador normal, en grupos de 8. En cada una, selecciona todo y copia (Cmd+A, Cmd+C), en cualquier orden. La CLI detecta cada copia y la asigna a su viaje por la fecha y el sentido. Con `--a-la-vez 1` abre las páginas de una en una. También puedes pegar el texto en la terminal o escribir un tren a mano.

Renfe usa dos webs: la antigua hasta el 24 de enero de 2027 y la nueva desde el 25. Una ida y vuelta que cruza esa fecha necesita dos compras.

## Comprar

`trenes comprar` comprueba otra vez cada precio, abre la web, te dice los pasos y espera tu respuesta. Siempre pagas en la web del operador. La CLI no guarda datos de tarjetas bancarias y no pulsa ningún botón de pago.

Un enlace completo de Ouigo crea una reserva temporal en su web. Ábrelo solo si quieres comprar.

Si un viaje necesita dos compras, la CLI comprueba las dos antes de abrir la primera. Usa `trenes marcar PLAN --viaje 1 --tramo ida --estado pagado` para apuntar una sola.

Si la CLI no puede comprobar un precio de Iryo, usa el último que tiene. Si tiene más de 12 horas, necesita tu confirmación o una copia nueva.

La CLI apunta cada compra antes de abrir la web. No la abre otra vez hasta que das el resultado.

## Agentes de IA

[`skills/trenes/SKILL.md`](skills/trenes/SKILL.md) enseña a un agente a usar la CLI. Para Claude Code, copia la carpeta en tus skills:

```sh
git clone https://github.com/pdsdm/trenes-cli
mkdir -p ~/.claude/skills
cp -r trenes-cli/skills/trenes ~/.claude/skills/
```

Después pide, por ejemplo: «Busca trenes a Barcelona todos los viernes de febrero por menos de 250 €».

## Límites

- Solo adultos. Sin niños ni elección de asiento.
- Un descuento por persona.
- Una compra admite 9 viajeros.
- Las condiciones de un operador pueden prohibir la búsqueda automática. Las [condiciones de Ouigo](https://www.ouigo.com/es/condiciones-generales-de-venta-ouigo) prohíben los robots que extraen contenido. Usa `--operadores renfe,iryo` para no consultar Ouigo.
- Iryo bloquea tu conexión después de unas 16 consultas seguidas. La CLI hace como máximo 12 cada 30 minutos, entre todos los comandos. `comprar` no espera, pero sus consultas también cuentan. Si Iryo rechaza una consulta, la CLI espera 30 minutos.
- La CLI no compara las condiciones de las tarifas. Léelas en la web antes de pagar.

## Datos

Los planes, los perfiles, los viajeros, el historial, los precios recientes y los que copias de Iryo están en `~/.config/trenes`. Solo tu usuario puede leerlos. No hay servidor ni telemetría. Un enlace de compra de Ouigo contiene los nombres de los viajeros y su tipo de descuento.

## Desarrollo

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
