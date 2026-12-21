---
name: trenes
description: Search, plan and prepare purchases of trains in Spain (Renfe, Ouigo, Iryo) with the trenes CLI. Use when the user asks for trains, prices, or the same trip on many dates, for example "viernes por la tarde y vuelta el domingo por la noche todo el mes".
---

# trenes

Change the request into exact flags, run the CLI, and report the result.

## Map the request

- "viernes por la tarde": `--ida viernes@tarde`. "domingo por la noche": `--vuelta domingo@noche`.
- `tarde` is 14:00-21:00 and `noche` is 19:00-23:59. Use exact times if the user gives them.
- "todo el mes": `--mes febrero` or `--mes 2027-02`. Other periods: `--desde` and `--hasta`.
- Known travellers: `--para pep,ana`. Run `trenes personas lista` first. Other cases: `--adultos N`, `--ninos N` (4-13 years) and `--bebes N` (0-3 years).
- "Familia numerosa": `--descuento familia-general` or `familia-especial`. Ask which category if it is not known. One value is for all adults. Use `familia-general,ninguno` when only the first adult has it. With `--para`, the discount comes from the stored person.
- Other discounts: `dorada` (Renfe only) and `estudiante` (Ouigo only).
- "Lo más barato": `--prefiere precio`. "Lo más rápido": `--prefiere rapido`. "Sin transbordos": `--directo`.
- "Gastar menos de 250 € al mes": run `trenes plan`, then `trenes optimizar NAME --presupuesto 250`. Add `--aplicar` only when the user accepts the result. If `complete` is `false`, the total is a subtotal and `fits: null` means that nobody knows if the full plan fits. Report the trips in `missing`. Add `--parcial` only when the user accepts an incomplete plan.
- "Me da igual un día antes o después": `trenes encontrar ... --flexible 1 --nombre NAME --json` for a new plan, or `trenes cambios NAME --json` for a saved one. Report `suggestions` and `failed`. Run `trenes cambios NAME --viaje 2 --vuelta 2027-02-15 --aplicar` only when the user accepts that change. New dates use all the operators of the plan.
- "¿Qué día es más barato?": `trenes precios Madrid Barcelona --mes 2027-02 --json`. Add `--franja tarde` for a time of day and `--ida-y-vuelta` for both directions. Add `--dias viernes,domingo` when only some weekdays matter: it makes fewer searches. `status` is `price`, `sold_out`, `no_trains`, `failed`, `not_checked` or `not_served`. It searches the three operators. Iryo allows 300 searches every 30 minutes for all commands, and a month takes about 12 seconds. If the CLI reaches the limit, the other days have the status `not_checked`. Add `--completo` to wait and finish without help. It waits up to 30 minutes when it reaches the limit, so then run it in the background. It also works in `plan` and `actualizar`. Iryo prices are valid for 12 hours.
- "Llegar antes de las 23:00": `--llega-antes 23:00`.
- "¿Es buen precio?", "¿compro ya?": `trenes aconsejar NAME --json`. It makes no searches, so run `trenes actualizar NAME` first. `verdict` is `low`, `normal`, `high` or `insufficient`, against the median of saved prices. If it is `insufficient`, run `trenes precios` for the same route, month and travellers, with `--ida-y-vuelta` for round trips: it saves more prices. It does not predict prices.
- "Lo mismo el mes que viene": `trenes perfiles lista`, then `trenes perfiles usar PROFILE --json`. It makes the plan for the month after the last one. Add `--mes` for another month. If there is no profile, save one from a plan: `trenes perfiles guardar PROFILE NAME`. It does not buy and does not start alerts.
- "Avísame si baja": `trenes vigilar NAME`. It installs a scheduled task on this computer, so ask first. The first check starts immediately, in the background.
- "Avísame si baja de 30 €": `trenes vigilar NAME --objetivo 30`. The price is for the full trip (both ways) and all travellers.
- "Avísame si baja 10 €" or "un 15 %": `trenes vigilar NAME --ahorro 10` or `--ahorro 15%`. It compares with the price in the plan when the option starts.
- "Avísame si está más barato que nunca": `trenes vigilar NAME --minimos`. It compares with the lowest saved price and needs the same data as `aconsejar`.
- "Avísame si otro día sale más barato": `trenes vigilar NAME --flexible 1`. It makes more searches. It never changes the plan. The alert shows the `trenes cambios` command to review the change.
- Ask only for a missing origin, destination or period.

## Commands

```sh
trenes buscar Madrid Barcelona -d 2027-02-05 -r 2027-02-07 --json
trenes plan Madrid Barcelona --ida viernes@tarde --vuelta domingo@noche --mes 2027-02 --para pep,ana --nombre feb --json
trenes ver feb --viaje 2
trenes editar feb --viaje 2 --vuelta renfe:20:30
trenes actualizar feb
```

Prices in JSON are in cents, for all travellers. `estimated: true` means that the CLI calculated the discount.

## Report

- Give the total, the trains and the number of payments.
- `buscar` and `plan` can use prices from the last 15 minutes, or 12 hours for Iryo. `cached: true` in `buscar --json` marks them, and `fetched_at` gives the time. Add `--actualizar` if the user wants prices from now.
- Say which operators failed or have no price. Do not say that a train is the cheapest of all if Iryo has the status `not_checked`.
- If Iryo prices are missing, run `trenes actualizar feb --completo`, or ask the user to run `trenes iryo feb` in a terminal to copy them.
- Say that a price with `estimated: true` is approximate.

## Purchase

- Open a purchase only when the user approves that trip and its price in the conversation.
- Compare fares and extras: `trenes tarifas feb --viaje 1 --extras asiento,maleta:2`. It changes nothing. Ask the user what they need before you buy.
- Open one booking: `trenes comprar feb --viaje 1 --si --sin-esperar`. Add `--extras` with what the user asked for. Without it, the ticket is the cheapest one.
- The user pays on the page. Never complete a payment.
- Ask for the result, then run `trenes marcar feb --viaje 1 --estado pagado --localizador CODE`.
- If the result is not clear, use `--estado dudoso` and do not open the booking again.

## MCP

- If the MCP server `trenes` is available (`trenes mcp`, needs the `mcp` extra), use its tools in place of the commands. Read-only tools return the same JSON as `--json`, in cents.
- `create_plan`, `edit_plan`, `set_alerts`, `mark_booking`, `use_profile` and `start_purchase` return a preview until `confirm` is `true`. Show the preview to the user and ask first.
- `refresh_plan` (new prices, optional `trip` and `operators`), `price_history`, `list_people` (documents masked), `list_profiles` and `export_calendar` (writes an .ics, returns its path) need no confirm.
- `start_purchase` returns the `trenes comprar` command. It opens nothing. Tell the user to run it in a terminal.
