"""Write formula results into the cached-value slots of an openpyxl-written .xlsx, keeping the formulas.

    python cache_formula_values.py <file.xlsx>    (needs: pip install formulas)

openpyxl saves formulas without results, so previewers and pandas show those cells empty until Excel recalculates.
This computes them with the `formulas` library and stores each result next to its formula. Run it after
build_bom_xlsx.py and build_power_budget_xlsx.py.
"""
import re, sys, zipfile, shutil, formulas
path = sys.argv[1]
xl = formulas.ExcelModel().loads(path).finish()
sol = xl.calculate()
vals = {}
for k, v in sol.items():
    m = re.match(r"'\[[^\]]+\](.+)'!([A-Z]+\d+)$", k)
    if m and hasattr(v, 'value'):
        vals[(m.group(1).upper(), m.group(2))] = v.value[0, 0]
zin = zipfile.ZipFile(path)
names = {}
wbx = zin.read('xl/workbook.xml').decode()
rels = zin.read('xl/_rels/workbook.xml.rels').decode()
for name, rid in re.findall(r'<sheet name="([^"]+)" sheetId="\d+" (?:state="\w+" )?r:id="(rId\d+)"', wbx):
    target = re.search(rf'Id="{rid}"[^>]*Target="/?(?:xl/)?([^"]+)"', rels) or re.search(rf'Target="/?(?:xl/)?([^"]+)"[^>]*Id="{rid}"', rels)
    names['xl/' + target.group(1)] = name.upper()
tmp = path + '.tmp'
n = 0
with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as zout:
    for item in zin.infolist():
        data = zin.read(item.filename)
        if item.filename in names:
            sheet = names[item.filename]
            s = data.decode()
            def fix(m):
                global n
                attrs, ref, f = m.group(1), m.group(2), m.group(3)
                v = vals.get((sheet, ref))
                if v is None:
                    return m.group(0)
                n += 1
                attrs = re.sub(r'\s+t="\w+"', '', attrs)
                if isinstance(v, str) or str(v) == 'empty' or v == '':
                    sv = '' if str(v) == 'empty' else str(v)
                    return f'<c{attrs} t="str"><f>{f}</f><v>{sv}</v></c>'
                if isinstance(v, bool):
                    return f'<c{attrs} t="b"><f>{f}</f><v>{int(v)}</v></c>'
                return f'<c{attrs}><f>{f}</f><v>{repr(float(v))}</v></c>'
            s = re.sub(r'<c( r="([A-Z]+\d+)"[^>]*)><f>([^<]*)</f><v\s*/>(?:</v>)?</c>', fix, s)
            data = s.encode()
        zout.writestr(item, data)
shutil.move(tmp, path)
print('cached', n, 'formula results')
