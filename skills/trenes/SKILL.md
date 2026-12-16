---
name: trenes
description: Search, plan and prepare purchases of trains in Spain (Renfe, Ouigo, Iryo) with the trenes CLI. Use when the user asks for trains, prices, or the same trip on many dates, for example "viernes por la tarde y vuelta el domingo por la noche todo el mes".
---

# trenes

Change the request into exact flags, run the CLI, and report the result.

## Map the request

- "viernes por la tarde": `--out viernes@tarde`. "domingo por la noche": `--back domingo@noche`.
- `tarde` is 15:00-21:00 and `noche` is 19:00-23:59. Use exact times if the user gives them.
- "todo el mes": `--month YYYY-MM`. Other periods: `--from` and `--to`.
- Known travellers: `--for pep,ana`. Run `trenes people list` first. Other cases: `--adults N`.
- "Lo más barato": `--prefer price`. "Lo más rápido": `--prefer fastest`. "Sin transbordos": `--direct`.
- Ask only for a missing origin, destination or period.

## Commands

```sh
trenes search Madrid Barcelona -d 2027-02-05 -r 2027-02-07 --json
trenes plan Madrid Barcelona --out viernes@tarde --back domingo@noche --month 2027-02 --for pep,ana --name february --json
trenes show february --trip 2
trenes edit february --trip 2 --back renfe:20:30
trenes refresh february
```

Prices in JSON are in cents, for all travellers.

## Report

- Give the total, the trains and the number of payments.
- Say which operators failed or have no price. Do not say that a train is the cheapest of all if Iryo has the status `not_checked`.
- For Iryo prices, ask the user to run `trenes iryo february` in a terminal.

## Purchase

- Open a purchase only when the user approves that trip and its price in the conversation.
- Open one booking: `trenes buy february --trip 1 --yes --no-wait`.
- The user pays on the page. Never complete a payment.
- Ask for the result, then run `trenes mark february --trip 1 --state paid --locator CODE`.
- If the result is not clear, use `--state unknown` and do not open the booking again.
