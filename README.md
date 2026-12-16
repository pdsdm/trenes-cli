# trenes

Search, plan and buy trains in Spain from the terminal: Renfe, Ouigo and Iryo.

Give one rule, for example "Friday afternoon out, Sunday night back, all month". The CLI finds each date, compares the operators and opens each booking for you to pay.

> Unofficial. Not affiliated with Renfe, Ouigo or Iryo. Their sites can change at any time.

## Install

You need Python 3.12, [uv](https://docs.astral.sh/uv/) and Google Chrome on macOS or Linux. Ouigo search uses Chrome.

```sh
uv tool install .
trenes --help
```

## Use

```sh
trenes people add ana --name Ana --surname "García López"
trenes search Madrid Barcelona -d 2027-02-05 -r 2027-02-07 --after 16:00
trenes plan Madrid Barcelona --out viernes@tarde --back domingo@noche \
  --month 2027-02 --for ana --max-price 60 --name february
trenes iryo february
trenes show february --trip 2
trenes edit february --trip 2 --back renfe:20:30
trenes edit february --trip 3 --skip
trenes refresh february
trenes buy february
trenes mark february --trip 1 --state paid --locator ABC123
```

- Windows: `16:00-21:00`, or `morning`, `afternoon`, `night`, `any` (`mañana`, `tarde`, `noche`). `tarde` is 15:00-21:00. `noche` is 19:00-23:59.
- `--max-price` is for one person and one direction.
- `--prefer` is `best`, `price`, `fastest`, `earliest` or `latest`. `best` is the default. It adds to the price 12 € for each hour of travel and 10 € for each change, for each person, and 3 € for each extra payment.
- `--direct` shows only trains without changes.
- Dates: `2027-02-05`, `5/2`, `viernes`, `today`, `tomorrow`.
- `search` hides a connection when another train is better in time, price and changes. `--all` shows it. `--open iryo` opens the page of the operator.
- All totals are for all travellers.
- `--json` is available on `search`, `plan`, `show`, `edit`, `refresh`, `plans` and `stations`.

## Operators

| | Prices | Purchase link |
|---|---|---|
| Renfe | Automatic | Route. Also the date before 25 January 2027 |
| Ouigo | Automatic, with Chrome | Train, fare, travellers and names |
| Iryo | You copy the page, the CLI reads the clipboard | Route and date |

Iryo blocks automated browsers. `trenes iryo` opens its page in your normal browser. Select all, copy, and press Enter. The CLI reads the text and asks you to confirm the trains. You can also enter a train by hand.

## Purchase

`trenes buy` checks each price again, opens the page and waits for your answer. You always pay on the operator's page. The CLI does not store card data and does not press a payment button.

A complete Ouigo link creates a temporary booking on the Ouigo site. Open it only when you want to buy.

The CLI records each booking before it opens the page. It does not open a booking again until you give its result.

## Limits

- Adults only. No discount cards, children or seat selection.
- A booking can have 9 travellers.
- The terms of an operator can prohibit automated search. The [Ouigo terms](https://www.ouigo.com/es/condiciones-generales-de-venta-ouigo) prohibit robots that extract site content. Use `--operators renfe,iryo` to leave Ouigo out.
- The fare conditions are not compared. Read them on the page before you pay.

## Data

Plans and travellers are in `~/.config/trenes`. Only your user can read the files. There is no server and no telemetry. A Ouigo purchase link contains the names of the travellers.

## Credits

Parts of the code come from [renfe-cli](https://github.com/luisgonzaleznf/renfe-cli) by Luis González and [ouigo-iryo](https://github.com/zheng2026/ouigo-iryo) by Jade Zheng. Both use the MIT licence. See `licenses/`.
