"""Stream rows out of a large .xlsx without loading it (stdlib only).

An .xlsx is a zip: xl/sharedStrings.xml holds the text cells once each, and
xl/worksheets/sheetN.xml the rows. Both are parsed with iterparse and each
row is cleared after use, so memory stays near the size of the shared
strings (tens of MB for the DOL files), not the 500 MB sheet.
"""
import datetime as dt
import re
import zipfile
import xml.etree.ElementTree as ET

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_EPOCH = dt.date(1899, 12, 30)  # Excel's day 0 (it counts 1900 as a leap year)


def excel_date(v):
    """"46295" (Excel serial) or "2026-09-30..." -> "YYYY-MM-DD"; None if neither."""
    v = (v or "").strip()
    if re.fullmatch(r"\d+(\.\d+)?", v):
        return (_EPOCH + dt.timedelta(days=int(float(v)))).isoformat()
    m = re.match(r"(\d{4}-\d{2}-\d{2})", v)
    if m:
        return m.group(1)
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", v)
    if m:
        return dt.date(int(m.group(3)), int(m.group(1)), int(m.group(2))).isoformat()
    return None


def _col(ref):
    n = 0
    for ch in ref:
        if not ch.isalpha():
            break
        n = n * 26 + ord(ch.upper()) - 64
    return n - 1


def _text(el):
    return "".join(t.text or "" for t in el.iter(NS + "t"))


def _shared_strings(z):
    if "xl/sharedStrings.xml" not in z.namelist():
        return []
    out = []
    with z.open("xl/sharedStrings.xml") as f:
        for _, el in ET.iterparse(f):
            if el.tag == NS + "si":
                out.append(_text(el))
                el.clear()
    return out


def _first_sheet(z):
    names = sorted(n for n in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
    if not names:
        raise ValueError("no worksheet in workbook")
    return "xl/worksheets/sheet1.xml" if "xl/worksheets/sheet1.xml" in names else names[0]


def iter_rows(path, columns=None):
    """Yield the header row (a list), then each data row as {header: value}
    (only `columns`, if given). Values are strings; empty cells are ""."""
    with zipfile.ZipFile(path) as z:
        ss = _shared_strings(z)
        header = None
        with z.open(_first_sheet(z)) as f:
            ctx = ET.iterparse(f, events=("start", "end"))
            _, root = next(ctx)
            for ev, el in ctx:
                if ev != "end" or el.tag != NS + "row":
                    continue
                vals = {}
                for i, c in enumerate(el.iter(NS + "c")):
                    t, v = c.get("t"), c.find(NS + "v")
                    if t == "s" and v is not None:
                        val = ss[int(v.text)]
                    elif t == "inlineStr":
                        val = _text(c)
                    else:
                        val = v.text if v is not None and v.text is not None else ""
                    vals[_col(c.get("r")) if c.get("r") else i] = val
                el.clear()
                root.clear()  # drop the cleared rows the root still holds
                if header is None:
                    header = [vals.get(i, "").strip() for i in range(max(vals) + 1)] if vals else []
                    want = [(i, h) for i, h in enumerate(header) if h and (columns is None or h in columns)]
                    yield header
                    continue
                yield {h: vals.get(i, "") for i, h in want}
