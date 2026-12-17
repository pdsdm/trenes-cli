# trenes

Busca, planifica y compra trenes en España desde la terminal: Renfe, Ouigo e Iryo.

Das una regla, por ejemplo «viernes por la tarde, vuelta el domingo por la noche, todo el mes». La CLI encuentra las fechas, compara los operadores y abre cada compra para que pagues.

> No oficial. Sin relación con Renfe, Ouigo o Iryo. Sus webs pueden cambiar en cualquier momento.

## Instalar

Necesitas Python 3.12, [uv](https://docs.astral.sh/uv/) y Google Chrome, en macOS o Linux. Chrome se usa para buscar en Ouigo.

```sh
uv tool install .
trenes --help
```

## Usar

```sh
trenes personas añadir ana --nombre Ana --apellidos "García López" --descuento familia-general
trenes buscar Madrid Barcelona -d viernes --desde 16:00
trenes buscar Madrid Barcelona -d 5/2 -r 7/2 --adultos 2 --descuento familia-general,ninguno
trenes plan Madrid Barcelona --ida viernes@tarde --vuelta domingo@noche --mes febrero \
  --para ana --max 60 --nombre feb
trenes iryo feb
trenes ver feb --viaje 2
trenes editar feb --viaje 2 --vuelta renfe:20:30
trenes editar feb --viaje 3 --saltar
trenes actualizar feb
trenes comprar feb
trenes marcar feb --viaje 1 --estado pagado --localizador ABC123
```

- Franjas: `16:00-21:00`, o `madrugada` (00:00-05:59), `mañana` (06:00-13:59), `tarde` (14:00-21:00), `noche` (19:00-23:59) y `cualquiera`. `tarde` y `noche` coinciden de 19:00 a 21:00.
- Fechas: `2027-02-05`, `5/2`, `viernes`, `hoy`, `mañana`. Meses: `febrero` o `2027-02`.
- `--max` es por persona y trayecto, con el descuento incluido. `editar` no acepta un tren más caro sin `--sin-maximo`. Esa opción solo quita el límite de precio.
- `--prefiere` es `mejor`, `precio`, `rapido`, `primero` o `ultimo`. `mejor` suma al precio 12 € por hora de viaje y 10 € por transbordo, por persona, y 3 € por cada pago.
- `--directo` muestra solo trenes sin transbordo.
- `buscar` oculta una conexión si otro tren es mejor en hora, precio y transbordos. `--todo` la muestra. `--abrir iryo` abre la web del operador.
- `buscar` y `plan` guardan los precios de Renfe y Ouigo durante 15 minutos. Si repites la misma búsqueda, la CLI usa esos precios y muestra la hora de la consulta. Con `--actualizar` consulta otra vez. `trenes actualizar`, `vigilar` y `comprar` siempre consultan otra vez.
- `--tiempos` muestra el número de consultas y lo que tardan.
- Los totales son para todos los viajeros.
- `--json` funciona en `buscar`, `plan`, `ver`, `editar`, `actualizar`, `planes` y `estaciones`. Los precios van en céntimos.
- Los nombres en inglés (`search`, `buy`, `--back`…) también funcionan.

## Presupuesto, avisos y calendario

```sh
trenes plan Madrid Barcelona --ida viernes@tarde --vuelta domingo@tarde --mes febrero \
  --para ana --llega-antes 23:00 --nombre casa
trenes comparar casa
trenes optimizar casa --presupuesto 250 --aplicar
trenes historial casa
trenes vigilar casa --cada 6
trenes vigilar casa --parar
trenes calendario casa
trenes interfaz casa
```

- `--presupuesto` es para todo el plan y todos los viajeros. `optimizar` busca menos horas, menos transbordos y menos pagos sin pasar de ese total. Sin `--aplicar` solo muestra el resultado. Si faltan precios, muestra un subtotal y los viajes pendientes. Para guardar un plan incompleto, añade `--aplicar --parcial`. Si ya has comprado un tramo, conserva esa compra y solo cambia el otro.
- `--llega-antes` es la última hora de llegada de cada trayecto. `editar` tampoco acepta un tren que llega más tarde.
- `historial` usa los precios que guardas con `plan`, `actualizar`, `iryo` y `vigilar`. No predice precios.
- `vigilar` usa launchd en macOS y cron en Linux. El ordenador tiene que estar encendido y conectado. No consulta Iryo. `--una-vez` consulta ahora. Si ya has comprado un tramo, avisa de los cambios del otro.
- `calendario` crea un archivo `.ics` con los trenes pagados. `--todo` incluye los demás.
- `interfaz` abre una pantalla para revisar y cambiar planes con el teclado. Las compras se hacen con `trenes comprar`.

## Fechas flexibles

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
- Las fechas nuevas se buscan solo en Renfe. Para añadir Ouigo, usa `--operadores renfe,ouigo` en `encontrar`. Son muchas consultas: lee antes los [límites](#límites). Iryo no se consulta.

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
| Ouigo | Automáticos, con Chrome | Trenes, tarifa, viajeros, nombres y descuento |
| Iryo | Copias la página y la CLI lee el portapapeles | Ruta y fecha |

Iryo bloquea los navegadores automáticos. `trenes iryo` abre su web en tu navegador normal. Selecciona todo y copia (Cmd+A, Cmd+C). La CLI detecta la copia, comprueba la fecha y el sentido, y abre la página siguiente. También puedes pegar el texto en la terminal o escribir un tren a mano.

Renfe usa dos webs: la antigua hasta el 24 de enero de 2027 y la nueva desde el 25. Una ida y vuelta que cruza esa fecha necesita dos compras.

## Comprar

`trenes comprar` comprueba otra vez cada precio, abre la web, te dice los pasos y espera tu respuesta. Siempre pagas en la web del operador. La CLI no guarda datos de tarjetas bancarias y no pulsa ningún botón de pago.

Un enlace completo de Ouigo crea una reserva temporal en su web. Ábrelo solo si quieres comprar.

Si un viaje necesita dos compras, la CLI comprueba las dos antes de abrir la primera. Usa `trenes marcar PLAN --viaje 1 --tramo ida --estado pagado` para apuntar una sola.

Un precio de Iryo con más de 12 horas necesita tu confirmación o una copia nueva.

La CLI apunta cada compra antes de abrir la web. No la abre otra vez hasta que das el resultado.

## Límites

- Solo adultos. Sin niños ni elección de asiento.
- Un descuento por persona.
- Una compra admite 9 viajeros.
- Las condiciones de un operador pueden prohibir la búsqueda automática. Las [condiciones de Ouigo](https://www.ouigo.com/es/condiciones-generales-de-venta-ouigo) prohíben los robots que extraen contenido. Usa `--operadores renfe,iryo` para no consultar Ouigo.
- La CLI no compara las condiciones de las tarifas. Léelas en la web antes de pagar.

## Datos

Los planes, los viajeros, el historial y los precios recientes están en `~/.config/trenes`. Solo tu usuario puede leerlos. No hay servidor ni telemetría. Un enlace de compra de Ouigo contiene los nombres de los viajeros y su tipo de descuento.

## Créditos

Partes del código vienen de [renfe-cli](https://github.com/luisgonzaleznf/renfe-cli), de Luis González, y de [ouigo-iryo](https://github.com/zheng2026/ouigo-iryo), de Jade Zheng. Los dos usan la licencia MIT. Mira `licenses/`.
