"""Netlist for the 18 x 64 mat PCB (source of truth).

    python3 design.py        # writes netlist.json

The circuit is the proven breadboard build (../breadboard_18x64) with the
devboard replaced by its parts (ESP32-S3 module, USB-C, 3.3 V LDO, buttons) and
the additions agreed for the PCB: microSD in 4-bit SDMMC mode, RV-3032-C7 RTC
with a CR1220 backup cell, on-board I2C pull-ups, a socket for the user's BME280
breakout and footprints for the user's two 47 uF capacitors.

JST variant: the mat rows and columns land on the user's existing JST-XH harness
(21 plugs, see jst_plugs) instead of the 2x9 / 2x32 sockets.

Every part number here is the one in bom_digikey.csv. GPIOs for rows, columns
and I2C are the breadboard's, so firmware/mat18x64 runs unchanged.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
SYMDIR = Path("/Applications/KiCad/KiCad.app/Contents/SharedSupport/symbols")
ROWS, COLS = 18, 64

PIN_RE = re.compile(r'\(pin (\w+) (\w+)\s*\(at [-\d.]+ [-\d.]+ \d+\)\s*\(length [\d.]+\).*?'
                    r'\(name "((?:[^"\\]|\\.)*)".*?\(number "([^"]*)"', re.S)

# Custom symbols live in pcb_18x64.kicad_sym (written by gen_schematic.py).
CUSTOM_PINS = {
    # RV-3032-C7 App. Manual rev 1.3, 2.2 PIN DESCRIPTION (differs from the RV-3028-C7)
    "pcb_18x64:RV-3032-C7": {"1": "VBACKUP", "2": "SDA", "3": "~{INT}", "4": "EVI",
                             "5": "VSS", "6": "VDD", "7": "CLKOUT", "8": "SCL"},
}


def lib_pins(lib_id: str) -> dict[str, str]:
    if lib_id in CUSTOM_PINS:
        return CUSTOM_PINS[lib_id]
    lib, name = lib_id.split(":")
    t = (SYMDIR / f"{lib}.kicad_sym").read_text()
    s = t.find(f'\n\t(symbol "{name}"\n')
    assert s >= 0, lib_id
    e = t.find('\n\t(symbol "', s + 5)
    blk = t[s:e]
    assert "(extends" not in blk, f"{lib_id} uses extends"
    return {m.group(4): m.group(3) for m in PIN_RE.finditer(blk)}


parts: dict[str, dict] = {}


def part(ref, lib_id, value, footprint, desc, nets, mpn="", dk="", in_bom=True):
    """nets: {pin number: net or None}. Every symbol pin must be listed."""
    pins = lib_pins(lib_id)
    missing = set(pins) - set(nets)
    extra = set(nets) - set(pins)
    assert not missing and not extra, (ref, sorted(missing), sorted(extra))
    parts[ref] = {
        "lib_id": lib_id, "value": value, "footprint": footprint, "description": desc,
        "mpn": mpn, "dk": dk, "in_bom": in_bom,
        "pins": {n: {"name": pins[n], "net": nets[n]} for n in pins},
    }


def two(ref, lib_id, value, footprint, desc, a, b, **kw):
    part(ref, lib_id, value, footprint, desc, {"1": a, "2": b}, **kw)


R0603 = "Resistor_SMD:R_0603_1608Metric"
C0603 = "Capacitor_SMD:C_0603_1608Metric"
C0805 = "Capacitor_SMD:C_0805_2012Metric"
C1206 = "Capacitor_SMD:C_1206_3216Metric"
RARR = "Resistor_SMD:R_Array_Convex_4x0603"


def res(ref, value, a, b, desc, mpn, dk):
    two(ref, "Device:R", value, R0603, desc, a, b, mpn=mpn, dk=dk)


def cap(ref, value, a, b, desc):
    fp, mpn, dk = {
        "100p": (C0603, "C0603C101J5GACTU", "399-C0603C101J5GACTUCT-ND"),   # C0G/NP0 50 V 5%
        "100n": (C0603, "C0603C104K5RACTU", "399-C0603C104K5RACTUCT-ND"),
        "1u": (C0603, "C1608X5R1E105K080AC", "445-5146-1-ND"),
        "10u": (C0805, "CC0805KRX5R7BB106", "311-3502-1-ND"),
        "47u": (C1206, "GRM31CR60J476ME19L", "490-3907-1-ND"),
    }[value]
    two(ref, "Device:C", value, fp, desc, a, b, mpn=mpn, dk=dk)


R10K = ("ERJ-3EKF1002V", "P10.0KHCT-ND")

# Mat harness: the user's existing JST-XH plugs (max 5 pins, sized to fit the breadboard).
# Rows (shift registers): 5,3 per 74HC595, then 2 -> 18.  Columns (muxes): 5,3,3,5 per mux -> 64.
ROW_PLUGS = [5, 3, 5, 3, 2]
COL_PLUGS = [5, 3, 3, 5] * 4
XH = "Connector_JST:JST_XH_B{n}B-XH-A_1x0{n}_P2.50mm_Vertical"


def jst_plugs(first_ref, prefix, sizes, what):
    """One vertical JST-XH header per plug. The harness is wired so that, looking at the plug's
    latch side with the wires up, the lowest line is on the LEFT, i.e. header pin 1 carries the
    plug's HIGHEST line: pin k of an n-pin plug starting after line `base` = line base + n + 1 - k."""
    num = int(first_ref[1:])
    base = 0
    for i, n in enumerate(sizes):
        lo, hi = base + 1, base + n
        nets = {str(k): f"{prefix}{base + n + 1 - k}" for k in range(1, n + 1)}
        part(f"J{num + i}", f"Connector_Generic:Conn_01x0{n}", f"{prefix}S {lo}-{hi}",
             XH.format(n=n), f"{what} {lo}-{hi}, JST-XH {n}-pin (user-supplied): pin 1 = {prefix.lower()} {hi}, "
             f"pin {n} = {prefix.lower()} {lo}", nets, mpn=f"B{n}B-XH-A", in_bom=False)
        base += n
    assert base == {"ROW": ROWS, "COL": COLS}[prefix], base

# ---------------------------------------------------------------- USB + power
usb = {n: None for n in lib_pins("Connector:USB_C_Receptacle_USB2.0_16P")}
usb.update({"A1": "GND", "A12": "GND", "B1": "GND", "B12": "GND", "SH": "GND",
            "A4": "VBUS", "A9": "VBUS", "B4": "VBUS", "B9": "VBUS",
            "A5": "USB_CC1", "B5": "USB_CC2", "A6": "USB_DP", "B6": "USB_DP",
            "A7": "USB_DN", "B7": "USB_DN"})
part("J1", "Connector:USB_C_Receptacle_USB2.0_16P", "USB-C",
     "Connector_USB:USB_C_Receptacle_GCT_USB4105-xx-A_16P_TopMnt_Horizontal",
     "USB-C receptacle, USB 2.0: power and programming", usb,
     mpn="USB4105-GF-A", dk="2073-USB4105-GF-ACT-ND")
res("R1", "5.1k", "USB_CC1", "GND", "CC1 pull-down: identifies a 5 V sink",
    "ERJ-3EKF5101V", "P5.10KHCT-ND")
res("R2", "5.1k", "USB_CC2", "GND", "CC2 pull-down", "ERJ-3EKF5101V", "P5.10KHCT-ND")
two("F1", "Device:Polyfuse", "500mA", "Fuse:Fuse_1206_3216Metric", "Resettable USB fuse, 0.5 A hold",
    "VBUS", "+5V", mpn="MF-NSMF050-2", dk="MF-NSMF050-2CT-ND")
part("U2", "Power_Protection:USBLC6-2P6", "USBLC6-2SC6Y", "Package_TO_SOT_SMD:SOT-23-6",
     "USB data-line ESD protection (SOT-23-6 USBLC6-2SC6Y; same pinout as the P6 symbol)",
     {"1": "USB_DP", "6": "USB_DP", "3": "USB_DN", "4": "USB_DN", "2": "GND", "5": "VBUS"},
     mpn="USBLC6-2SC6Y", dk="497-11882-1-ND")
part("U3", "Regulator_Linear:XC6220B331MR", "XC6220B331MR-G", "Package_TO_SOT_SMD:SOT-23-5",
     "3.3 V 1 A LDO: the single 3.3 V rail for everything",
     {"1": "+5V", "2": "GND", "3": "+5V", "4": None, "5": "+3V3"},
     mpn="XC6220B331MR-G", dk="893-1133-1-ND")
cap("C1", "10u", "+5V", "GND", "LDO input")
cap("C2", "10u", "+3V3", "GND", "LDO output")
cap("C3", "47u", "+3V3", "GND", "3.3 V bulk for Wi-Fi TX bursts (next to the module)")
# Star point: the row drivers and muxes get their own 3.3 V copper from the LDO
# output (net +3.3VA), so module current never flows in the mat's supply trace.
two("NT1", "Device:NetTie_2", "NetTie", "NetTie:NetTie-2_SMD_Pad0.5mm",
    "Star point at the LDO output: +3V3 (module, SD, RTC) / +3.3VA (595s, muxes)",
    "+3V3", "+3.3VA", in_bom=False)

# ---------------------------------------------------------------- ESP32-S3
mcu = {n: None for n in lib_pins("RF_Module:ESP32-S3-WROOM-1")}
mcu.update({
    "1": "GND", "40": "GND", "41": "GND", "2": "+3V3", "3": "EN",
    "4": "ADC_A", "5": "ADC_B", "6": "ADC_C", "7": "ADC_D",           # IO4-7, ADC1
    "8": "MUX_S0", "9": "MUX_S1", "10": "MUX_S2", "11": "MUX_S3",     # IO15-18
    "12": "ROW_SER", "17": "ROW_SRCLK", "18": "ROW_RCLK", "19": "ROW_OE_N",  # IO8-11
    "20": "I2C_SCL", "21": "I2C_SDA",                                 # IO12, IO13
    "13": "USB_DN", "14": "USB_DP",                                   # IO19, IO20
    "22": "RTC_INT",                                                  # IO14
    "25": "LED",                                                      # IO48
    "27": "BOOT",                                                     # IO0
    "31": "SD_CMD", "32": "SD_CLK", "33": "SD_D0", "34": "SD_D1",     # IO38-41
    "35": "SD_D2", "38": "SD_D3", "39": "SD_CD",                      # IO42, IO2, IO1
    "36": "UART_RX", "37": "UART_TX",
})
part("U1", "RF_Module:ESP32-S3-WROOM-1", "ESP32-S3-WROOM-1-N16R2", "RF_Module:ESP32-S3-WROOM-1",
     "ESP32-S3 module, 16 MB flash, 2 MB quad PSRAM, PCB antenna", mcu,
     mpn="ESP32-S3-WROOM-1-N16R2", dk="5407-ESP32-S3-WROOM-1-N16R2CT-ND")
cap("C4", "10u", "+3V3", "GND", "Module 3V3 pin")
cap("C5", "100n", "+3V3", "GND", "Module 3V3 pin")
res("R3", "10k", "+3V3", "EN", "EN pull-up (with C6: power-on reset delay)", *R10K)
cap("C6", "1u", "EN", "GND", "EN delay")
# ADC input bypass, one per ADC pin, right at the module pad: on the breadboard each 2.4 GHz
# transmit burst corrupted ~1 ms of readings (~130 mV on 100-400 mV), and Espressif recommends a
# capacitor at the ADC pad. Source = the 4.7k column pulldown through the mux, so 100 pF C0G gives
# tau ~0.5 us, settled well inside the firmware's 20 us mux settle.
for ref, net, io in (("C22", "ADC_A", 4), ("C23", "ADC_B", 5), ("C24", "ADC_C", 6), ("C25", "ADC_D", 7)):
    cap(ref, "100p", net, "GND",
        f"{net} bypass at U1 IO{io} against 2.4 GHz radio pickup; 100 pF C0G (tau 0.5 us with the 4.7k "
        f"column source). Value can be changed: up to ~1 nF works but needs a longer mux settle in "
        f"firmware (~50 us at 1 nF; it waits 20 us now)")
two("SW1", "Switch:SW_Push", "RESET", "Button_Switch_SMD:SW_SPST_TL3342", "Reset (EN to GND)",
    "EN", "GND", mpn="TL3342F160QG", dk="EG2531CT-ND")
two("SW2", "Switch:SW_Push", "BOOT", "Button_Switch_SMD:SW_SPST_TL3342",
    "Boot (IO0 to GND); hold while pressing RESET for the ROM loader", "BOOT", "GND",
    mpn="TL3342F160QG", dk="EG2531CT-ND")
res("R4", "1k", "LED", "LED_A", "Status LED current limit (~1 mA)", "ERJ-3EKF1001V", "P1.00KHCT-ND")
two("D1", "Device:LED", "green", "LED_SMD:LED_0603_1608Metric",
    "Status LED; blinks while logging offline", "GND", "LED_A",
    mpn="LTST-C191KGKT", dk="160-1446-1-ND")
for ref, net in (("TP1", "UART_TX"), ("TP2", "UART_RX"), ("TP3", "GND"), ("TP4", "+3V3")):
    part(ref, "Connector:TestPoint", net, "TestPoint:TestPoint_Pad_D1.5mm",
         f"Test pad: {net}", {"1": net}, in_bom=False)

# ---------------------------------------------------------------- I2C: RTC + BME280
res("R5", "4.7k", "+3V3", "I2C_SCL", "I2C pull-up (bus works with the BME280 unplugged)",
    "ERJ-3EKF4701V", "P4.70KHCT-ND")
res("R6", "4.7k", "+3V3", "I2C_SDA", "I2C pull-up", "ERJ-3EKF4701V", "P4.70KHCT-ND")
part("U11", "pcb_18x64:RV-3032-C7", "RV-3032-C7",
     "Package_SON:MicroCrystal_C7_SON-8_1.5x3.2mm_P0.9mm",
     "RTC, I2C 0x51, temperature compensated, automatic backup switchover",
     {"1": "VBAT", "2": "I2C_SDA", "3": "RTC_INT", "4": "RTC_EVI", "5": "GND", "6": "+3V3",
      "7": None, "8": "I2C_SCL"},
     mpn="RV-3032-C7-32.768KHZ-2.5PPM-TA-QC", dk="2195-RV-3032-C7-32.768KHZ-2.5PPM-TA-QCCT-ND")
res("R14", "10k", "RTC_EVI", "GND", "EVI must not float (App. Manual 8.1)", *R10K)
cap("C9", "100n", "+3V3", "GND", "RTC VDD")
cap("C10", "100n", "VBAT", "GND", "RTC VBACKUP (App. Manual 8.2)")
two("BT1", "Device:Battery_Cell", "CR1220", "Battery:BatteryHolder_Keystone_3000_1x12mm",
    "RTC backup cell in a Keystone 3000 holder (cell: Panasonic CR1220, P033-ND)",
    "VBAT", "GND", mpn="3000", dk="36-3000-ND")
part("J5", "Connector_Generic:Conn_01x04", "BME280", "Connector_PinSocket_2.54mm:PinSocket_1x04_P2.54mm_Vertical",
     "Socket for the user's BME280 breakout (VIN GND SCL SDA)",
     {"1": "+3V3", "2": "GND", "3": "I2C_SCL", "4": "I2C_SDA"},
     mpn="PPPC041LFBN-RC", dk="S7037-ND")

# ---------------------------------------------------------------- microSD (SDMMC 4-bit)
part("J2", "Connector:Micro_SD_Card_Det2", "microSD", "Connector_Card:microSD_HC_Hirose_DM3AT-SF-PEJM5",
     "microSD socket, 4-bit SDMMC; DET_B to GND when a card is in",
     {"1": "SD_D2", "2": "SD_D3", "3": "SD_CMD", "4": "+3V3", "5": "SD_CLK", "6": "GND",
      "7": "SD_D0", "8": "SD_D1", "9": "SD_CD", "10": "GND", "SH": "GND"},
     mpn="DM3AT-SF-PEJM5", dk="HR1964CT-ND")
for ref, net in zip(("R8", "R9", "R10", "R11", "R12", "R13"),
                    ("SD_CMD", "SD_D0", "SD_D1", "SD_D2", "SD_D3", "SD_CD")):
    res(ref, "10k", "+3V3", net, f"{net} pull-up", *R10K)
cap("C7", "10u", "+3V3", "GND", "microSD VDD")
cap("C8", "100n", "+3V3", "GND", "microSD VDD")

# ---------------------------------------------------------------- rows: 3x 74HC595
SR = ["U4", "U5", "U6"]
ser_in = ["ROW_SER", "SR_CHAIN1", "SR_CHAIN2"]
ser_out = ["SR_CHAIN1", "SR_CHAIN2", None]
OUT_PINS = ["15", "1", "2", "3", "4", "5", "6", "7"]  # QA..QH
for i, ref in enumerate(SR):
    nets = {"8": "GND", "16": "+3.3VA", "10": "+3.3VA", "11": "ROW_SRCLK", "12": "ROW_RCLK",
            "13": "ROW_OE_N", "14": ser_in[i], "9": ser_out[i]}
    for bit, pin in enumerate(OUT_PINS):
        r = i * 8 + bit + 1
        nets[pin] = f"DRV{r}" if r <= ROWS else None
    part(ref, "74xx:74HC595", "SN74HC595DR", "Package_SO:SOIC-16_3.9x9.9mm_P1.27mm",
         "Row driver: 8-bit shift register, one row high at a time", nets,
         mpn="SN74HC595DR", dk="296-14857-1-ND")
    cap(f"C{11 + i}", "100n", "+3.3VA", "GND", f"{ref} VCC")
res("R7", "10k", "ROW_OE_N", "+3V3", "Pulls ~OE high so rows stay off while the ESP32 boots", *R10K)
cap("C18", "1u", "+3.3VA", "GND", "Row-driver block")
two("C20", "Device:C_Polarized", "47u", "Capacitor_THT:CP_Radial_D6.3mm_P2.50mm",
    "User-supplied 47 uF at the row-driver end (not in the BOM)", "+3.3VA", "GND", in_bom=False)
# 220R row resistors, 4 per array: pins 1-4 = DRV side, 8-5 = ROW side
for k in range(5):
    nets = {}
    for j in range(4):
        r = k * 4 + j + 1
        a, b = str(1 + j), str(8 - j)
        nets[a], nets[b] = (f"DRV{r}", f"ROW{r}") if r <= ROWS else (None, None)
    part(f"RN{k + 1}", "Device:R_Pack04", "220", RARR, "Row series resistors, 4x 220R", nets,
         mpn="YC164-JR-07220RL", dk="YC164J-220CT-ND")
jst_plugs("J11", "ROW", ROW_PLUGS, "Mat rows")

# ---------------------------------------------------------------- columns: 4x CD74HC4067
MUX = ["U7", "U8", "U9", "U10"]
for m, ref in enumerate(MUX):
    nets = {"1": f"ADC_{'ABCD'[m]}", "10": "MUX_S0", "11": "MUX_S1", "14": "MUX_S2",
            "13": "MUX_S3", "12": "GND", "15": "GND", "24": "+3.3VA"}
    for ch in range(16):
        num = 9 - ch if ch < 8 else 31 - ch   # I0 = pin 9 ... I7 = pin 2, I8 = pin 23 ... I15 = pin 16
        nets[str(num)] = f"COL{m * 16 + ch + 1}"
    part(ref, "74xx:CD74HC4067SM", "CD74HC4067SM96", "Package_SO:SSOP-24_5.3x8.2mm_P0.65mm",
         f"Column mux {'ABCD'[m]}: COL{m * 16 + 1}-{m * 16 + 16} to ADC_{'ABCD'[m]}", nets,
         mpn="CD74HC4067SM96", dk="296-9226-1-ND")
    cap(f"C{14 + m}", "100n", "+3.3VA", "GND", f"{ref} VCC")
cap("C19", "1u", "+3.3VA", "GND", "Column-mux block")
two("C21", "Device:C_Polarized", "47u", "Capacitor_THT:CP_Radial_D6.3mm_P2.50mm",
    "User-supplied 47 uF at the mux end (not in the BOM)", "+3.3VA", "GND", in_bom=False)
# 4.7k pulldowns, 4 per array: pins 1-4 = COL, 5-8 = GND
for k in range(16):
    nets = {}
    for j in range(4):
        nets[str(1 + j)] = f"COL{k * 4 + j + 1}"
        nets[str(8 - j)] = "GND"
    part(f"RN{6 + k}", "Device:R_Pack04", "4.7k", RARR, "Column pulldowns, 4x 4.7k 1%", nets,
         mpn="CAT16-4701F4LF", dk="CAT16-4701F4LFCT-ND")
jst_plugs("J21", "COL", COL_PLUGS, "Mat columns")

# ---------------------------------------------------------------- mechanical
for k in range(1, 5):
    part(f"H{k}", "Mechanical:MountingHole", "M3", "MountingHole:MountingHole_3.2mm_M3",
         "M3 mounting hole", {}, in_bom=False)

# ---------------------------------------------------------------- checks
if __name__ == "__main__":
    from collections import Counter
    nets = Counter(p["net"] for pr in parts.values() for p in pr["pins"].values() if p["net"])
    single = [n for n, c in nets.items() if c == 1]
    assert not single, f"nets with one pin: {single}"
    bom = Counter((p["mpn"], p["dk"]) for p in parts.values() if p["in_bom"])
    # array/part counts against bom_digikey.csv
    import csv
    want = {r["DigiKey Part Number"]: int(r["Quantity"])
            for r in csv.DictReader(open(HERE / "bom_digikey.csv"))}
    have = Counter()
    for (mpn, dk), n in bom.items():
        have[dk] += n
    have["P033-ND"] = 1   # the CR1220 cell sits in BT1's holder
    for dk, q in sorted(want.items()):
        if have.get(dk, 0) > q:
            raise SystemExit(f"design uses {have[dk]} of {dk}, BOM has {q}")
        if have.get(dk, 0) < q:
            print(f"note: BOM has {q} of {dk}, design uses {have.get(dk, 0)} (spares)")
    extra = set(have) - set(want)
    assert not extra, f"parts not in the BOM: {extra}"
    (HERE / "netlist.json").write_text(json.dumps(parts, indent=1) + "\n")
    print(f"parts={len(parts)} nets={len(nets)} bom lines={len(have)}")
