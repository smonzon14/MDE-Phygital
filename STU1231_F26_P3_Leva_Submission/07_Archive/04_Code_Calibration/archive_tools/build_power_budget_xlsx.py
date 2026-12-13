"""Builds 03_Electronics_Power/power/power_budget.xlsx: the board's supply-current estimate and thermal check.

Usage: python build_power_budget_xlsx.py <out .xlsx>
Formulas are written without cached values; open the file in Excel or LibreOffice to calculate them.

The current is estimated from the schematic (pcb_18x64_jst/netlist.json), the firmware's settings, the recorded
takes and the parts' datasheets. It has not been measured: the yellow "Measured" column on the Power budget sheet
is for a USB power-meter reading, and the thermal check uses it in place of the estimate once it is filled in.
"""
import sys
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

OUT = sys.argv[1]
F = 'Arial'
BLUE = Font(name=F, color='0000FF')
GREEN = Font(name=F, color='008000')
BLACK = Font(name=F)
BOLD = Font(name=F, bold=True)
H1 = Font(name=F, bold=True, size=14)
NOTE = Font(name=F, italic=True, color='555555', size=9)
YELLOW = PatternFill('solid', fgColor='FFFF00')
HEAD = PatternFill('solid', fgColor='DDE3EE')
thin = Side(style='thin', color='BBBBBB')
BOX = Border(top=thin, bottom=thin, left=thin, right=thin)
WRAP = Alignment(wrap_text=True, vertical='top')

ESP = 'Espressif ESP32-S3-WROOM-1 & WROOM-1U datasheet v1.8'
wb = Workbook()


def put(ws, ref, value, font=BLACK, fmt=None, fill=None, comment=None, border=True, wrap=False):
    c = ws[ref]
    c.value = value
    c.font = font
    if fmt:
        c.number_format = fmt
    if fill:
        c.fill = fill
    if comment:
        c.comment = Comment(comment, 'archive')
    if border:
        c.border = BOX
    if wrap:
        c.alignment = WRAP
    return c


def note(ws, ref, text, merge_to, height):
    ws[ref] = text
    ws[ref].font = NOTE
    ws[ref].alignment = WRAP
    ws.merge_cells(f'{ref}:{merge_to}')
    ws.row_dimensions[ws[ref].row].height = height


# ================================================================== sheet 1: power budget
ws = wb.active
ws.title = 'Power budget'
for col, w in zip('ABCDEFGHIJ', (46, 11, 11, 11, 11, 11, 11, 11, 11, 62)):
    ws.column_dimensions[col].width = w
ws['A1'] = 'Leva mat controller (pcb_18x64_jst, rev A-JST): power budget'
ws['A1'].font = H1
note(ws, 'A2', 'USB-powered, 5 V in, one 3.3 V linear regulator. Legend: blue = input (source in column J); black = '
     'formula; green = link to the Current estimate sheet; yellow = empty until measured: type a USB power-meter '
     'reading (mA) and the row uses it instead of the estimate. The currents are estimates, not measurements.',
     'J2', 30)

r = 4
ws[f'A{r}'] = 'Inputs'
ws[f'A{r}'].font = BOLD
inputs = [
    ('VBUS, nominal (V)', 5.0, '0.00', 'USB 2.0 / USB-C default power: 5 V'),
    ('VBUS, maximum (V)', 5.25, '0.00', 'USB 2.0 specification upper limit (5 V +5%)'),
    ('LDO output (V)', 3.3, '0.00', 'U3 Torex XC6220B331MR-G, fixed 3.3 V, 1 A'),
    ('LDO thermal resistance, junction-ambient (°C/W)', 166.7, '0.0',
     'Torex XC6220 datasheet, SOT-25 on the Torex test board (this board has GND pours on both layers)'),
    ('Ambient temperature (°C)', 25, '0',
     'Indoor room; the on-board BME280 read 20.8-22.8 °C across the 25 takes (env.csv); 25 °C adds margin'),
    ('LDO max junction temperature (°C)', 125, '0', 'Torex XC6220 datasheet, absolute maximum'),
    ('Fuse F1 hold current at 23 °C (A)', 0.50, '0.00', 'Bourns MF-NSMF050-2 datasheet'),
    ('Fuse F1 hold current at 40 °C (A)', 0.44, '0.00', 'Bourns MF-NSMF050-2 datasheet, thermal derating'),
    ('Fuse F1 hold current at 60 °C (A)', 0.35, '0.00', 'Bourns MF-NSMF050-2 datasheet, thermal derating'),
]
put(ws, f'A{r + 1}', 'Quantity', BOLD, fill=HEAD)
put(ws, f'B{r + 1}', 'Value', BOLD, fill=HEAD)
put(ws, f'J{r + 1}', 'Source', BOLD, fill=HEAD)
ref = {}
for i, (label, v, fmt, src) in enumerate(inputs):
    row = r + 2 + i
    put(ws, f'A{row}', label)
    put(ws, f'B{row}', v, BLUE, fmt)
    put(ws, f'J{row}', src, NOTE)
    ref[label] = f'$B${row}'
VN, VX, VO = ref['VBUS, nominal (V)'], ref['VBUS, maximum (V)'], ref['LDO output (V)']
TH, TA, TJ = (ref['LDO thermal resistance, junction-ambient (°C/W)'], ref['Ambient temperature (°C)'],
              ref['LDO max junction temperature (°C)'])
H40 = ref['Fuse F1 hold current at 40 °C (A)']
row = r + 2 + len(inputs)
put(ws, f'A{row}', 'Sustained current that takes the LDO to its limit (mA)', BOLD)
put(ws, f'B{row}', f'=({TJ}-{TA})/({TH}*({VX}-{VO}))*1000', BOLD, '0')
put(ws, f'J{row}', 'At VBUS maximum and the ambient above: the SOT-25 package\'s real ceiling on this board', NOTE)
LIMIT_ROW = row

# ---------------------------------------------------------------- operating modes (estimate rows filled in later)
MODES_HDR = LIMIT_ROW + 2
PEAK_HDR = MODES_HDR + 10

# ================================================================== sheet 2: current estimate
ce = wb.create_sheet('Current estimate')
for col, w in zip('ABCDEFGHIJ', (50, 10, 10, 10, 10, 10, 10, 10, 10, 70)):
    ce.column_dimensions[col].width = w
ce['A1'] = 'Supply current, estimated part by part from the schematic (mA at 3.3 V)'
ce['A1'].font = H1
note(ce, 'A2', 'Not measured. Each load on the 3.3 V rail, from the schematic (netlist.json), the firmware\'s '
     'settings, the 25 recorded takes and the datasheets, for each way the board is used. The linear regulator '
     'passes the same current through from USB, so the 5 V input current is the total here (plus microamps). '
     'Blue = input with its source; yellow = assumption, typical | high; black = formula.', 'J2', 42)


def section(row, title_, heads):
    ce[f'A{row}'] = title_
    ce[f'A{row}'].font = BOLD
    for c, h in heads:
        put(ce, f'{c}{row + 1}', h, BOLD, fill=HEAD, wrap=True)
    return row + 2


# ---- datasheet figures
D = {}
r = section(4, 'Datasheet figures (typical unless marked max)', [('A', 'Figure'), ('B', 'Value'), ('C', 'Unit'),
                                                                   ('J', 'Source')])
datasheet = [
    ('cpu1', 'ESP32-S3 at 240 MHz: one core busy, other idle, peripheral clocks on', 65.9, 'mA',
     f'{ESP}, Table 6-6 (Modem-sleep), "Single core running 32-bit data access instructions", all peripheral '
     'clocks enabled'),
    ('cpu2', 'ESP32-S3 at 240 MHz: both cores busy, peripheral clocks on', 81.3, 'mA',
     f'{ESP}, Table 6-6, "Dual core running 32-bit data access instructions", all peripheral clocks enabled'),
    ('idle', 'ESP32-S3 at 240 MHz: both cores idle (WAITI), peripheral clocks off', 32.9, 'mA',
     f'{ESP}, Table 6-6. Used as the idle baseline inside the radio figures, which are rated with the CPU idle'),
    ('flash', 'Flash access, 80 Mbit/s, SPI 2-line', 10, 'mA', f'{ESP}, Table 6-6 note 3'),
    ('bt15', 'Bluetooth LE transmit at -15 dBm (peak)', 119, 'mA', f'{ESP}, Table 6-5'),
    ('bt0', 'Bluetooth LE transmit at 0 dBm (peak)', 187, 'mA', f'{ESP}, Table 6-5'),
    ('btrx', 'Bluetooth LE receive', 93, 'mA', f'{ESP}, Table 6-5'),
    ('wrx', 'Wi-Fi receive, 802.11b/g/n HT20', 95, 'mA', f'{ESP}, Table 6-4'),
    ('wtx', 'Wi-Fi transmit, 802.11n HT20 MCS7 @ 17.5 dBm (peak)', 286, 'mA', f'{ESP}, Table 6-4'),
    ('wtxb', 'Wi-Fi transmit, 802.11b 1 Mbps @ 20.5 dBm (peak, the largest)', 355, 'mA', f'{ESP}, Table 6-4'),
    ('hc595', 'SN74HC595 supply current, max at 25 °C (each)', 0.008, 'mA', 'TI SN74HC595 datasheet SCLS041J, '
     'ICC at 6 V, IO = 0: 8 µA (25 °C)'),
    ('hc595t', 'SN74HC595 supply current, max -40 to 85 °C (each)', 0.08, 'mA', 'TI SCLS041J, ICC: 80 µA'),
    ('hc4067', 'CD74HC4067 quiescent current, max at 25 °C (each)', 0.008, 'mA', 'TI CD74HC4067 datasheet '
     'SCHS209D, ICC at 6 V: 8 µA (25 °C)'),
    ('hc4067t', 'CD74HC4067 quiescent current, max -55 to 85 °C (each)', 0.08, 'mA', 'TI SCHS209D, ICC: 80 µA'),
    ('rtc', 'RV-3032-C7 clock current', 0.00016, 'mA', 'Micro Crystal RV-3032-C7 Application Manual rev 1.3: '
     '160 nA at VDD = 3.0 V, 25 °C'),
    ('bme', 'BME280 at 1 Hz, humidity + pressure + temperature', 0.0036, 'mA', 'Bosch BME280 datasheet '
     'BST-BME280-DS001-24 rev 1.24: 3.6 µA'),
]
for key, label, v, unit, src in datasheet:
    put(ce, f'A{r}', label)
    put(ce, f'B{r}', v, BLUE, '0.0####')
    put(ce, f'C{r}', unit)
    put(ce, f'J{r}', src, NOTE, wrap=True)
    D[key] = f'$B${r}'
    r += 1

# ---- board facts
r = section(r + 1, 'From the schematic, the firmware and the recorded takes', [('A', 'Figure'), ('B', 'Value'),
                                                                               ('C', 'Unit'), ('J', 'Source')])
board = [
    ('v33', 'Supply voltage', "='Power budget'!" + VO, 'V', 'Power budget sheet', GREEN),
    ('r4', 'R4, status LED D1 series resistor', 1000, 'Ω', 'netlist.json. D1 is on whenever the board is powered '
     '(firmware main.cpp, led namespace); JLCPCB fitted a red KT-0603R in place of the green LTST-C191KGKT', BLUE),
    ('r7', 'R7, pull-up on the shift registers\' ~OE', 10000, 'Ω', 'netlist.json. The firmware holds ~OE low '
     'while it scans, so R7 carries 3.3 V all the time', BLUE),
    ('mat', 'Mat drive, median frame with someone on the bed', 1.51, 'mA', 'Computed from the 25 takes '
     '(138,922 frames with 20+ cells over 100 mV): per row, the column voltages / 4.7 kΩ pulldowns, plus a '
     'first-order estimate of the current into the other rows (held low) through pressed cells; averaged over the '
     '18 rows. The pulldowns alone: 0.96 mA', BLUE),
    ('matx', 'Mat drive, largest frame recorded', 2.47, 'mA', 'Same calculation, largest of 183,323 frames. The '
     'busiest single row reached 5.9 mA', BLUE),
    ('ci1', 'Bluetooth connection interval, shortest', 15, 'ms', 'firmware ble_link.cpp: updateConnParams(12, 24) '
     'in 1.25 ms units = 15-30 ms; ~1.9 kB/s sent (status lines of the takes)', BLUE),
    ('ci2', 'Bluetooth connection interval, longest', 30, 'ms', 'as above', BLUE),
    ('ai1', 'Advertising interval, shortest', 30, 'ms', 'NimBLE default for connectable advertising '
     '(BLE_GAP_ADV_FAST_INTERVAL1, 30-60 ms); the firmware sets none', BLUE),
    ('ai2', 'Advertising interval, longest', 60, 'ms', 'as above', BLUE),
    ('sdrate', 'SD logging rate', 35, 'kB/s', 'firmware/mat18x64/README.md (microSD)', BLUE),
    ('sdspeed', 'SD write speed', 1000, 'kB/s', 'firmware sdcard.cpp: 20 MHz x 4 lines, "~1 MB/s measured '
     'writing"', BLUE),
]
for key, label, v, unit, src, font in board:
    put(ce, f'A{r}', label)
    put(ce, f'B{r}', v, font, '0.0##' if isinstance(v, float) else None)
    put(ce, f'C{r}', unit)
    put(ce, f'J{r}', src, NOTE, wrap=True)
    D[key] = f'$B${r}'
    r += 1
put(ce, f'A{r}', 'Bluetooth LE transmit at -12 dBm (the firmware\'s setting)')
put(ce, f'B{r}', f'={D["bt15"]}+({D["bt0"]}-{D["bt15"]})*(-12-(-15))/(0-(-15))', fmt='0.0')
put(ce, f'C{r}', 'mA')
put(ce, f'J{r}', 'Straight line between the -15 dBm and 0 dBm figures', NOTE)
D['bt12'] = f'$B${r}'
r += 1

# ---- assumptions
r = section(r + 1, 'Assumptions (yellow): change them and every total updates',
            [('A', 'Assumption'), ('B', 'Typical'), ('C', 'High'), ('D', 'Unit'), ('J', 'Why')])
assumptions = [
    ('flash', 'Flash and PSRAM access on top of the CPU figure', 5, 10, 'mA',
     'Code runs from cache; the datasheet gives 10 mA for continuous flash access'),
    ('ton_c', 'Radio on per Bluetooth connection event', 1.5, 2.5, 'ms',
     'Wake-up, receive and transmit of one short packet; ~1.9 kB/s is under 100 bytes per event'),
    ('ton_a', 'Radio on per advertising event (3 channels + scan response)', 1.5, 2.5, 'ms',
     'Three advertising packets with a listen window after each'),
    ('wair', 'Wi-Fi transmit airtime (hypothetical Wi-Fi mode)', 0.05, 0.10, 'fraction',
     'Power save off, so the receiver is always on; ~35 kB/s plus overhead at tens of Mbit/s'),
    ('usb_on', 'Native USB, streaming frames to a computer', 5, 8, 'mA', 'The USB transceiver is not in the '
     'datasheet\'s tables'),
    ('usb_idle', 'Native USB with nothing reading it', 0, 2, 'mA', 'A charger, or a computer port that is idle'),
    ('sd_idle', 'microSD card idle (mounted, not writing)', 0.5, 2, 'mA', 'Card standby'),
    ('sd_wr', 'microSD card while busy writing', 50, 100, 'mA', 'Card-dependent; 100 mA is the high end'),
    ('sd_busy', 'Card busy time, as a multiple of the bus transfer time', 2, 3, 'x',
     'The card keeps programming after each transfer'),
    ('vf', 'Status LED forward voltage at ~1 mA', 1.9, 1.8, 'V', 'Red LED; a lower voltage means more current'),
    ('brk', 'BME280 breakout\'s own parts (regulator, level shifters)', 0, 1, 'mA',
     'The breakout plugged into J5 is not in the schematic'),
]
A = {}
for key, label, typ, high, unit, why in assumptions:
    put(ce, f'A{r}', label)
    put(ce, f'B{r}', typ, BLUE, '0.0##', fill=YELLOW)
    put(ce, f'C{r}', high, BLUE, '0.0##', fill=YELLOW)
    put(ce, f'D{r}', unit)
    put(ce, f'J{r}', why, NOTE, wrap=True)
    A[key] = (f'$B${r}', f'$C${r}')
    r += 1

# ---- estimate table
r += 1
ce[f'A{r}'] = 'Estimate by load and mode (mA at 3.3 V)'
ce[f'A{r}'].font = BOLD
r += 1
MODES = [('ble', 'Live, Bluetooth'), ('usb', 'Live, USB'), ('sd', 'Offline, SD logging'),
         ('wifi', 'Wi-Fi + SD (not in firmware)')]
put(ce, f'A{r}', 'Load', BOLD, fill=HEAD)
for k, (_, name) in enumerate(MODES):
    c1, c2 = get_column_letter(2 + 2 * k), get_column_letter(3 + 2 * k)
    put(ce, f'{c1}{r}', name, BOLD, fill=HEAD, wrap=True)
    ce.merge_cells(f'{c1}{r}:{c2}{r}')
put(ce, f'J{r}', 'How', BOLD, fill=HEAD)
ce.row_dimensions[r].height = 28
r += 1
put(ce, f'A{r}', '', fill=HEAD)
for k in range(4):
    put(ce, f'{get_column_letter(2 + 2 * k)}{r}', 'Typical', BOLD, fill=HEAD)
    put(ce, f'{get_column_letter(3 + 2 * k)}{r}', 'High', BOLD, fill=HEAD)
put(ce, f'J{r}', '', fill=HEAD)
r += 1


def a(key, h):
    return A[key][1 if h else 0]


rows = []  # (label, how, {mode: (typ, high)})
rows.append(('CPU and digital: one core scanning the mat at 240 MHz',
             'Typical: one core busy, the other mostly idle (Bluetooth, SD writer and LED tasks). High: both busy',
             {m: (f'={D["cpu1"]}', f'={D["cpu2"]}') for m, _ in MODES}))
rows.append(('Flash and PSRAM access', 'Assumption',
             {m: (f'={a("flash", 0)}', f'={a("flash", 1)}') for m, _ in MODES}))
bt_rf = f'(({D["bt12"]}+{D["btrx"]})/2-{D["idle"]})'
adv_rf = f'({D["bt12"]}-{D["idle"]})'
rows.append(('Radio', 'Bluetooth: radio-on time / interval x (mean of transmit at -12 dBm and receive, less the idle '
             'baseline). USB: advertising is paused while a computer reads frames. Offline: advertising. Wi-Fi: '
             'receiver always on, plus transmit airtime',
             {'ble': (f'={a("ton_c", 0)}/(({D["ci1"]}+{D["ci2"]})/2)*{bt_rf}', f'={a("ton_c", 1)}/{D["ci1"]}*{bt_rf}'),
              'usb': ('=0', '=0'),
              'sd': (f'={a("ton_a", 0)}/(({D["ai1"]}+{D["ai2"]})/2)*{adv_rf}', f'={a("ton_a", 1)}/{D["ai1"]}*{adv_rf}'),
              'wifi': (f'=({D["wrx"]}-{D["idle"]})+{a("wair", 0)}*({D["wtx"]}-{D["wrx"]})',
                       f'=({D["wrx"]}-{D["idle"]})+{a("wair", 1)}*({D["wtx"]}-{D["wrx"]})')}))
rows.append(('Native USB', 'Assumption: streaming in USB mode, idle otherwise',
             {m: ((f'={a("usb_on", 0)}', f'={a("usb_on", 1)}') if m == 'usb' else
                  (f'={a("usb_idle", 0)}', f'={a("usb_idle", 1)}')) for m, _ in MODES}))
sd_log = lambda h: f'={a("sd_idle", h)}+{D["sdrate"]}/{D["sdspeed"]}*{a("sd_busy", h)}*{a("sd_wr", h)}'
rows.append(('microSD card', 'Live modes: idle (the board never writes while a computer receives frames). Logging: '
             'idle + write rate / write speed x busy multiple x write current',
             {m: ((sd_log(0), sd_log(1)) if m in ('sd', 'wifi') else (f'={a("sd_idle", 0)}', f'={a("sd_idle", 1)}'))
              for m, _ in MODES}))
rows.append(('Mat drive: one row at a time through 220 Ω, 64 column pulldowns',
             'From the recorded column voltages: median frame / largest frame',
             {m: (f'={D["mat"]}', f'={D["matx"]}') for m, _ in MODES}))
rows.append(('Status LED D1 (on whenever powered)', '(3.3 V - forward voltage) / R4',
             {m: (f'=({D["v33"]}-{a("vf", 0)})/{D["r4"]}*1000', f'=({D["v33"]}-{a("vf", 1)})/{D["r4"]}*1000')
              for m, _ in MODES}))
rows.append(('R7 pull-up on ~OE (held low while scanning)', '3.3 V / R7',
             {m: (f'={D["v33"]}/{D["r7"]}*1000',) * 2 for m, _ in MODES}))
rows.append(('3 shift registers + 4 multiplexers, supply current', 'Datasheet maxima: at 25 °C / up to 85 °C',
             {m: (f'=3*{D["hc595"]}+4*{D["hc4067"]}', f'=3*{D["hc595t"]}+4*{D["hc4067t"]}') for m, _ in MODES}))
rows.append(('Clock (RV-3032) and BME280 with its breakout', 'Datasheet typicals + the breakout assumption',
             {m: (f'={D["rtc"]}+{D["bme"]}+{a("brk", 0)}', f'={D["rtc"]}+{D["bme"]}+{a("brk", 1)}')
              for m, _ in MODES}))
first = r
for label, how, vals in rows:
    put(ce, f'A{r}', label, wrap=True)
    for k, (m, _) in enumerate(MODES):
        t, h = vals[m]
        put(ce, f'{get_column_letter(2 + 2 * k)}{r}', t, fmt='0.0')
        put(ce, f'{get_column_letter(3 + 2 * k)}{r}', h, fmt='0.0')
    put(ce, f'J{r}', how, NOTE, wrap=True)
    ce.row_dimensions[r].height = 40 if len(how) > 110 else 28
    r += 1
last = r - 1
put(ce, f'A{r}', 'Total (mA); also the 5 V input current', BOLD)
TOT = {}
for k, (m, _) in enumerate(MODES):
    for j, h in enumerate(('typ', 'high')):
        col = get_column_letter(2 + 2 * k + j)
        put(ce, f'{col}{r}', f'=SUM({col}{first}:{col}{last})', BOLD, '0')
        TOT[(m, h)] = f"'Current estimate'!${col}${r}"
put(ce, f'J{r}', 'Not counted: the regulator\'s own supply current, ESD-diode and capacitor leakage (microamps)',
    NOTE, wrap=True)
TOT_ROW = r
r += 1
put(ce, f'A{r}', 'Power from USB at 5 V (W)')
for k in range(8):
    col = get_column_letter(2 + k)
    put(ce, f'{col}{r}', f"={col}{TOT_ROW}/1000*'Power budget'!{VN}", GREEN, '0.00')
put(ce, f'J{r}', 'Total x nominal VBUS', NOTE)
ce.freeze_panes = 'B4'

# ================================================================== back to the power budget: modes and peaks
r = MODES_HDR
ws[f'A{r}'] = 'Operating modes: regulator heat and fuse margin'
ws[f'A{r}'].font = BOLD
heads = ('Mode', 'Typical estimate (mA)', 'High estimate (mA)', 'Measured (mA)', 'Used for the check (mA)',
         'LDO loss at VBUS max (W)', 'Junction temp (°C)', 'Margin to Tj max (°C)', 'Fuse margin at 40 °C (A)',
         'Status / basis')
for c, h in zip('ABCDEFGHIJ', heads):
    put(ws, f'{c}{r + 1}', h, BOLD, fill=HEAD, wrap=True)
ws.row_dimensions[r + 1].height = 42
mode_rows = [
    ('ble', 'Live stream over Bluetooth LE (how every take was recorded)',
     'Estimate from the schematic (Current estimate sheet). -12 dBm, 15-30 ms connection interval.'),
    ('usb', 'Live stream over USB (Bluetooth advertising paused)', 'Estimate from the schematic.'),
    ('sd', 'Offline: logging to microSD, advertising, nothing connected', 'Estimate from the schematic.'),
    ('wifi', 'Wi-Fi streaming + SD logging (not in the firmware)',
     'Estimate from the schematic, Wi-Fi power save off. Replaces the 2026-11-19 design-review guess of 300 mA.'),
]
for i, (m, label, basis) in enumerate(mode_rows):
    row = r + 2 + i
    put(ws, f'A{row}', label, wrap=True)
    put(ws, f'B{row}', f'={TOT[(m, "typ")]}', GREEN, '0')
    put(ws, f'C{row}', f'={TOT[(m, "high")]}', GREEN, '0')
    put(ws, f'D{row}', None, BLUE, '0', fill=YELLOW, comment='Measured supply current, mA (inline USB power meter).')
    put(ws, f'E{row}', f'=IF(D{row}="",C{row},D{row})', fmt='0')
    put(ws, f'F{row}', f'=({VX}-{VO})*E{row}/1000', fmt='0.000')
    put(ws, f'G{row}', f'={TA}+F{row}*{TH}', fmt='0.0')
    put(ws, f'H{row}', f'={TJ}-G{row}', fmt='0.0;[Red]-0.0')
    put(ws, f'I{row}', f'={H40}-E{row}/1000', fmt='0.00;[Red]-0.00')
    put(ws, f'J{row}', basis, NOTE, wrap=True)
    ws.row_dimensions[row].height = 30
peak_mode_row = r + 2 + len(mode_rows)
end = peak_mode_row + 1
note(ws, f'A{end}', 'The check uses the high estimate until a measurement is typed in. Junction temperature uses '
     'the VBUS maximum (worst case). Reading: every mode the firmware has keeps the regulator near 65 °C, about 60 °C '
     'under its limit, with over 0.3 A of fuse margin at 40 °C. Even the hypothetical Wi-Fi mode stays under 90 °C; '
     'the SOT-25 package reaches its limit only above the sustained current in row ' + str(LIMIT_ROW) + '. '
     'Fit the SOT-89-5 version (XC6220B331PR-G; different pinout, U3 re-route) only if a measurement comes close '
     'to it.', f'J{end}', 54)

# ---- peak loads
r = PEAK_HDR
ws[f'A{r}'] = 'Peak loads: bursts of a few milliseconds, all on the 3.3 V regulator'
ws[f'A{r}'].font = BOLD
for c, h in zip('ABCJ', ('Load', 'Rail', 'Peak (mA)', 'Basis')):
    put(ws, f'{c}{r + 1}', h, BOLD, fill=HEAD)
loads = [
    ('ESP32-S3 module, Wi-Fi transmit burst (the largest radio figure)', '+3V3', f"='Current estimate'!{D['wtxb']}",
     f'{ESP}, Table 6-4, 802.11b at 20.5 dBm; rated with the CPU idle. Wi-Fi is not in the firmware: an upper bound '
     '(Bluetooth at -12 dBm peaks near 133 mA)'),
    ('CPU busy on top of that', '+3V3', f"='Current estimate'!{D['cpu2']}-'Current estimate'!{D['idle']}",
     'Both cores busy minus the idle baseline (Table 6-6)'),
    ('microSD card, writing', '+3V3', 200, 'Design allowance for a card write burst'),
    ('Mat drive: one row high through the 220 Ω arrays', '+3.3VA', 12,
     'Allowance; the busiest row in 183,323 recorded frames drew 5.9 mA'),
    ('Status LED D1', '+3V3', f"='Current estimate'!B{first + 6}", 'Typical from the Current estimate sheet'),
]
pf = r + 2
for i, (label, rail, ma, src) in enumerate(loads):
    row = pf + i
    put(ws, f'A{row}', label, wrap=True)
    put(ws, f'B{row}', rail)
    put(ws, f'C{row}', ma, GREEN if str(ma).startswith('=') else BLUE, '0')
    put(ws, f'J{row}', src, NOTE, wrap=True)
    ws.row_dimensions[row].height = 28
pl = pf + len(loads) - 1
tot = pl + 1
put(ws, f'A{tot}', 'Worst coincident peak (sum)', BOLD)
put(ws, f'B{tot}', '')
put(ws, f'C{tot}', f'=SUM(C{pf}:C{pl})', BOLD, '0')
put(ws, f'J{tot}', 'Every burst at once: a design check for the copper and the regulator\'s 1 A rating, not an '
    'operating point. The package heats over seconds and the PTC trips only on a sustained overload.', NOTE, wrap=True)
ws.row_dimensions[tot].height = 28
# the peak as a row of the modes table
row = peak_mode_row
put(ws, f'A{row}', 'Worst coincident peak (milliseconds; for scale only)', wrap=True)
put(ws, f'B{row}', f'=C{tot}', fmt='0')
put(ws, f'C{row}', f'=C{tot}', fmt='0')
put(ws, f'D{row}', '')
put(ws, f'E{row}', f'=C{row}', fmt='0')
put(ws, f'F{row}', f'=({VX}-{VO})*E{row}/1000', fmt='0.000')
put(ws, f'G{row}', f'={TA}+F{row}*{TH}', fmt='0.0')
put(ws, f'H{row}', f'={TJ}-G{row}', fmt='0.0;[Red]-0.0')
put(ws, f'I{row}', f'={H40}-E{row}/1000', fmt='0.00;[Red]-0.00')
put(ws, f'J{row}', 'Steady-state formulas overstate a burst that lasts milliseconds', NOTE, wrap=True)
ws.row_dimensions[row].height = 30
ws.freeze_panes = 'A4'

# ================================================================== rails sheet
rs = wb.create_sheet('Rails and protection')
cols = ('Net', 'From', 'Feeds', 'Protection / filtering (netlist refs)', 'Trace width (1 oz)', 'Notes')
for i, (h, w) in enumerate(zip(cols, (10, 26, 34, 52, 16, 50))):
    c = rs.cell(row=1, column=i + 1, value=h)
    c.font, c.fill, c.border = BOLD, HEAD, BOX
    rs.column_dimensions[get_column_letter(i + 1)].width = w
rails = [
    ('VBUS', 'USB-C J1 (GCT USB4105-GF-A)', 'F1', 'R1/R2 5.1 kΩ CC pull-downs (5 V sink); U2 USBLC6-2SC6Y ESD on D+/D-',
     '0.6 mm', 'Default USB power; locked bottom-layer bridge joins the two VBUS pad pairs'),
    ('+5V', 'F1 MF-NSMF050-2 (0.5 A hold PTC)', 'U3 LDO input', 'C1 10 µF', '0.6 mm',
     'Resettable: trips on a sustained overload'),
    ('+3V3', 'U3 XC6220B331MR-G (3.3 V, 1 A)', 'ESP32-S3 module, microSD, RTC, I2C pull-ups, LED',
     'C2 10 µF (LDO out), C3 47 µF bulk for radio bursts, C4 10 µF + C5 100 nF at the module, C7 10 µF + C8 100 nF '
     'at the microSD, C9 100 nF at the RTC', '0.4 mm', 'Star point NT1 at the LDO output'),
    ('+3.3VA', 'NT1 net tie (star point)', '3x 74HC595 row drivers, 4x CD74HC4067 column muxes',
     'C11-C17 100 nF per IC, C18/C19 1 µF per block, C20/C21 47 µF (user-fitted, one at each end of the mat '
     'circuit)', '0.4 mm', 'Own copper from the star point: module current never flows in the mat supply'),
    ('GND', '-', 'everything', 'Poured on both layers; 230 stitching vias', '0.4 mm + pours', ''),
    ('VBAT', 'BT1 CR1220 (Keystone 3000 holder)', 'U11 RV-3032 backup', 'C10 100 nF',
     '0.2 mm', 'RTC switches to the cell below 2.0 V (level switching), trickle charge off (primary cell)'),
    ('ADC_A-D', 'mux commons', 'U1 IO4-IO7 (ADC1)', 'C22-C25 100 pF C0G at the pins (τ ≈ 0.5 µs with the 4.7 kΩ '
     'source)', '0.2 mm', 'Against 2.4 GHz radio pickup; settles within the 20 µs mux settle'),
]
for i, row_ in enumerate(rails):
    for j, v in enumerate(row_):
        c = rs.cell(row=2 + i, column=j + 1, value=v)
        c.font, c.border, c.alignment = BLACK, BOX, WRAP
    rs.row_dimensions[2 + i].height = 44

# ================================================================== integrity sheet
pi = wb.create_sheet('Power integrity evidence')
cols = ('Measure', 'What it does', 'Evidence (measured unless noted)', 'Source')
for i, (h, w) in enumerate(zip(cols, (34, 50, 60, 40))):
    c = pi.cell(row=1, column=i + 1, value=h)
    c.font, c.fill, c.border = BOLD, HEAD, BOX
    pi.column_dimensions[get_column_letter(i + 1)].width = w
evidence = [
    ('Radio transmit power -12 dBm (default +9)', 'Each 2.4 GHz burst corrupted ~1 ms of ADC readings on the '
     'breadboard', 'With someone on the mat, cells >40 mV off per frame: radio off 0; advertising ~31; '
     'connected at +9 dBm ~120. -12 dBm "helps a lot" (user check).', 'firmware/mat18x64/README.md (Bluetooth)'),
    ('Advertising paused while USB reads frames', 'No radio bursts during USB capture', 'Behaviour in firmware',
     'firmware/mat18x64/src/ble_link.cpp'),
    ('ADC input caps C22-C25 + antenna clearance on the PCB', 'Shunt radio pickup at the ADC pins',
     'Design change from the breadboard result above; PCB noise A/B not yet measured', 'pcb_18x64_jst/README.md'),
    ('Star point NT1, separate +3.3VA copper', 'Module and SD current never share the mat supply copper',
     'Layout rule', 'schematic notes'),
    ('SD card never written while streaming live', 'No SD current bursts during live capture',
     'Live USB 15.40 fps, 0 missed frames, with the card fitted (2026-11-29)', 'firmware/mat18x64/README.md (microSD)'),
    ('ADC hang recovery', 'Resets the SAR ADC at boot; conversions time out after 200 µs',
     '8 hard resets in a row booted clean after the fix (2026-11-25)', 'firmware/mat18x64/src/main.cpp'),
    ('Frame timing', 'Board-stamped frames + 1 Hz clock pings',
     'Per-frame timing accuracy ±3-5 ms in the best takes (median ±11 ms over 18 precise takes)',
     '05_Empirical_Data/dataset_inventory.csv'),
]
for i, row_ in enumerate(evidence):
    for j, v in enumerate(row_):
        c = pi.cell(row=2 + i, column=j + 1, value=v)
        c.font, c.border, c.alignment = BLACK, BOX, WRAP
    pi.row_dimensions[2 + i].height = 46

wb.save(OUT)
print('saved', OUT)
