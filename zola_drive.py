"""Finding, reading and downloading Google Drive files.

Accepts what people actually give Zola: a link, an ID or words from the file name. Works with
shared drives and shortcuts, and reads Google Docs/Sheets/Slides, PDF, Word, Excel, PowerPoint,
text files and images (read with the vision model).
"""
import gc
import io
import os
import tempfile
import threading
import re
import zipfile
from xml.etree import ElementTree as ET

ALL = {"supportsAllDrives": True}
_URL_ID = re.compile(r"/d/(?!e/)([A-Za-z0-9_-]{20,})|[?&]id=([A-Za-z0-9_-]{20,})")
_ID = re.compile(r"^[A-Za-z0-9_-]{20,}$")
EXPORT_TEXT = {
    "application/vnd.google-apps.document": "text/plain",
    "application/vnd.google-apps.spreadsheet": "text/csv",
    "application/vnd.google-apps.presentation": "text/plain",
}
EXPORT_FILE = {  # what a Google file becomes when attached to an email
    "application/vnd.google-apps.document": ("application/pdf", ".pdf"),
    "application/vnd.google-apps.spreadsheet": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
    "application/vnd.google-apps.presentation": ("application/pdf", ".pdf"),
    "application/vnd.google-apps.drawing": ("application/pdf", ".pdf"),
}
FIELDS = "id, name, mimeType, size, webViewLink, shortcutDetails"


class DriveError(Exception):
    """A problem worth telling the user in plain words."""


def find(services, ref: str) -> dict:
    """The file's metadata, from a link, an ID or words from its name."""
    ref = (ref or "").strip().strip("'\"")
    if not ref:
        raise DriveError("Say which file (its name or link).")
    m = _URL_ID.search(ref)
    fid = (m.group(1) or m.group(2)) if m else (ref if _ID.match(ref) else "")
    meta = None
    if fid:
        try:
            meta = services.drive.files().get(fileId=fid, fields=FIELDS, **ALL).execute()
        except Exception as e:
            if "404" not in str(e) and "notFound" not in str(e):
                raise
            if ref == fid:
                raise DriveError("Drive can't find that file. If someone shared it with you, open the link once in Drive, then try again.")
    if meta is None:
        safe = ref.replace("\\", "\\\\").replace("'", "\\'")
        res = services.drive.files().list(
            q=f"name contains '{safe}' and trashed = false and mimeType != 'application/vnd.google-apps.folder'",
            orderBy="modifiedTime desc", pageSize=5, fields=f"files({FIELDS})",
            includeItemsFromAllDrives=True, corpora="allDrives", **ALL,
        ).execute()
        files = res.get("files", [])
        if not files:
            raise DriveError(f"No file called '{ref}' in Drive. Try other words from its name, or paste its link.")
        meta = files[0]
    if meta.get("mimeType") == "application/vnd.google-apps.shortcut":
        target = (meta.get("shortcutDetails") or {}).get("targetId")
        if not target:
            raise DriveError("That's a shortcut to a file Zola can't open.")
        meta = services.drive.files().get(fileId=target, fields=FIELDS, **ALL).execute()
    return meta


FOLDER = "application/vnd.google-apps.folder"


def find_folder(services, ref: str) -> dict | None:
    """A folder from its link, ID or exact name (newest if several). None if there isn't one."""
    ref = (ref or "").strip().strip("'\"")
    if not ref:
        return None
    m = re.search(r"/folders/([A-Za-z0-9_-]{20,})", ref) or _URL_ID.search(ref)
    fid = next((g for g in m.groups() if g), "") if m else (ref if _ID.match(ref) else "")
    if fid:
        try:
            meta = services.drive.files().get(fileId=fid, fields="id, name, mimeType, webViewLink", **ALL).execute()
            if meta.get("mimeType") == FOLDER:
                return meta
        except Exception:
            pass
    safe = ref.replace("\\", "\\\\").replace("'", "\\'")
    res = services.drive.files().list(q=f"name = '{safe}' and mimeType = '{FOLDER}' and trashed = false", orderBy="modifiedTime desc",
                                      pageSize=1, fields="files(id, name, webViewLink)", includeItemsFromAllDrives=True,
                                      corpora="allDrives", **ALL).execute()
    files = res.get("files", [])
    return files[0] if files else None


# Reading files is the heaviest thing Zola does. On a 512 MB server, a few big PDFs at once can run it out
# of memory (Render then restarts it). So: at most HEAVY_AT_ONCE files are downloaded and read at the same
# time, they go to a temporary file on disk (not memory), and the memory is handed back straight after.
HEAVY_AT_ONCE = max(1, int(os.getenv("ZOLA_HEAVY_AT_ONCE", "2")))
_HEAVY = threading.BoundedSemaphore(HEAVY_AT_ONCE)
_SOLO = threading.Lock()
SOFT_LIMIT_MB = int(os.getenv("ZOLA_MEMORY_SOFT_MB", "380"))  # above this, read one file at a time
CHUNK = 4 * 1024 * 1024


class _Gate:
    """Hold a reading slot; when memory is already high, also wait for any other read to finish first."""

    def __enter__(self):
        _HEAVY.acquire()
        from zola_storage import memory_mb

        now, _ = memory_mb()
        self.solo = bool(now and now > SOFT_LIMIT_MB)
        if self.solo:
            gc.collect()
            print(f"[Drive] memory at {now} MB: reading files one at a time")
            _SOLO.acquire()
        return self

    def __exit__(self, *exc):
        if self.solo:
            _SOLO.release()
        _HEAVY.release()


def _download_file(services, fid: str, suffix: str = "") -> str:
    """Download a Drive file to a temporary file, a chunk at a time. Returns its path (delete it after)."""
    from googleapiclient.http import MediaIoBaseDownload

    fd, path = tempfile.mkstemp(prefix="zola-", suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as fh:
            dl = MediaIoBaseDownload(fh, services.drive.files().get_media(fileId=fid, **ALL), chunksize=CHUNK)
            done = False
            while not done:
                _, done = dl.next_chunk()
        return path
    except Exception:
        _remove(path)
        raise


def _remove(path: str):
    try:
        os.remove(path)
    except OSError:
        pass


def _download(services, fid: str) -> bytes:
    path = _download_file(services, fid)
    try:
        with open(path, "rb") as fh:
            return fh.read()
    finally:
        _remove(path)


def _export(services, fid: str, mime: str) -> bytes:
    try:
        return services.drive.files().export(fileId=fid, mimeType=mime).execute()
    except Exception as e:
        if "exportSizeLimitExceeded" in str(e) or "too large to be exported" in str(e):
            raise DriveError("Google won't export a file that big (over 10 MB). Open it in Drive, or split it.")
        raise


def _xml_text(data: bytes, tag_suffix: str) -> list[str]:
    root = ET.fromstring(data)
    return [el.text or "" for el in root.iter() if el.tag.endswith(tag_suffix)]


def xlsx_text(data, max_rows: int = 300) -> str:
    """Every sheet of an Excel file as rows of cells (no extra libraries). data: bytes or a file path."""
    z = zipfile.ZipFile(data if isinstance(data, str) else io.BytesIO(data))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        root = ET.fromstring(z.read("xl/sharedStrings.xml"))
        for si in root:
            shared.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t")))
    names = []
    if "xl/workbook.xml" in z.namelist():
        names = [s.get("name") for s in ET.fromstring(z.read("xl/workbook.xml")).iter() if s.tag.endswith("}sheet")]
    sheets = sorted(n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
    sheets.sort(key=lambda n: int(re.search(r"(\d+)", n.rsplit("/", 1)[1]).group(1)))
    out = []
    for i, path in enumerate(sheets):
        rows = []
        for row in ET.fromstring(z.read(path)).iter():
            if not row.tag.endswith("}row"):
                continue
            cells = []
            for c in row:
                if not c.tag.endswith("}c"):
                    continue
                v = next((x.text for x in c if x.tag.endswith("}v")), None)
                if c.get("t") == "s" and v is not None:
                    v = shared[int(v)] if int(v) < len(shared) else v
                elif c.get("t") == "inlineStr":
                    v = "".join(t.text or "" for t in c.iter() if t.tag.endswith("}t"))
                cells.append(v or "")
            if any(cells):
                rows.append(" | ".join(cells))
            if len(rows) >= max_rows:
                rows.append("...more rows not shown")
                break
        title = names[i] if i < len(names) else f"Sheet {i + 1}"
        out.append(f"## {title}\n" + ("\n".join(rows) or "(empty)"))
    return "\n\n".join(out)


def pptx_text(data) -> str:
    z = zipfile.ZipFile(data if isinstance(data, str) else io.BytesIO(data))
    slides = [n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)]
    slides.sort(key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
    out = []
    for i, path in enumerate(slides, 1):
        words = [t for t in _xml_text(z.read(path), "}t") if t.strip()]
        out.append(f"Slide {i}: " + " ".join(words))
    return "\n".join(out)


def read(services, ref: str, describe_image=None, pdf_text=None, docx_text=None) -> tuple[dict, str]:
    """(metadata, text) for a Drive file."""
    meta = find(services, ref)
    fid, mime, name = meta["id"], meta.get("mimeType", ""), meta.get("name", "file")
    if mime in EXPORT_TEXT:
        text = _export(services, fid, EXPORT_TEXT[mime]).decode("utf-8", "replace")
        if mime.endswith("spreadsheet"):
            text = "(First tab only. Use read_sheet to see other tabs.)\n" + text
        return meta, text
    if mime == "application/vnd.google-apps.folder":
        raise DriveError(f"'{name}' is a folder. Search inside it, or name a file.")
    if mime.startswith("application/vnd.google-apps"):
        raise DriveError(f"Zola can't read this kind of Google file ({mime.rsplit('.', 1)[-1]}).")
    size = int(meta.get("size") or 0)
    lower = name.lower()
    # decide before downloading anything, so nothing is fetched just to be refused
    if mime.startswith(("video/", "audio/")) or lower.endswith((".mp4", ".mov", ".avi", ".mkv", ".webm", ".mp3", ".m4a", ".wav")):
        raise DriveError(f"'{name}' is a {'video' if mime.startswith('video/') or lower.endswith(('.mp4', '.mov', '.avi', '.mkv', '.webm')) else 'sound'} "
                         "file; Zola doesn't read those (it can still move, share or attach them).")
    if size > 25 * 1024 * 1024:
        raise DriveError(f"'{name}' is {size // (1024 * 1024)} MB, too big to read here.")
    if mime.startswith("image/") and size > 4 * 1024 * 1024:
        raise DriveError(f"'{name}' is a large image (over 4 MB); Zola can only look at smaller ones.")
    if lower.endswith((".doc", ".xls", ".ppt")):
        raise DriveError(f"'{name}' is an old Office format. Open it in Drive and choose File > Save as Google Docs/Sheets/Slides, then ask again.")
    is_pdf = mime == "application/pdf" or lower.endswith(".pdf")
    is_docx = lower.endswith(".docx") or mime.endswith("wordprocessingml.document")
    is_xlsx = lower.endswith((".xlsx", ".xlsm")) or mime.endswith("spreadsheetml.sheet")
    is_pptx = lower.endswith(".pptx") or mime.endswith("presentationml.presentation")
    is_text = mime.startswith("text/") or mime in ("application/json", "application/xml") or lower.endswith((".csv", ".md", ".txt", ".json"))
    if not (is_pdf or is_docx or is_xlsx or is_pptx or is_text or mime.startswith("image/")):
        raise DriveError(f"Zola can't read '{name}' ({mime}). It can still attach it to an email or share it.")
    with _Gate():
        path = _download_file(services, fid)
        try:
            if is_pdf:
                text = pdf_text(path) if pdf_text else ""
                return meta, text or "(This PDF has no selectable text - it's probably a scan or photo. Send a screenshot of the page and Zola can read it.)"
            if is_docx:
                return meta, docx_text(path)
            if is_xlsx:
                return meta, xlsx_text(path)
            if is_pptx:
                return meta, pptx_text(path)
            with open(path, "rb") as fh:
                data = fh.read()
            if mime.startswith("image/"):
                import base64

                return meta, "Image:\n" + (describe_image(base64.b64encode(data).decode(), mime, "Read any text exactly.") if describe_image else "")
            return meta, data.decode("utf-8", "replace")
        finally:
            _remove(path)
            gc.collect()  # hand the memory back now, not whenever Python gets round to it


def file_for_email(services, ref: str) -> tuple[str, str, bytes]:
    """(filename, mime, bytes) ready to attach. Google files become PDF (or Excel for Sheets)."""
    meta = find(services, ref)
    fid, mime, name = meta["id"], meta.get("mimeType", ""), meta.get("name", "file")
    if mime in EXPORT_FILE:
        out_mime, ext = EXPORT_FILE[mime]
        return (name if name.lower().endswith(ext) else name + ext), out_mime, _export(services, fid, out_mime)
    if mime.startswith("application/vnd.google-apps"):
        raise DriveError(f"'{name}' can't be attached ({mime.rsplit('.', 1)[-1]}). Share its link instead.")
    if int(meta.get("size") or 0) > 20 * 1024 * 1024:
        raise DriveError(f"'{name}' is over 20 MB, too big for an email attachment. Share its link instead.")
    return name, mime or "application/octet-stream", _download(services, fid)
