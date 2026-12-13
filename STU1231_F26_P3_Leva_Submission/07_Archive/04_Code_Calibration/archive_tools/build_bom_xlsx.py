"""06_BOM rebuilt from the team's finances sheet: Leva_BOM.xlsx + Leva_BOM.csv (scratch builder).

Costs are what was actually paid (finances sheet, read 2026-12-12). Order numbers, receipt ids, payment
methods and names are deliberately left out.

Usage: python build_bom_xlsx.py <repo root> <out .xlsx>   (writes the .csv next to it)
Formulas are written without cached values; open the file in Excel or LibreOffice to calculate them.
"""
import csv
import datetime as dt
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

REPO = Path(sys.argv[1])
OUT = Path(sys.argv[2])
F = 'Arial'
BLUE, BLACK, GREEN = Font(name=F, color='0000FF'), Font(name=F), Font(name=F, color='008000')
BOLD, H1, H2 = Font(name=F, bold=True), Font(name=F, bold=True, size=14), Font(name=F, bold=True, size=11)
GREEN_B = Font(name=F, color='008000', bold=True)
NOTE = Font(name=F, italic=True, color='555555', size=9)
LINK = Font(name=F, underline='single')
YELLOW, HEAD = PatternFill('solid', fgColor='FFFF00'), PatternFill('solid', fgColor='DDE3EE')
thin = Side(style='thin', color='BBBBBB')
BOX = Border(top=thin, bottom=thin, left=thin, right=thin)
WRAP = Alignment(wrap_text=True, vertical='top')
USD = '$#,##0.00;($#,##0.00);-'
USD4 = '$#,##0.000;($#,##0.000);-'
DATE = 'yyyy-mm-dd'

wb = Workbook()


def table(ws, row, headers, widths=None):
    for i, h in enumerate(headers):
        c = ws.cell(row=row, column=i + 1, value=h)
        c.font, c.fill, c.border, c.alignment = BOLD, HEAD, BOX, WRAP
        if widths:
            ws.column_dimensions[get_column_letter(i + 1)].width = widths[i]


def put(ws, row, col, v, font=BLACK, fmt=None, fill=None, comment=None, link=None):
    c = ws.cell(row=row, column=col, value=v)
    c.font, c.border, c.alignment = font, BOX, WRAP
    if fmt:
        c.number_format = fmt
    if fill:
        c.fill = fill
    if comment:
        c.comment = Comment(comment, 'archive')
        c.comment.width, c.comment.height = 300, 110
    if link:
        c.hyperlink = link
        c.font = LINK
    return c


def title(ws, text, sub, width_cols=6):
    ws['A1'], ws['A2'] = text, sub
    ws['A1'].font, ws['A2'].font = H1, NOTE
    ws['A2'].alignment = WRAP
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=width_cols)
    ws.row_dimensions[2].height = 40


def note(ws, row, text, ncols, height=28):
    c = ws.cell(row=row, column=1, value=text)
    c.font, c.alignment = NOTE, WRAP
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=ncols)
    ws.row_dimensions[row].height = height


# ------------------------------------------------------------------ the purchases (finances sheet)
FINAL, TOOL, PROTO = 'Final system', 'Tool', 'Prototype only'
ASSUMED = ('Assumed. The finances sheet lists this purchase, but the repository does not record what it was '
           'used for. Change it if it was for something else; every total updates.')
D = dt.date
# subsystem, role, role_is_assumption, item, description, supplier, url, qty, unit, unit_usd, tax_ship_usd,
# paid_with_rewards_usd, date, notes
P = [
    ('Mat textile', FINAL, False, 'Silver "zebra" conductive fabric',
     'FSR electrode textile: 23 mm conductive + 3 mm insulated stripes. One layer for the 18 rows, one for the '
     '64 columns', 'Faraday Fiber',
     'https://faradayfiber.com/products/silver-conductive-textile-in-zebra-pattern-for-fsr-sensor',
     2, 'm²', 40.00, 0, 0, D(2026, 11, 4), 'Sold per square metre'),
    ('Mat textile', FINAL, False, 'Piezoresistive fabric',
     'Sensing layer between the electrodes: 210 GSM, 90% conductive fibre / 10% spandex', 'Faraday Fiber',
     'https://faradayfiber.com/products/pressure-sensor-piezoresistive-fabric',
     3, 'm²', 8.50, 0, 0, D(2026, 11, 4), 'Sold per square metre; same order as the zebra fabric'),
    ('Mat textile', FINAL, False, 'Express shipping, fabric order', 'Shipping for both fabrics (one order)',
     'Faraday Fiber', None, 1, 'order', 0, 40.00, 0, D(2026, 11, 4), ''),
    ('Mat harness', FINAL, False, '28 AWG silicone wire (TUOFENG)', 'Stranded, 6 colours, 43 ft each', 'Amazon',
     'https://www.amazon.com/dp/B07G2HFCS1', 1, 'pack', 15.59, 0.97, 1.15, D(2026, 11, 3),
     '$1.15 of this order was paid with Amazon rewards points'),
    ('Mat harness', FINAL, False, '28 AWG silicone wire (Fermerry)', 'Stranded, 6 colours, 50 ft each', 'Amazon',
     'https://www.amazon.com/dp/B089CP9N98', 1, 'pack', 18.49, 1.16, 19.65, D(2026, 11, 15),
     'Paid with Amazon rewards balance'),
    ('Mat build supplies', FINAL, False, 'Conductive fabric tape (GENNEL)', '20 mm x 20 m, single-sided adhesive',
     'Amazon', 'https://www.amazon.com/dp/B019OTRL5Y', 2, 'roll', 17.99, 2.24, 0, D(2026, 11, 1),
     'Two rolls, bought as two orders'),
    ('Mat build supplies', FINAL, False, 'Acetate cloth tape (GENNEL)', 'Non-conductive, black, 20 mm x 30 m',
     'Amazon', 'https://www.amazon.com/dp/B01E8W9XDA', 1, 'roll', 16.99, 1.06, 0, D(2026, 11, 1), ''),
    ('Mat build supplies', FINAL, False, 'Grommet kit', '1/4 in grommet pliers and 800 metal eyelets', 'Amazon',
     'https://www.amazon.com/dp/B0B12RPYR2', 1, 'kit', 9.99, 0.62, 0, D(2026, 11, 2), ''),
    ('Controller board', FINAL, False, 'Controller PCB, factory-assembled (JLCPCB)',
     'pcb_18x64_jst: 2-layer 126 x 92 mm board, parts fitted by JLCPCB (Economic PCBA, 2 boards is the minimum)',
     'JLCPCB', 'https://jlcpcb.com', 2, 'board', 55.53, 0, 0, D(2026, 11, 19),
     'Invoice line: 2 assembled PCBs, $111.06. See the "Controller board (JLCPCB)" sheet'),
    ('Controller board', FINAL, False, 'Controller PCB, bare (JLCPCB)',
     'The other 3 boards of the minimum order of 5, left unassembled (spares)', 'JLCPCB', 'https://jlcpcb.com',
     3, 'board', 2.04, 0, 0, D(2026, 11, 19), 'Invoice line: 3 bare PCBs, $6.12'),
    ('Controller board', FINAL, False, 'Shipping, US sales tax, import taxes and fees (JLCPCB)',
     'For the whole board order', 'JLCPCB', 'https://jlcpcb.com', 1, 'order', 0, 78.99, 0, D(2026, 11, 19), ''),
    ('Board accessories', FINAL, False, 'BME280 sensor breakout (2-pack)',
     'Temperature, humidity and air pressure, I2C, 3.3 V', 'Amazon', 'https://www.amazon.com/dp/B0DHPCFJD6',
     1, 'pack', 15.99, 1.00, 0, D(2026, 11, 2), 'One plugs into the board\'s J5 socket'),
    ('Board accessories', FINAL, False, 'Bungee and coin batteries', 'Bought as one order', 'Amazon', None,
     1, 'order', 14.83, 0, 0, D(2026, 11, 19),
     'A coin cell backs up the board\'s real-time clock (BT1, CR1220). The bungee\'s use is not recorded. '
     'Amount is the order total'),
    ('Bed', FINAL, False, 'Waterproof mattress protector (SafeRest, queen)', 'Bamboo viscose, waterproof',
     'Amazon', 'https://www.amazon.com/dp/B0CFG5JX4L', 1, 'pc', 27.99, 1.75, 29.74, D(2026, 11, 18),
     'The mat lies under it on the test bed. Paid with Amazon rewards balance'),
    ('Tools', TOOL, False, 'Crimping tool and connector kit (Preciva)',
     'Ratcheting crimper with Dupont, JST-XH and JST-PH connectors', 'Amazon',
     'https://www.amazon.com/dp/B0FD9KGK4G', 1, 'kit', 30.99, 1.94, 0, D(2026, 11, 3),
     'For the JST-XH mat harness'),
    ('Breadboard prototype', PROTO, False, 'Velostat sheets', 'Pressure-sensitive conductive plastic, 5 XL sheets',
     'Amazon', 'https://www.amazon.com/dp/B0FN747S16', 1, 'pack', 14.39, 0.90, 0, D(2026, 11, 1),
     'The final mat uses the piezoresistive fabric instead'),
    ('Breadboard prototype', PROTO, False, 'ESP32-S3 dev board, N16R8 (3-pack)', 'Wi-Fi and Bluetooth, dual USB-C',
     'Amazon', 'https://www.amazon.com/dp/B0CKXJLP4B', 1, 'pack', 18.99, 1.19, 0, D(2026, 11, 2),
     'Ran the 18 x 64 breadboard before the PCB'),
    ('Breadboard prototype', PROTO, False, '16-channel analog mux breakout, CD74HC4067 (12-pack)',
     'Breakout boards', 'Amazon', 'https://www.amazon.com/dp/B09MLQ22DX', 1, 'pack', 9.99, 0.62, 0,
     D(2026, 11, 1), 'The breadboard used 4 for the 64 columns; the PCB has the same chip on board'),
]

pu = wb.create_sheet('Purchases')
wb.remove(wb.active)
title(pu, 'Purchases: what the team bought for Leva, and what it cost (USD)',
      'Source: the team\'s finances sheet, read 2026-12-12. Every purchase is listed at its full price. Some were '
      'paid with Amazon rewards (column M), so the team\'s out-of-pocket cost (column N) is lower. Order numbers, '
      'receipts and payment details stay in the finances sheet. Blue = typed-in input; black = formula. '
      'Every role was confirmed by the team on 2026-12-12.', 15)
H = ['#', 'Subsystem', 'Role', 'Item', 'Description', 'Supplier', 'Product link', 'Qty', 'Unit',
     'Unit price (USD)', 'Tax + shipping (USD)', 'Total (USD)', 'Paid with rewards (USD)', 'Out of pocket (USD)',
     'Date', 'Notes']
W = [4, 18, 14, 34, 44, 13, 26, 6, 7, 11, 12, 11, 12, 12, 11, 46]
table(pu, 4, H, W)
r = 5
flat = []
for i, (sub, role, assumed, item, desc, sup, url, q, unit, price, tax, rew, date, notes) in enumerate(P, 1):
    put(pu, r, 1, i)
    put(pu, r, 2, sub)
    put(pu, r, 3, role, BLUE, fill=YELLOW if assumed else None, comment=ASSUMED if assumed else None)
    put(pu, r, 4, item)
    put(pu, r, 5, desc)
    put(pu, r, 6, sup)
    if url:
        put(pu, r, 7, url.replace('https://', '').replace('www.', ''), link=url)
    else:
        put(pu, r, 7, '')
    put(pu, r, 8, q, BLUE)
    put(pu, r, 9, unit)
    put(pu, r, 10, price, BLUE, USD)
    put(pu, r, 11, tax, BLUE, USD)
    put(pu, r, 12, f'=H{r}*J{r}+K{r}', fmt=USD)
    put(pu, r, 13, rew, BLUE, USD)
    put(pu, r, 14, f'=L{r}-M{r}', fmt=USD)
    put(pu, r, 15, date, fmt=DATE)
    put(pu, r, 16, notes)
    total = round(q * price + tax, 2)
    flat.append([i, sub, role, item, desc, sup, url or '', q, unit, f'{price:.2f}', f'{tax:.2f}', f'{total:.2f}',
                 f'{rew:.2f}', f'{total - rew:.2f}', date.isoformat(),
                 ('Role assumed: use not recorded in the repo. ' if assumed else '') + notes])
    r += 1
PF, PL = 5, r - 1
put(pu, r, 11, 'Total', BOLD)
for col in 'LMN':
    put(pu, r, ord(col) - 64, f'=SUM({col}{PF}:{col}{PL})', BOLD, USD)
P_TOT = r
r += 2
note(pu, r, 'Left out: one fabric order (muslin) that was returned and refunded. Tax + shipping is as the order '
     'showed it; the conductive tape rows combine two orders of one roll each.', 15)
r += 1
note(pu, r, 'Role: "Final system" = part of the Leva system as built and tested; "Tool" = used to build it, not '
     'part of it; "Prototype only" = the breadboard prototype that came before the PCB.', 15)
pu.freeze_panes = 'E5'
pu.auto_filter.ref = f'A4:P{PL}'


def rng(col):
    return f'Purchases!${col}${PF}:${col}${PL}'


# ------------------------------------------------------------------ Summary (first sheet)
sm = wb.create_sheet('Summary', 0)
title(sm, 'Leva: bill of materials and what it cost (USD)',
      'Every figure links to the Purchases sheet, which lists the team\'s actual purchases (finances sheet, '
      'read 2026-12-12). Green = linked from another sheet; black = formula; blue = typed-in input.', 4)
for c, w in zip('ABCD', (52, 16, 16, 70)):
    sm.column_dimensions[c].width = w
r = 4
sm.cell(row=r, column=1, value='What the team spent').font = H2
r += 1
table(sm, r, ['', 'USD', '', 'Notes'])
r += 1
put(sm, r, 1, 'All purchases, at full price')
put(sm, r, 2, f'=Purchases!$L${P_TOT}', GREEN, USD)
put(sm, r, 4, f'{len(P)} purchase lines, 2026-11-01 to 2026-11-19', NOTE)
S_ALL = r
r += 1
put(sm, r, 1, 'Paid with Amazon rewards (balance or points)')
put(sm, r, 2, f'=Purchases!$M${P_TOT}', GREEN, USD)
put(sm, r, 4, 'The second wire order, the mattress protector and $1.15 of the first wire order. Rewards are not '
              'reimbursable, so the team did not claim these', NOTE)
r += 1
put(sm, r, 1, 'Out of pocket (the amount the team claimed)', BOLD)
put(sm, r, 2, f'=B{S_ALL}-B{S_ALL + 1}', BOLD, USD)
put(sm, r, 4, 'All purchases minus the rewards-paid amounts', NOTE)
r += 2

sm.cell(row=r, column=1, value='By subsystem').font = H2
r += 1
table(sm, r, ['Subsystem', 'Full price', 'Out of pocket', 'What it covers'])
r += 1
SUBS = [
    ('Mat textile', 'Two silver zebra electrode layers, the piezoresistive sensing layer, shipping'),
    ('Mat harness', 'Lead wire from the 82 fabric stripes to the JST-XH plugs'),
    ('Mat build supplies', 'Conductive and non-conductive fabric tape and grommets, used to build the mat'),
    ('Controller board', 'The JLCPCB order: 2 assembled boards, 3 bare spares, shipping and taxes'),
    ('Board accessories', 'BME280 sensor, coin cell for the clock (and a bungee)'),
    ('Bed', 'Waterproof mattress protector over the mat'),
    ('Tools', 'Crimping tool and connector kit'),
    ('Breadboard prototype', 'Velostat, ESP32-S3 dev boards and mux breakouts for the first prototype'),
]
first = r
for sub, what in SUBS:
    put(sm, r, 1, sub)
    put(sm, r, 2, f'=SUMIFS({rng("L")},{rng("B")},A{r})', fmt=USD)
    put(sm, r, 3, f'=SUMIFS({rng("N")},{rng("B")},A{r})', fmt=USD)
    put(sm, r, 4, what, NOTE)
    r += 1
put(sm, r, 1, 'Total', BOLD)
put(sm, r, 2, f'=SUM(B{first}:B{r - 1})', BOLD, USD)
put(sm, r, 3, f'=SUM(C{first}:C{r - 1})', BOLD, USD)
put(sm, r, 4, 'Equals the totals above', NOTE)
r += 2

sm.cell(row=r, column=1, value='By role').font = H2
r += 1
table(sm, r, ['Role', 'Full price', 'Out of pocket', 'Notes'])
r += 1
first = r
for role, what in ((FINAL, 'Parts of the Leva system as built and tested'),
                   (TOOL, 'Used to build it; not part of it'),
                   (PROTO, 'The breadboard prototype before the PCB')):
    put(sm, r, 1, role)
    put(sm, r, 2, f'=SUMIFS({rng("L")},{rng("C")},A{r})', fmt=USD)
    put(sm, r, 3, f'=SUMIFS({rng("N")},{rng("C")},A{r})', fmt=USD)
    put(sm, r, 4, what, NOTE)
    r += 1
R_FINAL = first
put(sm, r, 1, 'Total', BOLD)
put(sm, r, 2, f'=SUM(B{first}:B{r - 1})', BOLD, USD)
put(sm, r, 3, f'=SUM(C{first}:C{r - 1})', BOLD, USD)
r += 2

sm.cell(row=r, column=1, value='Rough cost to build another system').font = H2
r += 1
table(sm, r, ['', 'USD', '', 'Notes'])
r += 1
put(sm, r, 1, 'The final-system purchases again, at the prices paid')
put(sm, r, 2, f'=B{R_FINAL}', fmt=USD)
put(sm, r, 4, 'An upper bound for one system: the fabric, wire and tape come in larger amounts than one mat needs '
              '(see "One mat - quantities"), and the JLCPCB minimum order makes 2 assembled boards', NOTE)
r += 1
asm = next(i for i, p in enumerate(P) if p[3].startswith('Controller PCB, factory'))
put(sm, r, 1, 'JLCPCB order, per assembled board (incl. shipping and taxes)')
put(sm, r, 2, f'=SUMIFS({rng("L")},{rng("B")},"Controller board")/Purchases!$H${PF + asm}', fmt=USD)
put(sm, r, 4, 'The whole board order divided by the 2 assembled boards it produced', NOTE)
r += 1
put(sm, r, 1, 'Hand-build alternative: board parts from DigiKey (not bought)')
put(sm, r, 2, "='Hand-build parts (DigiKey)'!$I$32", GREEN, USD)
put(sm, r, 4, 'Reference only: single-unit DigiKey prices of 2026-11-18 for one bare board\'s parts, before '
              'shipping. Cart in digikey_cart_link.txt', NOTE)
SM_DK_ROW = r
r += 2
note(sm, r, 'Not costed: things the team already had (microSD card, USB-C cable, USB power, the two hand-fitted '
     '47 µF capacitors) and the research capture rig (phones, laptop, printed tags; see "Capture rig '
     '(research)"). Leva_BOM.csv is the Purchases sheet as a flat table.', 4, 42)

# ------------------------------------------------------------------ Controller board (JLCPCB)
jl = wb.create_sheet('Controller board (JLCPCB)')
title(jl, 'Controller board: how the team\'s boards were made (JLCPCB, ordered 2026-11-19)',
      'Board: pcb_18x64_jst, 2 layers, 126 x 92 mm, 1.6 mm FR-4, 1 oz copper, tented vias. Upload '
      '03_Electronics_Power/pcb_layout/fabrication/bed_exit_18x64_jst_gerbers.zip; for assembly also '
      'jlcpcb_assembly/bom_jlcpcb.csv and cpl_jlcpcb.csv. Amounts link to the Purchases sheet.', 6)
table(jl, 4, ['Invoice line', 'Qty', 'Amount (USD)', 'Notes'], (54, 12, 14, 60))
r = 5
jl_first = r
for i, p in enumerate(P):
    if p[0] != 'Controller board':
        continue
    put(jl, r, 1, p[3])
    put(jl, r, 2, f'=Purchases!$H${PF + i}', GREEN)
    put(jl, r, 3, f'=Purchases!$L${PF + i}', GREEN, USD)
    put(jl, r, 4, p[4], NOTE)
    r += 1
put(jl, r, 1, 'Total paid for the board order', BOLD)
put(jl, r, 3, f'=SUM(C{jl_first}:C{r - 1})', BOLD, USD)
r += 2
jl.cell(row=r, column=1, value='Parts JLCPCB fitted (LCSC numbers, from jlcpcb_assembly/bom_jlcpcb.csv)').font = H2
r += 1
table(jl, r, ['Part', 'Qty per board', 'LCSC #', 'Designators', 'Footprint', 'Part class'])
for c, w in zip('EF', (44, 12)):
    jl.column_dimensions[c].width = w
r += 1
extended = ('Keystone', 'USB4105', 'USBLC6', 'XC6220', 'MF-NSMF', 'SN74HC595', 'CD74HC4067', '4D03WGJ', 'YC164',
            'DM3AT', 'RV-3032', 'ESP32')
for x in csv.DictReader(open(REPO / 'pcb_18x64_jst/jlcpcb/bom_jlcpcb.csv')):
    n = len([d for d in x['Designator'].split(',') if d.strip()])
    cls = 'Extended' if any(k in x['Comment'] for k in extended) else 'Basic'
    for i, v in enumerate([x['Comment'], n, x['LCSC Part #'], x['Designator'], x['Footprint'], cls]):
        put(jl, r, i + 1, v)
    r += 1
r += 1
note(jl, r, 'Fitted by hand after assembly: J5 (1x4 socket for the BME280) and SW1/SW2 (TL3342F160QG; JLCPCB '
     'did not stock it), plus C20/C21 (2 x 47 µF). The status LED is the red KT-0603R (a JLCPCB Basic part) '
     'instead of the green LTST-C191KGKT. 03_Electronics_Power/kicad_source/README.md, "Assembly at JLCPCB", '
     'explains each substitution.', 6, 42)

# ------------------------------------------------------------------ Hand-build alternative (DigiKey)
dk = wb.create_sheet('Hand-build parts (DigiKey)')
title(dk, 'Hand-build alternative: parts for one board from DigiKey (reference; not bought)',
      'For anyone soldering a bare board instead of paying for factory assembly. Source: '
      'pcb_18x64_jst/bom_digikey.csv; single-unit prices and stock on digikey.com 2026-11-18 (100 pF: '
      '2026-11-19). Cart: digikey_cart_link.txt (FastAdd link and Bulk Add list). Blue = input; black = formula.', 11)
table(dk, 4, ['Qty', 'Ref', 'Description', 'Manufacturer', 'MPN', 'Supplier', 'Supplier PN', 'Unit (USD)',
              'Ext (USD)', 'Stock then', 'Notes'], (6, 14, 40, 18, 34, 10, 36, 11, 11, 11, 40))
rows = list(csv.DictReader(open(REPO / 'pcb_18x64_jst/bom_digikey.csv')))
r = 5
for x in rows:
    q, unit = int(x['Quantity']), float(x['Unit Price (USD)'])
    put(dk, r, 1, q, BLUE)
    put(dk, r, 2, x['Customer Reference'])
    put(dk, r, 3, x['Description'])
    put(dk, r, 4, x['Manufacturer'])
    put(dk, r, 5, x['Manufacturer Part Number'])
    put(dk, r, 6, 'DigiKey')
    put(dk, r, 7, x['DigiKey Part Number'])
    put(dk, r, 8, unit, BLUE, USD4)
    put(dk, r, 9, f'=A{r}*H{r}', fmt=USD)
    put(dk, r, 10, int(x['DigiKey Stock 2026-11-18 (C 100p: 2026-11-19)']), fmt='#,##0')
    put(dk, r, 11, '')
    r += 1
for ref in ('C20', 'C21'):
    put(dk, r, 1, 1, BLUE)
    put(dk, r, 2, ref)
    put(dk, r, 3, '47 µF electrolytic, radial D6.3 mm P2.5 mm, ≥ 6.3 V (one at each end of the mat circuit)')
    for c in (4, 5, 7, 10):
        put(dk, r, c, '')
    put(dk, r, 6, 'any')
    put(dk, r, 8, None, BLUE, USD4)
    put(dk, r, 9, f'=IF(H{r}="",0,A{r}*H{r})', fmt=USD)
    put(dk, r, 11, 'Hand-fitted on both routes; the team used parts on hand. Type a price if buying')
    r += 1
put(dk, r, 8, 'Total', BOLD)
put(dk, r, 9, f'=SUM(I5:I{r - 1})', BOLD, USD)
assert r == 32, r   # the Summary links to I32
dk.freeze_panes = 'A5'
dk_sum = round(sum(float(x['Ext Price (USD)']) for x in rows), 2)

# ------------------------------------------------------------------ One mat: quantities
mq = wb.create_sheet('One mat - quantities')
title(mq, 'One mat: how much of each material it takes',
      'For anyone building another mat. The geometry inputs are blue; "Bought" links to the Purchases sheet. '
      'Fabric areas are the sensing area only: add a margin for hems and leads.', 6)
for c, w in zip('ABCDEF', (50, 12, 12, 14, 14, 60)):
    mq.column_dimensions[c].width = w
r = 4
mq.cell(row=r, column=1, value='Mat geometry').font = H2
r += 1
table(mq, r, ['Input', 'Value', 'Unit', '', '', 'Notes'])
r += 1
geo = [('Sensing area, length', 1.60, 'm', 'Along the bed, column 1 at the head end'),
       ('Sensing area, width', 0.45, 'm', 'Across the bed'),
       ('Rows (stripes running the length of the mat)', 18, 'rows', 'Driven by 3 x 74HC595'),
       ('Columns (stripes running across the mat)', 64, 'columns', 'Read by 4 x CD74HC4067')]
G = {}
for label, v, unit, nt in geo:
    put(mq, r, 1, label)
    put(mq, r, 2, v, BLUE, '0.00' if isinstance(v, float) else '0')
    put(mq, r, 3, unit)
    put(mq, r, 6, nt, NOTE)
    G[label.split(' (')[0].split(',')[-1].strip()] = f'$B${r}'
    r += 1
L, Wd, NR, NC = G['length'], G['width'], G['Rows'], G['Columns']
put(mq, r, 1, 'Sensing area')
put(mq, r, 2, f'={L}*{Wd}', fmt='0.00')
put(mq, r, 3, 'm²')
AREA = f'$B${r}'
r += 2
mq.cell(row=r, column=1, value='Materials').font = H2
r += 1
table(mq, r, ['Material', 'One mat needs', 'Unit', 'Bought', 'Left over', 'Notes'])
r += 1
iz = next(i for i, p in enumerate(P) if p[3].startswith('Silver'))
ipz = next(i for i, p in enumerate(P) if p[3].startswith('Piezoresistive'))
mats = [('Silver zebra fabric (2 electrode layers)', f'=2*{AREA}', 'm²', f'=Purchases!$H${PF + iz}',
         'One layer cut for rows, one for columns'),
        ('Piezoresistive fabric (1 sensing layer)', f'={AREA}', 'm²', f'=Purchases!$H${PF + ipz}',
         ''),
        ('Lead wires, one per stripe', f'={NR}+{NC}', 'leads', None,
         'Lengths depend on where the board sits; two 6-colour packs of 28 AWG were bought')]
for m, need, unit, bought, nt in mats:
    put(mq, r, 1, m)
    put(mq, r, 2, need, fmt='0.00' if unit == 'm²' else '0')
    put(mq, r, 3, unit)
    put(mq, r, 4, bought, GREEN if bought else BLACK, '0.00' if bought else None)
    put(mq, r, 5, f'=D{r}-B{r}' if bought else None, fmt='0.00')
    put(mq, r, 6, nt, NOTE)
    r += 1
r += 1
mq.cell(row=r, column=1, value='Harness connectors (JST-XH, 2.50 mm)').font = H2
r += 1
table(mq, r, ['Part', 'Qty', 'LCSC #', 'Unit (USD)', 'Ext (USD)', 'Notes'])
r += 1
jst = [('Header, 5 pin, vertical (board side), B5B-XH-A(LF)(SN)', 10, 'C157991', 0.0896,
        'Rows: J11, J13. Columns: 8 (5, 3, 3, 5 pins per mux)'),
       ('Header, 3 pin, vertical (board side), B3B-XH-A(LF)(SN)', 10, 'C144394', 0.0479, 'Rows: J12, J14. Columns: 8'),
       ('Header, 2 pin, vertical (board side), B2B-XH-A(LF)(SN)', 1, 'C158012', 0.0371, 'Rows 17-18: J15'),
       ('Housing, 5 pin (mat side), XHP-5', 10, 'C144404', 0.0257, ''),
       ('Housing, 3 pin (mat side), XHP-3', 10, 'C144402', 0.0218, ''),
       ('Housing, 2 pin (mat side), XHP-2', 1, 'C144401', 0.0242, ''),
       ('Crimp contact, 22-28 AWG, SXH-001T-P0.6', 82, 'C140573', 0.0115, 'One per lead; buy ~10% spare')]
jf = r
for part, q, lcsc, price, nt in jst:
    put(mq, r, 1, part)
    put(mq, r, 2, q, BLUE)
    put(mq, r, 3, lcsc)
    put(mq, r, 4, price, BLUE, USD4)
    put(mq, r, 5, f'=B{r}*D{r}', fmt=USD)
    put(mq, r, 6, nt, NOTE)
    r += 1
put(mq, r, 4, 'Total', BOLD)
put(mq, r, 5, f'=SUM(E{jf}:E{r - 1})', BOLD, USD)
put(mq, r, 6, 'LCSC single-unit prices, 2026-12-12, for anyone buying new. The team had these on hand (the crimp '
              'kit on the Purchases sheet includes JST-XH connectors)', NOTE)
r += 2
note(mq, r, 'Pinout: 03_Electronics_Power/mat_wiring/mat_harness_pinout.csv. Header pin 1 (square pad) carries the '
     'HIGHEST row or column number of each plug.', 6)

# ------------------------------------------------------------------ Capture rig (research only)
cr = wb.create_sheet('Capture rig (research)')
title(cr, 'Data-collection rig (not part of the product)',
      'What the team used to record synchronized ground truth (3D skeleton labels). All team-owned; not costed.', 4)
table(cr, 4, ['Item', 'Qty', 'Spec / software', 'Role'], (34, 6, 56, 60))
rig = [
    ('iPhone', 2, 'Blackmagic Camera app (free), Remote Camera mode; 24 fps, HD 9:16', 'Two views of the bed for '
     'MediaPipe pose + triangulation'),
    ('Mac (Apple silicon)', 1, 'tools/cineremote_sync recorder; Python 3.14; ml/ (PyTorch, MPS)',
     'Recorder, dashboard, 3D pose pipeline, training, Live page'),
    ('AprilTags, printed', 3, 'tag25h9, black square 181 mm; tag 1 taped to the bed frame',
     'Camera extrinsics; tag 1 = the shared coordinate frame'),
    ('ChArUco board, printed (optional)', 1, 'calibrate_camera.py board: 30 mm squares, US Letter',
     'Per-phone lens calibration'),
    ('Heart-rate strap (optional)', 1, 'any Bluetooth HR broadcast strap (a WHOOP was used)',
     'Recorded in some takes; hidden in the UI and left out of the exported data'),
]
for i, row in enumerate(rig):
    for j, v in enumerate(row):
        put(cr, 5 + i, j + 1, v, BLUE if j == 1 else BLACK)

for ws in wb:
    ws.sheet_view.showGridLines = False
wb.save(OUT)
with open(OUT.with_suffix('.csv'), 'w', newline='') as f:
    w = csv.writer(f)
    w.writerow(['line', 'subsystem', 'role', 'item', 'description', 'supplier', 'product_link', 'qty', 'unit',
                'unit_usd', 'tax_shipping_usd', 'total_usd', 'paid_with_rewards_usd', 'out_of_pocket_usd', 'date',
                'notes'])
    w.writerows(flat)
tot = sum(float(x[11]) for x in flat)
rew = sum(float(x[12]) for x in flat)
print(f'python check: total {tot:.2f}  rewards {rew:.2f}  out of pocket {tot - rew:.2f}  DigiKey {dk_sum}')
