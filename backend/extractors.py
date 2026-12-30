"""Per-source extractors with graceful fallbacks.

Every extractor returns an InspectResult. Heavy work (OCR, Whisper) is bounded
by page/time limits so jobs never hang the worker.
"""

import json
import os
import re
import subprocess
import urllib.parse
from dataclasses import dataclass, field

import httpx
import sys
from bs4 import BeautifulSoup

from .models import extract_urls, uid, normalize_url

HTTP_TIMEOUT = 15.0
UA = {"User-Agent": "AutoChecklist/1.0 (+local learning hub)"}
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")

# Safety limits for heavy jobs
PDF_MAX_PAGES = int(os.environ.get("PDF_MAX_PAGES", "15"))
PDF_TEXT_MIN_CHARS = 120          # below this → try OCR
VIDEO_MAX_SECONDS = int(os.environ.get("VIDEO_MAX_SECONDS", "600"))
FOLDER_MAX_FILES = 300
YTDLP_TIMEOUT = 60
WHISPER_TIMEOUT = 240


@dataclass
class InspectResult:
    ok: bool = False
    status: str = "ok"              # ok | partial | needs_context
    title: str = ""
    description: str = ""
    extra_text: str = ""            # readme, headings, transcript, OCR text…
    video_entries: list = field(default_factory=list)   # [(title,url)]
    outbound_links: list = field(default_factory=list)
    file_entries: list = field(default_factory=list)    # [(relpath, abs_path)]
    confidence: str = "low"         # high = real text/transcript, low = title/path only
    provider: str = ""              # channel / owner / site / author name
    error: str = ""


def _set_confidence(r: InspectResult, text: str, threshold=400):
    """high when we recovered substantive content, else low."""
    if text and len(text) >= threshold:
        r.confidence = "high"
    elif r.video_entries:
        r.confidence = "high"
    else:
        r.confidence = "low"


# ---------------------------------------------------------------------------
# GitHub
# ---------------------------------------------------------------------------
def _gh_headers():
    h = dict(UA)
    if GITHUB_TOKEN:
        h["Authorization"] = f"token {GITHUB_TOKEN}"
    return h

def inspect_github(url):
    r = InspectResult()
    m = re.search(r"github\.com/([^/]+)/([^/?#]+)", url)
    if not m:
        r.status = "needs_context"; return r
    owner, repo = m.group(1), re.sub(r"\.git$", "", m.group(2))
    api = f"https://api.github.com/repos/{owner}/{repo}"
    try:
        with httpx.Client(timeout=HTTP_TIMEOUT, headers=_gh_headers()) as c:
            meta = c.get(api)
            if meta.status_code != 200:
                r.status = "needs_context"; r.error = f"GitHub API {meta.status_code}"
                return r
            d = meta.json()
            r.title = d.get("full_name") or d.get("name") or url
            r.provider = (d.get("owner") or {}).get("login") or ""
            r.description = d.get("description") or ""
            r.extra_text = " ".join(d.get("topics") or []) + " " + (d.get("language") or "")
            # README summary
            try:
                rm = c.get(f"{api}/readme", headers={**_gh_headers(),
                                                    "Accept": "application/vnd.github.raw"})
                if rm.status_code == 200:
                    r.extra_text += "\n" + rm.text[:1500]
            except Exception:
                pass
            # key repo structure (top-level tree)
            try:
                tr = c.get(f"{api}/git/trees/{d.get('default_branch','main')}?recursive=0")
                if tr.status_code == 200:
                    tree = tr.json().get("tree", [])
                    names = [t.get("path", "") for t in tree[:40]]
                    r.extra_text += "\nStructure: " + ", ".join(names)
            except Exception:
                pass
            r.ok = True
    except Exception as e:
        r.status = "needs_context"; r.error = str(e)
    _set_confidence(r, r.extra_text + r.description)
    return r


# ---------------------------------------------------------------------------
# YouTube
# ---------------------------------------------------------------------------
def _ytdlp_json(url, extra=None):
    cmd = [sys.executable, "-m", "yt_dlp", "-J", "--flat-playlist",
           "--playlist-end", "60", "--no-warnings"] + (extra or []) + [url]
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          timeout=YTDLP_TIMEOUT)
    if proc.returncode == 0 and proc.stdout.strip():
        return json.loads(proc.stdout)
    return None

def _youtube_captions(url, workdir):
    """Download auto/manual subs via yt-dlp, return transcript sample."""
    out_tmpl = os.path.join(workdir, "subs")
    try:
        subprocess.run(
            [sys.executable, "-m", "yt_dlp", "--write-auto-subs",
             "--write-subs",
             "--sub-langs", "en.*,ar.*,en", "--sub-format", "vtt",
             "--skip-download", "-o", out_tmpl, url],
            capture_output=True, text=True, timeout=YTDLP_TIMEOUT)
    except Exception:
        return ""
    texts = []
    for fn in os.listdir(workdir):
        if fn.startswith("subs") and fn.endswith((".vtt", ".srt")):
            try:
                raw = open(os.path.join(workdir, fn), encoding="utf-8",
                           errors="ignore").read()
                # strip vtt/srt timestamps & tags
                lines = []
                for ln in raw.splitlines():
                    ln = ln.strip()
                    if not ln or ln.startswith(("WEBVTT", "Kind:", "Language:",
                                                "NOTE")) or "-->" in ln:
                        continue
                    ln = re.sub(r"<[^>]+>", "", ln)
                    if ln and not re.match(r"^\d+$", ln):
                        lines.append(ln)
                texts.append(" ".join(lines))
            except Exception:
                pass
    return " ".join(texts)[:9000]

def inspect_youtube(url):
    r = InspectResult()
    d = _ytdlp_json(url)
    if d:
        r.title = d.get("title") or ""
        r.description = (d.get("description") or "")[:800]
        r.provider = (d.get("channel") or d.get("uploader") or "")[:80]
        entries = d.get("entries") or []
        for e in entries[:60]:
            if isinstance(e, dict) and e.get("title"):
                eu = e.get("url") or e.get("id") or ""
                if eu and not eu.startswith("http"):
                    eu = "https://youtu.be/" + str(eu)
                r.video_entries.append((e["title"], eu))
        r.ok = True
        # captions only for single videos (cheap enough)
        if not entries and d.get("_type") != "playlist":
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                r.extra_text = _youtube_captions(url, td)
        _set_confidence(r, r.extra_text + r.description)
        return r
    # oEmbed fallback
    try:
        with httpx.Client(timeout=HTTP_TIMEOUT) as c:
            oe = c.get("https://www.youtube.com/oembed",
                       params={"url": url, "format": "json"})
            if oe.status_code == 200:
                d2 = oe.json()
                r.title = d2.get("title", "")
                r.provider = d2.get("author_name", "")[:80]
                r.description = d2.get("author_name", "")
                r.ok = True
                r.status = "partial"
                _set_confidence(r, r.description)
                return r
    except Exception:
        pass
    r.status = "needs_context"
    return r


# ---------------------------------------------------------------------------
# Articles / generic web
# ---------------------------------------------------------------------------
def inspect_article(url):
    r = InspectResult()
    try:
        with httpx.Client(timeout=HTTP_TIMEOUT, headers=UA,
                          follow_redirects=True) as c:
            resp = c.get(url)
            if resp.status_code != 200:
                r.status = "needs_context"
                r.error = f"HTTP {resp.status_code}"
                return r
            soup = BeautifulSoup(resp.text, "html.parser")
            for tag in soup(["script", "style", "nav", "footer", "header"]):
                tag.decompose()
            t = soup.find("title")
            r.title = t.get_text(strip=True) if t else ""
            md = soup.find("meta", attrs={"name": "description"}) or \
                 soup.find("meta", attrs={"property": "og:description"})
            if md and md.get("content"):
                r.description = md["content"].strip()
            sn = soup.find("meta", attrs={"property": "og:site_name"})
            if sn and sn.get("content"):
                r.provider = sn["content"].strip()[:80]
            headings = [h.get_text(" ", strip=True)
                        for h in soup.find_all(["h1", "h2"], limit=20)]
            paragraphs = [p.get_text(" ", strip=True)
                          for p in soup.find_all("p", limit=30)]
            r.extra_text = "\n".join(h for h in headings if h) + "\n" + \
                           " ".join(p for p in paragraphs if len(p) > 40)[:9000]
            host = urllib.parse.urlsplit(url).netloc.lower()
            seen = set()
            for a in soup.find_all("a", href=True):
                href = a["href"].strip()
                if not href.startswith("http"):
                    continue
                h = urllib.parse.urlsplit(href).netloc.lower()
                if h == host or h.endswith("." + host) or "google." in h or \
                   "facebook.com/sharer" in h:
                    continue
                if href not in seen:
                    seen.add(href)
                    r.outbound_links.append(href)
                if len(r.outbound_links) >= 15:
                    break
            r.ok = True
    except Exception as e:
        r.status = "needs_context"; r.error = str(e)
    _set_confidence(r, r.extra_text + r.description)
    return r


# ---------------------------------------------------------------------------
# Social / courses (mostly login-walled)
# ---------------------------------------------------------------------------
def inspect_social(url, platform):
    r = InspectResult()
    if platform == "Reddit":
        try:
            api_url = re.sub(r"reddit\.com", "www.reddit.com", url.split("?")[0])
            if not api_url.endswith(".json"):
                api_url += ".json"
            with httpx.Client(timeout=HTTP_TIMEOUT, headers=UA) as c:
                resp = c.get(api_url, params={"limit": "5"})
                if resp.status_code == 200:
                    data = resp.json()
                    post = data[0]["data"]["children"][0]["data"]
                    r.title = post.get("title", "")
                    r.provider = ("u/" + post["author"])[:80] \
                        if post.get("author") else ""
                    body = post.get("selftext", "") or ""
                    r.extra_text = body[:9000]
                    if post.get("url") and str(post["url"]).startswith("http"):
                        r.outbound_links.append(post["url"])
                    for m in re.finditer(r"https?://[^\s<>\"']+", body):
                        u = m.group(0).rstrip(".,)")
                        if "reddit.com" not in u and u not in r.outbound_links:
                            r.outbound_links.append(u)
                    r.ok = True
                    r.status = "partial"
                    _set_confidence(r, r.extra_text)
                    return r
        except Exception:
            pass
    r.status = "needs_context"
    return r


def inspect_remote(url, platform, rtype):
    if platform == "GitHub":
        return inspect_github(url)
    if platform == "YouTube":
        return inspect_youtube(url)
    if platform in ("LinkedIn", "Facebook", "Reddit", "TikTok", "Coursera", "Udemy"):
        return inspect_social(url, platform)
    return inspect_article(url)


# ---------------------------------------------------------------------------
# Local files: PDF (text → OCR fallback), video (subs → Whisper), text files
# ---------------------------------------------------------------------------
def _pdf_text(path):
    """Return (text_sample, page_count, used_ocr)."""
    text, pages, ocr_used = "", 0, False
    try:
        import fitz  # PyMuPDF
        doc = fitz.open(path)
        pages = doc.page_count
        limit = min(pages, PDF_MAX_PAGES)
        parts = []
        for i in range(limit):
            parts.append(doc[i].get_text())
        text = "\n".join(parts)[:9000]
        doc.close()
    except Exception:
        # fallback: pypdf
        try:
            from pypdf import PdfReader
            rd = PdfReader(path)
            pages = len(rd.pages)
            parts = [(p.extract_text() or "") for p in rd.pages[:PDF_MAX_PAGES]]
            text = "\n".join(parts)[:9000]
        except Exception:
            return "", 0, False
    if len(text.strip()) >= PDF_TEXT_MIN_CHARS:
        return text, pages, False
    # ---- OCR fallback ----
    ocr = _pdf_ocr(path)
    if ocr:
        return ocr, pages, True
    return text, pages, ocr_used


def _pdf_ocr(path):
    try:
        import fitz
        import pytesseract
        from PIL import Image
        import io
        doc = fitz.open(path)
        parts = []
        for i in range(min(doc.page_count, 5)):   # OCR is slow — cap pages
            pix = doc[i].get_pixmap(dpi=150)
            img = Image.open(io.BytesIO(pix.tobytes("png")))
            parts.append(pytesseract.image_to_string(img))
        doc.close()
        return "\n".join(parts)[:9000]
    except Exception:
        return ""


def _video_transcript(path):
    """Sibling .srt/.vtt first; local Whisper/ASR fallback."""
    base, _ = os.path.splitext(path)
    for ext in (".srt", ".vtt", ".ass"):
        cand = base + ext
        if os.path.exists(cand):
            try:
                raw = open(cand, encoding="utf-8", errors="ignore").read()
                lines = [re.sub(r"<[^>]+>", "", ln).strip()
                         for ln in raw.splitlines()]
                lines = [ln for ln in lines
                         if ln and not ln.startswith(("WEBVTT", "NOTE"))
                         and "-->" not in ln and not ln.isdigit()]
                return " ".join(lines)[:9000]
            except Exception:
                pass
    # Whisper fallback (optional dep)
    try:
        from faster_whisper import WhisperModel
        model = WhisperModel("base", device="cpu", compute_type="int8")
        segments, _ = model.transcribe(path, beam_size=1,
                                     clip_timestamps="0," + str(VIDEO_MAX_SECONDS))
        text = " ".join(s.text for s in segments)[:9000]
        return text
    except Exception:
        pass
    try:
        import whisper
        model = whisper.load_model("base")
        res = model.transcribe(path, fp16=False)
        return " ".join(seg.get("text", "") for seg in
                        res.get("segments", []))[:9000]
    except Exception:
        return ""


def inspect_local_file(path):
    """PDF / video / text file on the server's filesystem."""
    r = InspectResult()
    if not os.path.isfile(path):
        r.status = "needs_context"
        r.error = "file not found on server"
        return r
    r.title = os.path.basename(path)
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        text, pages, used_ocr = _pdf_text(path)
        r.extra_text = text
        r.description = f"{pages} pages" + (" (OCR)" if used_ocr else "")
        r.ok = True
        _set_confidence(r, text, threshold=200)
        return r
    if ext in (".mp4", ".mkv", ".avi", ".mov", ".webm"):
        text = _video_transcript(path)
        r.extra_text = text
        r.ok = True
        _set_confidence(r, text, threshold=100)
        return r
    if ext in (".md", ".txt"):
        try:
            r.extra_text = open(path, encoding="utf-8",
                                errors="ignore").read()[:9000]
            r.ok = True
            _set_confidence(r, r.extra_text)
        except Exception as e:
            r.status = "needs_context"; r.error = str(e)
        return r
    r.status = "needs_context"
    return r


def scan_folder(path):
    """Recursively find supported files → InspectResult with file_entries."""
    r = InspectResult()
    exts = {".pdf", ".md", ".txt", ".mp4", ".mkv", ".avi", ".mov", ".webm"}
    entries = []
    for root, _dirs, files in os.walk(path):
        for fn in files:
            if os.path.splitext(fn)[1].lower() in exts:
                full = os.path.join(root, fn)
                entries.append((os.path.relpath(full, path), full))
                if len(entries) >= FOLDER_MAX_FILES:
                    break
        if len(entries) >= FOLDER_MAX_FILES:
            break
    r.file_entries = entries
    r.ok = bool(entries)
    r.status = "ok" if entries else "needs_context"
    # sample text from first few small text files for tagging context
    sample = []
    for rel, full in entries[:8]:
        if os.path.splitext(full)[1].lower() in (".md", ".txt"):
            try:
                sample.append(open(full, encoding="utf-8",
                                   errors="ignore").read()[:800])
            except Exception:
                pass
        elif os.path.splitext(full)[1].lower() == ".pdf":
            try:
                text, _p, _o = _pdf_text(full)
                sample.append(text[:800])
            except Exception:
                pass
    r.extra_text = "\n".join(sample)[:4000]
    _set_confidence(r, r.extra_text)
    return r
