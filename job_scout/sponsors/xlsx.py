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


def _letters(i):
    """0 -> "A", 25 -> "Z", 26 -> "AA" (the inverse of _col)."""
    out, i = "", i + 1
    while i:
        i, r = divmod(i - 1, 26)
        out = chr(65 + r) + out
    return out


def _raw_value(attrs, inner, ss):
    if b't="inlineStr"' in attrs:
        return "".join(t.decode() for t in re.findall(rb"<t[^>]*>([^<]*)</t>", inner))
    v = re.search(rb"<v>([^<]*)</v>", inner)
    if not v:
        return ""
    if b't="s"' in attrs:
        return ss[int(v.group(1))]
    return v.group(1).decode()


_ANY_CELL = re.compile(rb'<c r="([A-Z]+)\d+"([^>]*?)(?<!/)>(.*?)</c>', re.S)


def _shared_strings_upto(z, n):
    """The first n+1 shared strings (stops reading there)."""
    out = []
    if n < 0 or "xl/sharedStrings.xml" not in z.namelist():
        return out
    with z.open("xl/sharedStrings.xml") as f:
        for _, el in ET.iterparse(f):
            if el.tag == NS + "si":
                out.append(_text(el))
                el.clear()
                if len(out) > n:
                    break
    return out


def _fast_header(z, sheet):
    """The first row from the raw XML, reading only the shared strings it
    uses (headers come first there); None if the XML isn't in the usual form."""
    with z.open(sheet) as f:
        head = b""
        while b"</row>" not in head:
            block = f.read(1 << 16)
            if not block:
                return None
            head += block
    row = head[:head.index(b"</row>")]
    cells = [(_col(m.group(1).decode()), m.group(2), m.group(3)) for m in _ANY_CELL.finditer(row)]
    if not cells:
        return None
    idx = [int(v.group(1)) for _, a, inner in cells if b't="s"' in a
           for v in [re.search(rb"<v>([^<]*)</v>", inner)] if v]
    ss = _shared_strings_upto(z, max(idx, default=-1))
    vals = {c: _raw_value(a, inner, ss).strip() for c, a, inner in cells}
    return [vals.get(i, "") for i in range(max(vals) + 1)]


def scan_dates(path, column, chunk=1 << 22):
    """(header, latest date in `column` or None), read fast: a regex over the
    sheet XML for that column's cells instead of parsing every cell, so a
    500 MB DOL sheet takes seconds. Used to order files by the period they
    cover. The date is also None when the sheet XML isn't in the usual form
    (prefixed tags): the caller then reads the column the slow way."""
    with zipfile.ZipFile(path) as z:
        sheet = _first_sheet(z)
        header = _fast_header(z, sheet)
        if header is None:
            rows = iter_rows(path)
            header = next(rows)
            rows.close()
            return header, None
        if column not in header:
            return header, None
        cell = re.compile(rb'<c r="' + _letters(header.index(column)).encode() + rb'\d+"([^>]*?)(?<!/)>(.*?)</c>',
                          re.S)
        best, tail, ss = None, b"", None
        with z.open(sheet) as f:
            while True:
                block = f.read(chunk)
                buf = tail + block
                cut = buf.rfind(b"</row>")
                if block and cut < 0:
                    tail = buf
                    continue
                end = cut + len(b"</row>") if block else len(buf)
                for m in cell.finditer(buf, 0, end):
                    if b't="s"' in m.group(1) and ss is None:
                        ss = _shared_strings(z)  # dates stored as text: rare, load the strings only then
                    d = excel_date(_raw_value(m.group(1), m.group(2), ss or []))
                    if d and (best is None or d > best):
                        best = d
                tail = buf[end:]
                if not block:
                    break
    return header, best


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
