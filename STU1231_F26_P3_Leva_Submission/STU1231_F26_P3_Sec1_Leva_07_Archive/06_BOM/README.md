# 06 Bill of Materials: Leva

What the team bought to build Leva, from its finances sheet: every part and supplier, with the price actually paid.
Reference sheets cover what a peer needs to build another one.

| | USD |
|---|---|
| All purchases, at full price | **$585.33** |
| Paid with Amazon rewards (balance or points) | $50.54 |
| **Out of pocket (the amount the team claimed)** | **$534.79** |
| Parts of the final system | $506.32 |
| Tools (crimping kit) | $32.93 |
| Breadboard prototype only | $46.08 |

The out-of-pocket figure is lower because three amounts were paid with Amazon rewards, and rewards can't be
reimbursed:

- the second 28 AWG wire order ($19.65)
- the waterproof mattress protector ($29.74)
- $1.15 of the first wire order

A fabric order that was returned and refunded (muslin) is left out.

| File | What it is |
|---|---|
| `Leva_BOM.xlsx` | The BOM workbook, with live formulas (sheets listed below). |
| `Leva_BOM.csv` | The Purchases sheet as one flat table: `line, subsystem, role, item, description, supplier, product_link, qty, unit, unit_usd, tax_shipping_usd, total_usd, paid_with_rewards_usd, out_of_pocket_usd, date, notes`. |
| `digikey_cart_link.txt` | The hand-build alternative: a DigiKey FastAdd link that fills a cart with the 25 board-part lines, plus the same list for DigiKey's Bulk Add box. The team did not buy this cart. |

## Workbook sheets

| Sheet | Contents |
|---|---|
| **Summary** | Totals linked to Purchases: what was spent, by subsystem and by role. Also the rough cost of building another system. |
| **Purchases** | 18 purchase lines (2026-11-01 to 11-19) with links. Each gives subsystem, role, supplier, quantity, unit price, tax and shipping, total, the part paid with rewards, out-of-pocket cost and date. |
| **Controller board (JLCPCB)** | The board order as invoiced: 2 assembled boards $111.06, 3 bare spares $6.12, shipping, US sales tax, import taxes and fees $78.99. Also the LCSC part JLCPCB fitted for each line, and the parts soldered on by hand afterwards. |
| **Hand-build parts (DigiKey)** | For anyone soldering a bare board themselves: the 25 board-part lines at DigiKey single-unit prices on 2026-11-18. Total $31.49. Reference only. |
| **One mat - quantities** | How much one mat needs vs. what was bought:<br>• the sensing area is 1.60 × 0.45 m = 0.72 m²<br>• silver zebra fabric: 1.44 m² for the two electrode layers (2 m² bought)<br>• piezoresistive fabric: 0.72 m² (3 m² bought)<br>• 82 leads<br>• JST-XH harness connectors, priced at LCSC. |
| **Capture rig (research)** | What recorded the training data: 2 iPhones, a Mac, AprilTags, an optional heart-rate strap. Not part of the product, team-owned, not costed. |

Colours in the workbook:
- Blue: typed-in inputs.
- Black: formulas.
- Green: links to another sheet.

## Costs by subsystem

| Subsystem | Full price | Out of pocket |
|---|---|---|
| Mat textile: Faraday Fiber zebra fabric 2 m², piezoresistive fabric 3 m², express shipping | $145.50 | $145.50 |
| Mat harness: two packs of 28 AWG silicone wire | $36.21 | $15.41 |
| Mat build supplies: conductive and acetate fabric tape, grommet kit | $66.88 | $66.88 |
| Controller board: the JLCPCB order | $196.17 | $196.17 |
| Board accessories: BME280 2-pack; coin cells (CR1220 for the clock) and bungee | $31.82 | $31.82 |
| Bed: waterproof mattress protector over the mat | $29.74 | – |
| Tools: crimper with JST-XH connector kit | $32.93 | $32.93 |
| Breadboard prototype: Velostat, ESP32-S3 dev boards, CD74HC4067 breakouts | $46.08 | $46.08 |
| **Total** | **$585.33** | **$534.79** |

**Roles confirmed by the team (2026-12-12).** The repository doesn't record what these were for, so the team
confirmed them:
- the fabric tapes and grommet kit were used to build the mat
- the bungee, bought with the coin cells, is counted with board accessories
- the Velostat was for the breadboard prototype only

Change a Role cell on the Purchases sheet and every total updates.

## Building another one

- **Rough cost.** Buying the final-system items again costs at most **$506.32** at the prices paid. That is an
  upper bound: the fabric, wire and tape come in larger amounts than one mat needs, and the JLCPCB minimum order
  makes 2 assembled boards ($98.09 each, shipping and taxes included). Not costed: things the team already had,
  namely the microSD card, the USB-C cable and power, and the two hand-fitted 47 µF capacitors (C20/C21).
- **Controller board, as the team made it.** Upload
  `03_Electronics_Power/pcb_layout/fabrication/bed_exit_18x64_jst_gerbers.zip` to JLCPCB, along with
  `jlcpcb_assembly/bom_jlcpcb.csv` and `cpl_jlcpcb.csv` for assembly. Then fit these by hand:
  - J5, the BME280 socket
  - SW1/SW2, the buttons (JLCPCB did not stock them)
  - C20/C21

  `03_Electronics_Power/kicad_source/README.md`, under "Assembly at JLCPCB", explains each substitution.
- **Controller board, by hand.** Order bare boards with the same Gerber zip. Buy the parts with
  `digikey_cart_link.txt` ($31.49).
- **Mat and harness.** Cut two zebra layers (one for the 18 rows along the mat, one for the 64 columns across it)
  and one piezoresistive layer. Crimp one JST-XH lead per stripe (82) to the pinout in
  `03_Electronics_Power/mat_wiring/mat_harness_pinout.csv`.
- **Firmware.** Flash it with `pio run -e pcb -t upload`, as described in `04_Code_Calibration`.

Prices are what was paid in November 2026, or the suppliers' single-unit prices on the dates shown. Check stock
before ordering: on 2026-11-19 JLCPCB had only 90 of the CD74HC4067 multiplexer, and 4 are needed per board.
Order numbers, receipts and payment details stay in the team's finances sheet. The workbook is regenerated with
`04_Code_Calibration/archive_tools/build_bom_xlsx.py`.
