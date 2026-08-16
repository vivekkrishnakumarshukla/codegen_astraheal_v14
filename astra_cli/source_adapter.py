from __future__ import annotations
import csv, io, shutil, subprocess, tempfile
from pathlib import Path
from openpyxl import Workbook


def _rows_to_xlsx(rows: list[list[object]]) -> bytes:
    wb = Workbook(); ws = wb.active
    for row in rows: ws.append(list(row))
    buf = io.BytesIO(); wb.save(buf); return buf.getvalue()


def adapt(path: str) -> tuple[bytes, str, dict]:
    p = Path(path).expanduser().resolve()
    if not p.exists(): raise FileNotFoundError(p)
    suffix = p.suffix.lower()
    raw = p.read_bytes()
    meta = {"original_path": str(p), "original_suffix": suffix, "converted": False}
    if suffix == '.csv':
        text = raw.decode('utf-8-sig', errors='replace')
        try:
            dialect = csv.Sniffer().sniff(text[:8192], delimiters=',;\t|')
        except Exception:
            dialect = csv.excel
        rows = list(csv.reader(io.StringIO(text), dialect))
        return _rows_to_xlsx(rows), p.stem + '.xlsx', {**meta, "converted": True, "conversion": "schema_free_csv_to_xlsx", "delimiter": getattr(dialect, 'delimiter', ',')}
    if suffix == '.xls':
        import xlrd
        book = xlrd.open_workbook(file_contents=raw)
        sheet = book.sheet_by_index(0)
        rows = [[sheet.cell_value(r, c) for c in range(sheet.ncols)] for r in range(sheet.nrows)]
        return _rows_to_xlsx(rows), p.stem + '.xlsx', {**meta, "converted": True, "conversion": "xls_to_xlsx_for_enterprise_table_parser"}
    if suffix == '.doc':
        # Preserve the existing antiword path. If it is not installed, try LibreOffice/soffice conversion to docx.
        if shutil.which('antiword'):
            return raw, p.name, meta
        soffice = shutil.which('soffice') or shutil.which('libreoffice')
        if soffice:
            with tempfile.TemporaryDirectory() as td:
                proc = subprocess.run([soffice, '--headless', '--convert-to', 'docx', '--outdir', td, str(p)], capture_output=True, text=True, timeout=120)
                converted = Path(td)/(p.stem+'.docx')
                if proc.returncode == 0 and converted.exists():
                    return converted.read_bytes(), converted.name, {**meta, "converted": True, "conversion": "doc_to_docx_via_libreoffice"}
        # Let the frozen extractor return its explicit antiword guidance.
    return raw, p.name, meta
