"""Bounded document readers. Text is inert data, never a command or instruction."""
import io
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
from xml.etree import ElementTree as ET
import zipfile


MAX_BYTES = 4 << 20
MAX_TEXT = 512 << 10
MAX_ROWS = 4096
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
X = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
P = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def need(ok, error="invalid_document"):
    if not ok:
        raise ValueError(error)


def bounded(parts, *, empty=False):
    rows = []
    total = 0
    for location, text in parts:
        need(isinstance(text, str) and "\0" not in text)
        total += len(text.encode("utf8"))
        need(len(rows) < MAX_ROWS and total <= MAX_TEXT, "document_limit")
        if text.strip() or empty:
            rows.append((location, text))
    need(any(text.strip() for _, text in rows), "no_extractable_text")
    return rows


class Tree(ET.TreeBuilder):
    def __init__(self):
        super().__init__()
        self.count = self.depth = 0

    def doctype(self, *args):
        raise ValueError("doctype_denied")

    def start(self, tag, attrs):
        self.count += 1
        self.depth += 1
        need(self.count <= 80000 and self.depth <= 64, "xml_limit")
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)


def xml(archive, member, root):
    with archive.open(member) as stream:
        raw = stream.read((4 << 20) + 1)
    need(len(raw) <= 4 << 20, "xml_limit")
    node = ET.fromstring(raw, parser=ET.XMLParser(target=Tree()))
    need(node.tag == root)
    return node


def word(archive):
    doc = xml(archive, "word/document.xml", W + "document")
    body = doc.find(W + "body")
    need(body is not None)
    for number, para in enumerate(body.iter(W + "p"), 1):
        # Drawing text boxes may contain nested paragraphs. Avoid double counting.
        need(not para.findall(".//" + W + "p"), "nested_paragraph")
        controls = {W + "tab": "\t", W + "br": "\n", W + "cr": "\n"}
        yield f"paragraph:{number}", "".join((n.text or "") if n.tag == W + "t"
                                             else controls.get(n.tag, "") for n in para.iter())


def rich(node):
    need(node is not None)
    return "".join(t.text or "" for t in node.findall(X + "t") + node.findall(X + "r/" + X + "t"))


def excel(archive):
    book = xml(archive, "xl/workbook.xml", X + "workbook")
    rels = xml(archive, "xl/_rels/workbook.xml.rels", P + "Relationships")
    targets = {}
    for rel in rels.findall(P + "Relationship"):
        rid = rel.attrib["Id"]
        need(rid not in targets and rel.get("TargetMode", "Internal") == "Internal", "unsafe_relationship")
        targets[rid] = rel
    strings = []
    if "xl/sharedStrings.xml" in archive.namelist():
        strings = [rich(n) for n in xml(archive, "xl/sharedStrings.xml", X + "sst").findall(X + "si")]
    sheets = book.findall(X + "sheets/" + X + "sheet")
    need(0 < len(sheets) <= 64, "sheet_limit")
    names, files = set(), set()
    for sheet in sheets:
        name = sheet.attrib["name"]
        need(0 < len(name) <= 31 and name.isprintable() and "!" not in name and name.casefold() not in names)
        names.add(name.casefold())
        rel = targets[sheet.attrib[R + "id"]]
        target = rel.attrib["Target"].removeprefix("/xl/")
        need(rel.attrib["Type"].endswith("/worksheet") and target not in files
             and re.fullmatch(r"worksheets/[A-Za-z0-9_.-]+\.xml", target), "unsafe_relationship")
        files.add(target)
        page = xml(archive, "xl/" + target, X + "worksheet")
        cells = set()
        for cell in page.iter(X + "c"):
            addr = cell.attrib["r"]
            match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", addr)
            need(match and (len(match[1]) < 3 or match[1] <= "XFD")
                 and int(match[2]) <= 1048576 and addr not in cells)
            cells.add(addr)
            need(cell.find(X + "f") is None, "formula_denied")
            kind = cell.get("t", "n")
            value = cell.findtext(X + "v")
            if kind == "inlineStr":
                value = rich(cell.find(X + "is"))
            elif kind == "s":
                need(value and re.fullmatch("[0-9]{1,6}", value) and int(value) < len(strings))
                value = strings[int(value)]
            else:
                need(kind in ("n", "str", "b", "d"), "unsupported_cell")
            if value:
                yield f"sheet:{name}!{addr}", value


def office(data, suffix):
    # Limit central directory size before ZipFile allocates per-entry objects.
    end = data.rfind(b"PK\x05\x06")
    need(end >= 0 and len(data) == end + 22, "unsupported_zip")
    entries, size, offset = struct.unpack_from("<HII", data, end + 10)
    need(entries <= 512 and size <= 128 << 10 and size + offset == end, "archive_limit")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        need(len(names) == len(set(names)) == entries)
        need(sum(m.file_size for m in archive.infolist()) <= 16 << 20, "archive_limit")
        for m in archive.infolist():
            need(not m.flag_bits & 1 and m.compress_type in (0, 8)
                 and not m.filename.startswith("/") and ".." not in m.filename.split("/")
                 and "\\" not in m.filename and not m.filename.lower().endswith("vbaproject.bin"),
                 "unsafe_archive")
        return bounded(word(archive) if suffix == ".docx" else excel(archive))


def native_pdf(data):
    # Runs in a disposable macOS process. No viewer, actions or URL navigation.
    import ctypes as c
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (4, 5))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    c.CDLL("/System/Library/Frameworks/PDFKit.framework/PDFKit")
    objc = c.CDLL("/usr/lib/libobjc.A.dylib")
    ptr = c.c_void_p
    cls = c.CFUNCTYPE(ptr, c.c_char_p)(("objc_getClass", objc))
    selector = c.CFUNCTYPE(ptr, c.c_char_p)(("sel_registerName", objc))

    def send(obj, name, result=ptr, types=(), values=()):
        need(obj, "invalid_pdf")
        call = c.CFUNCTYPE(result, ptr, ptr, *types)(("objc_msgSend", objc))
        return call(obj, selector(name), *values)

    pool = send(cls(b"NSAutoreleasePool"), b"new")
    blob = send(cls(b"NSData"), b"dataWithBytes:length:", ptr, (c.c_char_p, c.c_size_t), (data, len(data)))
    pdf = send(send(cls(b"PDFDocument"), b"alloc"), b"initWithData:", ptr, (ptr,), (blob,))
    need(not send(pdf, b"isEncrypted", c.c_bool), "encrypted_pdf")
    count = send(pdf, b"pageCount", c.c_size_t)
    need(0 < count <= 100, "page_limit")
    for index in range(count):
        page = send(pdf, b"pageAtIndex:", ptr, (c.c_size_t,), (index,))
        string = send(page, b"string")
        if string:
            need(send(string, b"length", c.c_size_t) <= MAX_TEXT, "document_limit")
        text = send(string, b"UTF8String", c.c_char_p).decode("utf8") if string else ""
        yield f"page:{index + 1}", text
    send(pool, b"drain", None)


def parse(suffix, data):
    need(0 < len(data) <= MAX_BYTES, "file_limit")
    if suffix in (".md", ".markdown", ".txt"):
        return bounded((f"line:{i}", line.rstrip("\n")) for i, line in
                       enumerate(io.StringIO(data.decode("utf-8-sig"), newline=None), 1))
    if suffix in (".docx", ".xlsx"):
        try:
            return office(data, suffix)
        except (ET.ParseError, KeyError, zipfile.BadZipFile, UnicodeError):
            raise ValueError("invalid_office") from None
    need(suffix == ".pdf" and data.startswith(b"%PDF-"), "invalid_format")
    need(sys.platform == "darwin", "macos_required")
    try:
        with tempfile.TemporaryDirectory() as base:
            child = subprocess.run([sys.executable, "-I", "-B", "-S", os.path.abspath(__file__)],
                                   input=data, capture_output=True, timeout=8, cwd=base,
                                   env={"PATH": "/usr/bin:/bin", "HOME": base, "TMPDIR": base})
    except subprocess.TimeoutExpired:
        raise ValueError("pdf_timeout") from None
    need(child.returncode == 0, "pdf_unreadable")
    return bounded(json.loads(child.stdout), empty=True)


if __name__ == "__main__":
    try:
        raw = sys.stdin.buffer.read(MAX_BYTES + 1)
        need(raw.startswith(b"%PDF-") and len(raw) <= MAX_BYTES)
        print(json.dumps(bounded(native_pdf(raw), empty=True)))
    except Exception:
        sys.exit(1)
