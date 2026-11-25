"""Reading a web page as plain text (for links the user shares and for research).

Only public web addresses are fetched: anything that resolves to a private, local or cloud-metadata
address is refused, so a link can't be used to poke at Zola's own server.
"""
import ipaddress
import re
import socket
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import requests

MAX_BYTES = 3 * 1024 * 1024
UA = "Mozilla/5.0 (compatible; ZolaAssistant/1.0; +personal assistant)"
SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "button", "iframe", "template", "aside"}
BLOCK = {"p", "div", "li", "tr", "br", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "blockquote", "pre", "table", "dd", "dt"}


class WebError(Exception):
    pass


def _public(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        raise WebError(f"Couldn't find the website '{host}'.")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return False
    return True


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip, self.title, self._in_title = [], 0, "", False

    def handle_starttag(self, tag, attrs):
        if tag in SKIP:
            self.skip += 1
        if tag == "title":
            self._in_title = True
        if tag in BLOCK:
            self.out.append("\n")
        if tag in ("h1", "h2", "h3"):
            self.out.append("## ")
        if tag == "li":
            self.out.append("- ")

    def handle_endtag(self, tag):
        if tag in SKIP and self.skip:
            self.skip -= 1
        if tag == "title":
            self._in_title = False
        if tag in BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.skip:
            self.out.append(data)


def html_to_text(html: str) -> tuple[str, str]:
    p = _Text()
    try:
        p.feed(html)
    except Exception:
        pass
    text = "".join(p.out)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    lines = [ln.strip() for ln in text.split("\n")]
    return p.title.strip(), "\n".join(ln for ln in lines if ln or True).strip()


def fetch(url: str, max_chars: int = 15000) -> tuple[str, str, str]:
    """(final url, title, text)."""
    url = (url or "").strip()
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    for _ in range(5):  # follow redirects by hand so each hop is checked
        host = urlparse(url).hostname or ""
        if not host or not _public(host):
            raise WebError("That address isn't a public website.")
        try:
            r = requests.get(url, headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5"},
                             timeout=20, allow_redirects=False, stream=True)
        except requests.RequestException as e:
            raise WebError(f"Couldn't open the page ({type(e).__name__}).")
        if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("Location"):
            url = urljoin(url, r.headers["Location"])
            continue
        break
    else:
        raise WebError("The page redirected too many times.")
    if r.status_code in (401, 403):
        raise WebError("That site doesn't let apps read it (it may need a login). Paste the text instead.")
    if r.status_code == 404:
        raise WebError("That page doesn't exist (404).")
    if r.status_code >= 400:
        raise WebError(f"The site answered {r.status_code}.")
    ctype = r.headers.get("Content-Type", "").lower()
    data = b""
    for part in r.iter_content(64 * 1024):
        data += part
        if len(data) > MAX_BYTES:
            break
    if "pdf" in ctype or url.lower().endswith(".pdf"):
        from zola_agent import _pdf_text

        text, title = _pdf_text(data), url.rsplit("/", 1)[-1]
    elif "html" in ctype or "xml" in ctype or not ctype:
        title, text = html_to_text(data.decode(r.encoding or "utf-8", "replace"))
    elif ctype.startswith("text/") or "json" in ctype:
        title, text = "", data.decode(r.encoding or "utf-8", "replace")
    else:
        raise WebError(f"That link is a file Zola can't read ({ctype.split(';')[0]}).")
    if len(text.strip()) < 200 and ("enable javascript" in text.lower() or len(text.strip()) < 40):
        raise WebError("That page only loads in a full browser (it needs JavaScript). Paste the text instead.")
    if len(text) > max_chars:
        text = text[:max_chars] + "\n...[page cut short]"
    return url, title, text
