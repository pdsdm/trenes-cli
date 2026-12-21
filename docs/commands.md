# Comandos de trenes

[Instalación y primeros pasos](../README.md) · [Límites de uso](../README.md#límites)

## Referencia rápida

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
| `trenes web` | Revisa los planes en el navegador, solo desde este ordenador |
| `trenes mcp` | Inicia el servidor MCP para agentes |
| `trenes comprar` | Abre cada compra lista para que pagues |
| `trenes tarifas` | Compara las tarifas de un viaje con los extras que necesitas |
| `trenes marcar` | Apunta a mano el resultado de una compra |
| `trenes calendario` | Crea un archivo `.ics` con los trenes pagados |
| `trenes perfiles` | Repite los mismos viajes otro mes |
| `trenes personas` | Gestiona los viajeros guardados y sus datos |
| `trenes version` | Muestra la versión instalada |

`trenes COMANDO --help` muestra todas las opciones. Algunos comandos y opciones tienen alias en inglés, como `search`, `buy` y `--back`.

## Buscar y planificar

```sh
trenes buscar Madrid Barcelona -d 5/2 -r 7/2 --adultos 2 --descuento familia-general,ninguno
trenes plan Madrid Barcelona --ida viernes@tarde --vuelta domingo@noche --mes febrero \
  --para ana --max 60 --nombre feb
trenes buscar Madrid Barcelona -d 5/2 --adultos 2 --ninos 1 --bebes 1
trenes plan Madrid Barcelona --ida viernes --mes febrero --para ana,leo --nombre familia
trenes ver feb --viaje 2
trenes editar feb --viaje 2 --vuelta renfe:20:30
trenes editar feb --viaje 3 --saltar
trenes marcar feb --viaje 1 --estado pagado --localizador ABC123
```

- Franjas: `16:00-21:00`, o `madrugada` (00:00-05:59), `mañana` (06:00-13:59), `tarde` (14:00-21:00), `noche` (19:00-23:59) y `cualquiera`. `tarde` y `noche` coinciden de 19:00 a 21:00.
- Fechas: `2027-02-05`, `5/2`, `viernes`, `hoy`, `mañana`. Meses: `febrero` o `2027-02`.
- Niños y bebés: `--ninos N` (`--children`) y `--bebes N` (`--babies`), en `buscar`, `precios`, `plan` y `cambios`. Un niño tiene de 4 a 13 años y un bebé de 0 a 3 años, el día del viaje. Con `--para`, la CLI calcula el grupo de cada persona con su fecha de nacimiento (`trenes personas añadir leo --nombre Leo --apellidos Pérez --nacimiento 01/06/2024`) y no admite `--ninos` ni `--bebes`. Si una persona cambia de grupo dentro del periodo del plan, la CLI para y pide un periodo más corto. Un niño o un bebé no necesita documento, email ni teléfono guardados. Hace falta al menos un adulto. Las reglas salen de las páginas de [Renfe](https://www.renfe.com/es/es/viajar/prepara-tu-viaje/descuentos/ninos), [Ouigo](https://www.ouigo.com/es/actualidad/como-viajar-con-ninos-consejos-para-viajar-con-ninos-en-tren) e [Iryo](https://agencias.iryo.eu/en/travel/frequent-questions/iryo-train).
- Precio de niños y bebés: en Ouigo, la CLI manda niños y bebés a la búsqueda y el precio es el de la web. En la web nueva de Renfe manda los niños; los bebés viajan gratis sin plaza y no entran en el precio. En la web antigua de Renfe (antes del 25 de enero de 2027) y en Iryo, la CLI cuenta cada niño como un adulto y marca el precio con `≈`. Los bebés de Iryo no suman al precio. Los descuentos de adultos no se aplican a niños y bebés.
- Compra: la compra guiada no rellena niños ni bebés. Con ellos, `comprar` abre el enlace y te dice cuántos añadir en la web.
- `--max` es por persona y trayecto, con el descuento incluido. Cuenta adultos y niños. `editar` no acepta un tren más caro sin `--sin-maximo`. Esa opción solo quita el límite de precio.
- `--prefiere` es `mejor`, `precio`, `rapido`, `primero` o `ultimo`. `mejor` suma al precio 12 € por hora de viaje y 10 € por transbordo, por persona, y 3 € por cada pago.
- `--directo` muestra solo trenes sin transbordo.
- `buscar` oculta una conexión si otro tren es mejor en hora, precio y transbordos. `--todo` la muestra. `--abrir iryo` abre la web del operador. `--iryo` la abre y lee el precio cuando copias la página. Marca "más barato" y "más rápido" en un solo tren, y solo si los trenes se diferencian.
- Con terminal, `buscar`, `plan`, `actualizar` y `cambios` muestran una línea por operador mientras consultan, con el número de consultas y los segundos. Al acabar queda una línea con ✓ o con el error. Sin terminal y con `--json` no escriben nada extra.
- `buscar` y `plan` guardan los precios de Renfe y Ouigo durante 15 minutos, igual que `precios`. Los de Iryo se guardan 12 horas. Si repites la misma búsqueda, la CLI usa esos precios y muestra la hora de la consulta. Con `--actualizar` consulta otra vez. `trenes actualizar`, `vigilar` y `comprar` siempre consultan otra vez. En Iryo, `actualizar` y `vigilar` usan el precio guardado si llegan al [límite](../README.md#límites).
- `--tiempos` muestra el número de consultas y lo que tardan.
- Los totales son para todos los viajeros.
- `--json` funciona en `buscar`, `precios`, `plan`, `ver`, `editar`, `actualizar`, `historial`, `aconsejar`, `planes`, `estaciones`, `comparar`, `optimizar`, `encontrar`, `cambios`, `perfiles lista` y `perfiles usar`. Los precios van en céntimos.

## Presupuesto, avisos y calendario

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
trenes calendario casa --todo
trenes interfaz casa
```

- `--presupuesto` es para todo el plan y todos los viajeros. `optimizar` busca menos horas, menos transbordos y menos pagos sin pasar de ese total. Sin `--aplicar` solo muestra el resultado. Si faltan precios, muestra un subtotal y los viajes pendientes. Para guardar un plan incompleto, añade `--aplicar --parcial`. Si ya has comprado un tramo, conserva esa compra y solo cambia el otro.
- `--llega-antes` es la última hora de llegada de cada trayecto. `editar` tampoco acepta un tren que llega más tarde.
- `historial` usa los precios que guardas con `plan`, `actualizar`, `iryo`, `precios` y `vigilar`. No predice precios.
- `aconsejar` compara cada tren pendiente con la mediana de los precios que has guardado: misma ruta, sentido, operador, viajeros y descuentos. Si hay datos, compara solo con la misma antelación, día de la semana y franja. Dice `Comprar` si el precio está un 10 % o más por debajo de la mediana, y `Caro` si está un 10 % o más por encima. Necesita 10 trenes que salen en 5 días distintos. No hace consultas: antes usa `trenes actualizar`. Si faltan datos, `trenes precios` con la misma ruta y los mismos viajeros guarda los de un mes.

### Avisos de precios

- `vigilar` usa launchd en macOS y cron en Linux. El ordenador tiene que estar encendido y conectado. La primera consulta empieza al activarlo. `--una-vez` consulta ahora, sin activar nada. `trenes vigilar` sin plan muestra la última consulta correcta y los fallos. Si ya has comprado un tramo, avisa de los cambios del otro.
- `vigilar --objetivo 30` avisa una sola vez cuando el precio de un viaje llega a 30 € o menos, y otra vez si baja más. El precio es el del viaje en el plan, ida y vuelta, para todos los viajeros. Si ya has comprado un tramo, cuenta solo el otro. No avisa de otras subidas y bajadas, pero sí si un tren se agota. El objetivo queda guardado en el plan. `--objetivo 0` lo quita.
- `vigilar --ahorro 10` avisa cuando un viaje baja 10 € o más desde el precio inicial. `--ahorro 15%` usa un porcentaje. El precio inicial es el del plan al activar la opción, y no cambia aunque el precio suba después. Si cambias las fechas o los viajeros, o compras un tramo, se toma otro precio inicial. Sigue las mismas reglas que `--objetivo`, y puedes usar las dos opciones a la vez. `--ahorro 0` lo quita.
- `vigilar --minimos` avisa también cuando un tren del plan cuesta menos que el mínimo que has guardado para la misma ruta, sentido, operador, viajeros y descuentos. Necesita los mismos datos que `aconsejar`: 10 trenes que salen en 5 días distintos. No cambia los demás avisos. `--sin-minimos` lo quita.
- `vigilar --flexible 1` busca también un día antes y después de cada fecha. Avisa una sola vez si merece la pena cambiar, con las mismas reglas que `cambios`, y otra vez si baja más. Con `--ahorro`, el cambio tiene que ahorrar al menos esa cantidad. No cambia el plan: muestra el comando para revisarlo. Hace más consultas, y en Iryo cuentan para el [límite](../README.md#límites). `--flexible 0` lo quita.

### Perfiles e interfaz

- `perfiles guardar` copia la ruta, los días, las franjas, los viajeros y las demás opciones de un plan, pero no los trenes elegidos. `perfiles usar casa` crea `casa-2027-03` y no repite las semanas que ya están en otro plan del perfil. Con `--mes` eliges el mes. No cambia los planes anteriores, no compra y no activa `vigilar`: muestra el comando. Usa el descuento actual de cada persona guardada.
- `calendario` crea un archivo `.ics` con los trenes pagados. `--todo` incluye los demás.
- `interfaz` abre una pantalla para buscar, revisar y cambiar planes con el teclado. `trenes` sin argumentos la abre si hay terminal. En la lista de planes, `n` abre la búsqueda: escribe origen, destino, fecha (`viernes`, `5/2`, `2027-02-05`), vuelta y adultos, y pulsa Enter en el último campo o Ctrl+R. En los resultados, `g` guarda un plan de un viaje con el nombre que elijas y lo abre. Dentro de un plan, `p` cierra la pantalla y ejecuta `trenes comprar` en la misma terminal. Marca con `!` los viajes que debes revisar, y `n` va al siguiente. Si un viaje puede costar menos, muestra el ahorro y `c` elige esos trenes. `u` deshace tus cambios, uno a uno, hasta que sales. No deshace compras. `b` pone el presupuesto del plan y muestra cuánto queda. `optimizar --aplicar` y los perfiles también lo guardan. Las compras se hacen con `trenes comprar`.

## Precios de un mes

```sh
trenes precios Madrid Barcelona --mes febrero
trenes precios Madrid Barcelona --mes febrero --franja tarde --ida-y-vuelta
trenes precios Madrid Barcelona --mes febrero --dias viernes,domingo
trenes precios Madrid Barcelona --mes febrero --detalle
trenes precios Madrid Barcelona --mes febrero --iryo
trenes precios Madrid Barcelona --mes febrero --operadores renfe
```

- Cada día muestra el precio más bajo, para todos los viajeros. Los precios van de verde (barato) a rojo (caro), con una leyenda debajo. Los más baratos del mes salen en negrita.
- `--dias viernes,domingo` consulta solo esos días de la semana. Hace menos consultas y termina antes.
- `--detalle` muestra una línea por día, con el precio de cada operador y la hora de salida.
- Sin precio, el día dice por qué: `sin plazas`, `sin trenes`, `fallo` o `sin consultar`. `≈` marca un precio calculado.
- Consulta cada operador una vez por día y sentido. En Iryo, un mes tarda unos 12 segundos. Si llega al límite, para: repite el comando a partir de la hora que muestra, y sigue donde paró. Con `--completo` espera y sigue solo. Ctrl+C para, y los precios quedan guardados. `--completo` también funciona en `plan` y `actualizar`. Son muchas consultas: lee antes los [límites](../README.md#límites). Con `--operadores renfe` consulta solo Renfe.
- `--iryo` abre las páginas de Iryo de cada día, en grupos de 8, para que las copies. Con `t` + Intro terminas antes. Lo que copias aquí, en `buscar --iryo` o en `trenes iryo` vale 12 horas para todas las búsquedas.
- Si un operador rechaza una consulta, la CLI deja de preguntarle.
- `trenes calendario` es otra cosa: guarda los trenes de un plan en un archivo `.ics`.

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
- Las fechas nuevas se buscan en todos los operadores del plan. Son muchas consultas: lee antes los [límites](../README.md#límites). Con `--operadores renfe` consulta solo Renfe.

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
- `trenes personas completar` pide y guarda el número del carné. La compra guiada lo escribe en la web.
- `personas completar` pregunta si el viajero necesita movilidad reducida, si viaja con acompañante, si pide la asistencia en la estación (Renfe Atendo) y si tiene carné joven. Son opcionales: `--movilidad`, `--acompanante`, `--atendo` y `--carne-joven`, con `si` o `no`. Ninguna respuesta cambia el precio.
- Con movilidad reducida, acompañante o Atendo, `comprar` no rellena la compra guiada. Imprime los pasos que haces tú en Chrome. Para Atendo da el enlace de Renfe y sus teléfonos: 91 320 320 (Renfe) y 91 774 40 40 (Adif Acerca).
- El carné joven se guarda, pero no aplica ningún descuento. Ninguna de las páginas oficiales de Renfe, Ouigo e Iryo revisadas ofrece un descuento con carné joven que se pueda comprobar.
- Los formatos del carné de familia numerosa por comunidad están en `src/trenes/core/family_cards.py`. Hoy ninguna comunidad tiene un formato comprobado, así que la CLI acepta cualquier número. Cuando se compruebe un formato, `completar` lo valida y muestra el formato esperado.

## Tarifas y extras

```sh
trenes tarifas feb --viaje 1
trenes tarifas feb --viaje 1 --extras asiento,maleta:2
trenes comprar feb --viaje 1 --extras asiento-xl,cambios
```

- Por defecto, `comprar` elige el billete más barato. Antes de abrir la web pregunta qué necesitas. Con Intro sigues con el más barato. Con `--extras` no lo pregunta, y con `--si` o `--sin-esperar` no añade nada.
- Extras: `asiento`, `asiento-xl`, `maleta`, `cambios`, `reembolso`, `mascota`, `bici`, `comida`, `silencio` y `ouifun`. `maleta`, `mascota` y `bici` llevan número para toda la compra, como `maleta:2`. Los demás son para todos los viajeros.
- La CLI compara el billete barato con los extras sueltos y las tarifas superiores, y pone primero lo que cuesta menos. Si una tarifa superior cuesta menos que sus extras sueltos, te lo dice. También te avisa si por 5 € o menos por persona consigues algo que el billete barato no vende.
- `tarifas` también muestra el tren más barato de cada operador con esos extras. Consulta los precios otra vez y no cambia el plan.
- Ouigo da el precio de los extras de cada tren, menos el de cambios con reembolso, que es de referencia. La web nueva de Renfe también los da; lo que incluye cada tarifa de Renfe sale de sus condiciones. Los extras de Iryo son precios de referencia y llevan `≈`. Con la web antigua de Renfe no hay datos de extras.
- El total de la compra incluye los extras. Los eliges tú en la web, con los pasos que escribe la CLI.

## Operadores

| | Precios | Enlace de compra |
|---|---|---|
| Renfe | Automáticos | Ruta y fechas. Eliges personas, descuento y tren |
| Ouigo | Automáticos | Trenes, tarifa, viajeros, nombres y descuento |
| Iryo | Automáticos, con Chrome y un límite. También puedes copiar la página | Ruta y fecha |

Iryo puede pedir que marques la casilla de «soy una persona» en la ventana de Chrome. La CLI te avisa y espera 3 minutos. Si falla o faltan precios, cópialos tú. `trenes iryo` abre a la vez todas las páginas del plan en tu navegador normal, en grupos de 8. En cada una, selecciona todo y copia (Cmd+A, Cmd+C), en cualquier orden. La CLI detecta cada copia y la asigna a su viaje por la fecha y el sentido. Con `--a-la-vez 1` abre las páginas de una en una. También puedes pegar el texto en la terminal o escribir un tren a mano.

Renfe usa dos webs: la antigua hasta el 24 de enero de 2027 y la nueva desde el 25. Una ida y vuelta que cruza esa fecha necesita dos compras.

## Comprar

`trenes comprar` comprueba otra vez cada precio, abre la web, te dice los pasos y espera tu respuesta. En la compra guiada, una línea muestra los pasos (✓ hecho, ✗ falla, ○ pendiente) y al final dice «Listo para pagar en Chrome». Sin terminal, escribe líneas de texto. Siempre pagas en la web del operador. La CLI no guarda ni escribe datos de tarjetas bancarias y nunca confirma un pago.

En Ouigo, si el plan usa personas guardadas (`--para`), la compra es guiada. La CLI abre una ventana de Chrome, elige la tarifa si la web la pide, rellena tus datos, rechaza la publicidad y las cookies opcionales, rellena el documento, la comunidad y el número de familia numerosa si tienes ese descuento, añade los extras que has elegido y comprueba el tren y el total del carrito. También acepta las condiciones de Ouigo y pulsa CONFIRMAR: `comprar` te muestra el enlace a las condiciones antes de que apruebes la compra. Si falta un dato, lo completas y confirmas tú. Si algo no coincide, la CLI no sigue y te dice qué revisar. No cierres la ventana hasta terminar. Con `--solo-enlace` abre el enlace normal.

- Funciona con ida y vuelta y con varios adultos: cada uno tiene su formulario. Con niños (4 a 13 años) y bebés (0 a 3), guarda cada uno con `trenes personas añadir --nacimiento` y usa `--para`: la CLI rellena su nombre, apellidos y fecha de nacimiento. Si usas `--ninos` o `--bebes` sin personas guardadas, abre el enlace normal.
- `--asiento ventana` o `--asiento pasillo` añade el extra `asiento` y elige una plaza libre en cada trayecto, con el asiento estándar o con el XL si lo has pedido. En los coches estándar, ventana es A o E y pasillo es B o D. Con varios viajeros, elige plazas juntas: contiguas, en la misma fila y en el mismo coche. Si no hay, lo dice y eliges tú en Chrome. Sin esta opción, la CLI te lo pregunta si pides `asiento`, y si no eliges, lo eliges tú en Chrome. Tú confirmas el precio en el carrito.
- Probado en la web real hasta la página de pago: un adulto en ida y vuelta, dos adultos en ida y vuelta, un adulto con un niño y un bebé, y asiento de ventana en ida y vuelta. La CLI se para en la página de pago y nunca la rellena.
- Con descuento de familia numerosa o carné ISIC, Ouigo comprueba el número del carné al elegir la tarifa. La CLI envía el número guardado y rellena el documento y la comunidad. Probado en la web hasta el pago con un adulto, solo ida y un carné real de familia numerosa general. Ouigo rechaza un número inventado. Con ISIC o familia numerosa especial, revisa cada página.

En Renfe, la compra guiada funciona desde el 25 de enero de 2027. Sirve para ida o ida y vuelta en una compra, con varios adultos, con trenes directos o con transbordo, y con niños y bebés si son personas guardadas con fecha de nacimiento (`--para`). En los demás casos, la CLI abre el enlace normal. Añade a las personas en el formulario de búsqueda, elige el tren y la tarifa, pasa los extras y rellena los datos de cada viajero y del comprador. Renfe pide el documento de los adultos: guárdalo con `trenes personas completar`, o escríbelo en Chrome. De cada niño y bebé rellena el nombre y los apellidos.

- Con familia numerosa, la CLI abre el panel del descuento de cada persona y rellena el tipo, la comunidad, la fecha de nacimiento y el número de familia numerosa (formato 99-99999-9999). Renfe llama a ese número «Número de documento». Con Tarjeta Dorada rellena el documento y el código numérico de 9 dígitos que guardas con `--carne`. Si falta un dato, lo escribes tú, guardas y pulsas «Buscar billetes». La familia numerosa está probada en la web con dos adultos, hasta la página de pago con el total correcto. La Tarjeta Dorada está probada solo hasta el rechazo de Renfe a una tarjeta de prueba («no está activa»): no se ha visto qué pasa con una tarjeta válida.
- Probado en la web hasta la página «Resumen y pago»: ida y vuelta con un adulto, dos adultos, dos adultos con familia numerosa en uno, un adulto con un niño y un bebé, y un tren con transbordo. Cuando la CLI pulsaba «Pagar con Tarjeta», la web se quedaba en «Confirmando tu pago» sin abrir la pasarela. Por eso ese botón lo pulsas tú.
- La CLI elige el asiento solo con un adulto y solo ida. En los demás casos lo eliges tú en Chrome.
- `--asiento ventana` o `--asiento pasillo` añade el extra `asiento` y elige la plaza en Renfe. Sin esta opción, la CLI te lo pregunta si pides `asiento`.
- Mascota, bicicleta y comida se añaden en Chrome. La CLI te dice cuáles y espera.
- Si el tren, el total y los datos están bien, la CLI acepta las condiciones de Renfe y se para. Tú pulsas «Pagar con Tarjeta», que abre la pasarela de pago, escribes la tarjeta y pagas.

En Iryo, la compra guiada funciona en trenes directos, de ida o de ida y vuelta en una sola compra, con adultos, niños y bebés. Usa la ventana de Chrome de Iryo. Si Iryo pide comprobar que eres una persona, marcas tú la casilla. La CLI elige el tren y la tarifa de cada trayecto, rellena el comprador con su DNI y el nombre y el DNI de los demás adultos, acepta las condiciones de Iryo y continúa hasta Pago. Se para en Pago: eliges cómo pagar y pagas tú. Con NIE, pasaporte o sin documento guardado, escribes el documento tú. Con familia numerosa, general o especial, rellena el número del carné, la comunidad y la fecha de nacimiento de cada adulto. Iryo solo admite un tipo de familia numerosa en cada compra: si el plan mezcla general y especial, la CLI abre el enlace normal. Los niños y los bebés van en el enlace; la CLI los rellena si son personas guardadas con fecha de nacimiento (`--para`), y los marca como «Menor no documentado» si no tienen documento guardado. La CLI añade la mascota y la maleta en Complementos cuando tienen coste. Con `--asiento ventana` o `--asiento pasillo` elige la plaza en el mapa, solo con un viajero. Un asiento elegido cuesta ≈5 € en Inicial; sin pedirlo, Iryo te da uno gratis. Comida y los demás extras los añades tú. El precio de un niño en el plan es una estimación: en la prueba, Iryo cobró al niño el 60 % del adulto en Inicial, y la CLI te dice el total real. Probado en la web hasta la página de Pago, sin pagar: un adulto, dos adultos, ida y vuelta con un adulto, dos adultos con familia numerosa general, un adulto con un niño y un bebé, un adulto con mascota y un adulto con asiento de ventana. Probado solo hasta Pasajeros, a mano: familia numerosa especial, y la mezcla de general y especial (la web no mostró los campos del carné del segundo adulto). Sin probar en la web: maleta, asiento en la vuelta, extras en la vuelta, niños en ida y vuelta y más de dos adultos.

La compra guiada crea una reserva temporal en la web del operador. Úsala solo si quieres comprar.

Si un viaje necesita dos compras, la CLI comprueba las dos antes de abrir la primera. Usa `trenes marcar PLAN --viaje 1 --tramo ida --estado pagado` para apuntar una sola.

Si la CLI no puede comprobar un precio de Iryo, usa el último que tiene. Si tiene más de 12 horas, necesita tu confirmación o una copia nueva.

La CLI apunta cada compra antes de abrir la web. No la abre otra vez hasta que das el resultado.

## Web local

```sh
trenes web
trenes web --puerto 8800
```

- `trenes web` escribe la dirección, por ejemplo `http://127.0.0.1:8765/`. Ábrela en el navegador. Solo escucha en este ordenador. Ctrl+C lo para. Con `--puerto 0` la CLI elige un puerto libre.
- Lista de planes. Un plan muestra cada viaje con sus trenes, precios, presupuesto y el estado de cada compra. `calendario` muestra los viajes de un mes (`?mes=2027-02`). `historial` muestra cómo han cambiado los precios (`?viaje=2`). `alternativas` muestra fechas cercanas más baratas.
- Las alternativas no buscan hasta que abres `?calcular=1`. Esa búsqueda consulta a los operadores como `trenes cambios` y puede tardar.
- Es de solo lectura. No cambia planes ni abre compras. Cada página muestra el comando de la CLI que hace el cambio.
- El calendario solo muestra los viajes del plan. Para el precio de cada día de un mes, usa `trenes precios`.
- Solo acepta peticiones GET. Rechaza cualquier `Host` que no sea `127.0.0.1` o `localhost`, para que otra web no pueda leer tus planes a través de tu navegador.

## Servidor MCP

`trenes mcp` inicia un servidor [MCP](https://modelcontextprotocol.io) por stdio. Necesita el extra `mcp`. Sin él, el comando lo avisa. También se llama `trenes server`.

Plugin de Claude Code. Incluye la skill y el servidor. Necesita [uv](https://docs.astral.sh/uv/):

```sh
claude plugin marketplace add pdsdm/trenes-cli
claude plugin install trenes@trenes-cli
```

Otros clientes. Añade esto a su configuración. `uvx` descarga y arranca el servidor:

```json
{"mcpServers": {"trenes": {"command": "uvx", "args": ["--from", "trenes[mcp] @ git+https://github.com/pdsdm/trenes-cli", "trenes", "mcp"]}}}
```

Con una instalación propia (`uv tool install --with mcp .` o `uv sync --extra mcp`):

```json
{"mcpServers": {"trenes": {"command": "trenes", "args": ["mcp"]}}}
```

Cuando el paquete esté en PyPI, `uvx --from 'trenes[mcp]' trenes mcp` bastará.

Las herramientas de consulta no cambian nada y devuelven el mismo JSON que `--json`, con los importes en céntimos. Los errores llegan como error de la herramienta, con el mismo tipo y código que la CLI.

| Herramienta | Equivale a |
|---|---|
| `search_stations` | `trenes estaciones` |
| `search_trains` | `trenes buscar` |
| `monthly_prices` | `trenes precios` |
| `list_plans` | `trenes planes` |
| `show_plan` | `trenes ver` |
| `compare_options` | `trenes comparar` |
| `check_budget` | `trenes optimizar` sin `--aplicar` |
| `flexible_alternatives` | `trenes cambios` sin `--aplicar` |
| `purchase_advice` | `trenes aconsejar` |
| `fares` | `trenes tarifas`, en texto |
| `price_history` | `trenes historial --json` |
| `list_people` | `trenes personas lista`. Los documentos salen tapados |
| `list_profiles` | `trenes perfiles lista --json` |

Las herramientas que cambian algo piden `confirm: true`. Sin él devuelven una vista previa y no cambian nada.

| Herramienta | Efecto con `confirm: true` |
|---|---|
| `create_plan` | Crea un plan, o lo reemplaza con `replace` |
| `edit_plan` | Salta un viaje o elige otro tren |
| `set_alerts` | Instala o quita las consultas periódicas y sus objetivos |
| `mark_booking` | Apunta el resultado de una compra, como `trenes marcar` |
| `use_profile` | Crea el plan de otro mes con un perfil |
| `start_purchase` | Devuelve el comando `trenes comprar`. No abre Chrome ni ninguna web |

Estas herramientas no piden `confirm`:

| Herramienta | Efecto |
|---|---|
| `refresh_plan` | Actualiza los precios de los viajes sin pagar, como `trenes actualizar` |
| `export_calendar` | Crea el archivo `.ics` en la carpeta de datos y devuelve su ruta |

El usuario ejecuta el comando de `start_purchase` en una terminal y paga en la web del operador.
