"""TargetRouter: turn one raw user input (path, URL, DOI, arXiv id or pasted text) into a Target.

Routing looks at magic bytes for local files, so a renamed file is still routed by content.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
import zipfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlsplit

from hulansiao.core.errors import InputError, UnsupportedTargetError
from hulansiao.core.models import TargetKind, valid_unicode


class LocatorKind(StrEnum):
    LOCAL_FILE = "local_file"
    LOCAL_DIR = "local_dir"
    URL = "url"
    DOI = "doi"
    ARXIV = "arxiv"
    INLINE_TEXT = "inline_text"


@dataclass(frozen=True)
class Target:
    raw: str
    kind: TargetKind
    locator: LocatorKind
    display_name: str
    path: Path | None = None
    url: str | None = None
    identifier: str | None = None
    text: str | None = None
    media_type: str | None = None

    def __post_init__(self) -> None:
        # A file name that is not UTF-8 reaches Python with lone surrogates (surrogateescape);
        # `path` keeps them so the file opens, the name shown in progress and reports does not.
        object.__setattr__(self, "display_name", valid_unicode(self.display_name))

    @property
    def is_pdf(self) -> bool:
        """PDF files and direct links need content-based routing in the audit worker.

        Their initial PAPER kind is provisional. DOI and arXiv inputs have their own
        scholarly routing, including arXiv's direct PDF links.
        """
        return self.media_type == "application/pdf"


DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>]+)", re.IGNORECASE)
ARXIV_RE = re.compile(
    r"^(?:arxiv:\s*)?(\d{4}\.\d{4,5}(?:v\d+)?|[a-z\-]+(?:\.[A-Z]{2})?/\d{7}(?:v\d+)?)$",
    re.IGNORECASE,
)
_ARXIV_URL = re.compile(r"/(?:abs|pdf|html)/([^\s?#]+?)(?:\.pdf)?/?$")

REPO_HOSTS = frozenset(
    {"github.com", "www.github.com", "gitlab.com", "bitbucket.org", "codeberg.org"}
)
SOCIAL_HOSTS = frozenset(
    {
        "facebook.com",
        "m.facebook.com",
        "web.facebook.com",
        "fb.com",
        "fb.watch",
        "x.com",
        "twitter.com",
        "mobile.twitter.com",
        "threads.net",
        "threads.com",
        "linkedin.com",
        "instagram.com",
        "weibo.com",
        "plurk.com",
        "dcard.tw",
        "ptt.cc",
        "youtube.com",
        "youtu.be",
        "tiktok.com",
    }
)
_IMAGE_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)
TEXT_SUFFIXES = frozenset({".md", ".markdown", ".txt", ".csv", ".tsv"})
OFFICE_SUFFIXES = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
_OFFICE_PARTS = {
    ".pptx": "ppt/presentation.xml",
    ".docx": "word/document.xml",
    ".xlsx": "xl/workbook.xml",
}
_HTML_SUFFIXES = frozenset({".html", ".htm", ".xhtml"})
_CODE_SUFFIXES = frozenset({".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".rb"})
MIN_INLINE_TEXT = 12


def route(raw: str, *, base_dir: Path | None = None, allow_local: bool = True) -> Target:
    """Route one raw input. `allow_local=False` (web app) refuses server-side file paths."""
    value = raw.strip()
    if not value:
        raise InputError(
            "empty target", hint="Pass a file path, a URL, a DOI, an arXiv id or text."
        )
    if value.lower().startswith(("http://", "https://")):
        return _route_url(value)
    if value.lower().startswith("doi:") or (DOI_RE.fullmatch(value) is not None):
        doi = value.split(":", 1)[1].strip() if value.lower().startswith("doi:") else value
        return Target(raw, TargetKind.PAPER, LocatorKind.DOI, f"doi:{doi}", identifier=doi)
    arxiv = ARXIV_RE.match(value)
    if arxiv:
        ident = arxiv.group(1)
        return Target(raw, TargetKind.PAPER, LocatorKind.ARXIV, f"arXiv:{ident}", identifier=ident)
    single_line = "\n" not in value and len(value) < 4096
    if single_line and allow_local:
        path = _expand_user(value)
        if base_dir is not None and not path.is_absolute():
            path = base_dir / path
        if _exists(path):
            try:
                return _route_path(raw, path)
            except OSError as exc:
                raise InputError(
                    f"cannot read {value}: {exc.strerror or exc}",
                    hint="Check its permissions: your user must be able to read a file, or to "
                    "list and open a directory.",
                ) from exc
        if _looks_like_path(value):
            raise InputError(f"file or directory not found: {value}")
    elif single_line and _looks_like_path(value):
        raise InputError(
            "local file paths are not accepted here",
            hint="Upload the file instead, or paste a URL, DOI, arXiv id or the text itself.",
        )
    if len(value) >= MIN_INLINE_TEXT:
        first_line = value.splitlines()[0][:60]
        return Target(raw, TargetKind.SOCIAL, LocatorKind.INLINE_TEXT, first_line, text=value)
    raise InputError(
        f"cannot interpret {value!r} as a file, URL, DOI, arXiv id or text post",
        hint="Paste at least a sentence of text, or give a path / URL.",
    )


def _exists(path: Path) -> bool:
    """False instead of OSError for inputs that cannot be paths (e.g. a name that is too long)."""
    try:
        return path.exists()
    except OSError:
        return False


#: Path starts: /, ./, ../, ~, ~/ and ~user/, plus the Windows forms C:\, C:/, \\server, .\, ..\.
_PATH_START = re.compile(r"^(?:\.{0,2}/|~[^\s/\\]*(?:[/\\]|$)|[A-Za-z]:[\\/]|\\\\|\.{1,2}\\)")


def _looks_like_path(value: str) -> bool:
    """Path-shaped input: a POSIX or Windows path start, or one token ending in a file extension."""
    if _PATH_START.match(value):
        return True
    return not any(ch.isspace() for ch in value) and bool(re.search(r"\.[A-Za-z0-9]{2,5}$", value))


def _expand_user(value: str) -> Path:
    """`~` and `~user` expanded; left as typed when that home directory cannot be determined."""
    path = Path(value)
    try:
        return path.expanduser()
    except RuntimeError:
        return path


#: Punctuation that ends or splits a URL host. urlsplit refuses a host holding a character NFKC
#: folds to one of these, such as the ／ and ： an input method types in full-width mode.
_HOST_DELIMITERS = frozenset(":/?#@")
#: How much of a refused host is searched for such characters. A DNS name has at most 253, so
#: this covers any real host, and a hostile megabyte-long one costs no more to explain.
_HOST_SCAN_CHARS = 1024


def _route_url(url: str) -> Target:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError as exc:
        raise _malformed_url(url) from exc
    if not host:
        raise InputError(f"URL has no host: {url}")
    bare = host.removeprefix("www.")
    path = parts.path or "/"
    lower_path = path.lower()
    if bare in REPO_HOSTS or host in REPO_HOSTS or lower_path.endswith(".git"):
        segments = [s for s in path.split("/") if s]
        if lower_path.endswith(".git") or len(segments) >= 2:
            name = "/".join(segments[:2]).removesuffix(".git") if segments else url
            return Target(url, TargetKind.REPO, LocatorKind.URL, name, url=url)
    if bare in {"arxiv.org", "export.arxiv.org"}:
        match = _ARXIV_URL.search(path)
        if match:
            ident = match.group(1)
            return Target(
                url, TargetKind.PAPER, LocatorKind.ARXIV, f"arXiv:{ident}", identifier=ident
            )
    if bare in {"doi.org", "dx.doi.org"}:
        doi = path.lstrip("/")
        if DOI_RE.fullmatch(doi):
            return Target(url, TargetKind.PAPER, LocatorKind.DOI, f"doi:{doi}", identifier=doi)
    if lower_path.endswith(".pdf"):
        return Target(
            url,
            TargetKind.PAPER,
            LocatorKind.URL,
            _url_name(url),
            url=url,
            media_type="application/pdf",
        )
    if lower_path.endswith(".pptx"):
        return Target(url, TargetKind.PPTX, LocatorKind.URL, _url_name(url), url=url)
    if bare in SOCIAL_HOSTS or any(bare.endswith("." + h) for h in SOCIAL_HOSTS):
        return Target(url, TargetKind.SOCIAL, LocatorKind.URL, f"{bare}{path}"[:80], url=url)
    return Target(url, TargetKind.NEWS, LocatorKind.URL, f"{bare}{path}"[:80], url=url)


def _malformed_url(url: str) -> InputError:
    """Why urlsplit refused `url`, in words a user can act on: its own ValueError names neither
    the full-width punctuation an input method typed nor the bracket that is wrong."""
    host = re.split(r"[/?#]", url.partition("//")[2][:_HOST_SCAN_CHARS], maxsplit=1)[0]
    typed = "".join(
        dict.fromkeys(
            ch
            for ch in host
            if not ch.isascii() and unicodedata.normalize("NFKC", ch) in _HOST_DELIMITERS
        )
    )
    if typed:
        return InputError(
            f"URL has full-width punctuation ({typed}) in its host: {url}",
            hint="Retype the address with half-width ':' and '/'; an input method in full-width "
            "mode types ： and ／ instead.",
        )
    return InputError(
        f"URL has a malformed host: {url}",
        hint="Check the host part of the address; square brackets may only enclose a complete "
        "IPv6 address, as in https://[2001:db8::1]/page.",
    )


def _url_name(url: str) -> str:
    path = urlsplit(url).path
    return path.rsplit("/", 1)[-1] or url


def _route_path(raw: str, path: Path) -> Target:
    resolved = path.resolve()
    if resolved.is_dir():
        if (resolved / "post.json").is_file():
            return Target(
                raw, TargetKind.SOCIAL, LocatorKind.LOCAL_DIR, resolved.name, path=resolved
            )
        _check_listable(resolved)
        if (resolved / ".git").exists() or _has_code(resolved):
            return Target(raw, TargetKind.REPO, LocatorKind.LOCAL_DIR, resolved.name, path=resolved)
        raise UnsupportedTargetError(
            f"directory {resolved} is neither a code repository nor a post bundle (post.json)"
        )
    if not resolved.is_file():
        raise InputError(f"not a regular file: {resolved}")
    head = _head(resolved)
    suffix = resolved.suffix.lower()
    name = resolved.name
    if head.lstrip().startswith(b"%PDF-"):
        return Target(
            raw,
            TargetKind.PAPER,
            LocatorKind.LOCAL_FILE,
            name,
            path=resolved,
            media_type="application/pdf",
        )
    if head.startswith(b"PK\x03\x04"):
        kind = _office_format(resolved)
        if kind == ".pptx":
            return Target(raw, TargetKind.PPTX, LocatorKind.LOCAL_FILE, name, path=resolved)
        if kind == suffix and suffix in OFFICE_SUFFIXES:
            return Target(
                raw,
                TargetKind.SOCIAL,
                LocatorKind.LOCAL_FILE,
                name,
                path=resolved,
                media_type=OFFICE_SUFFIXES[suffix],
            )
        raise UnsupportedTargetError(
            f"{name} is not a supported Office document",
            hint="Choose an original PPTX, DOCX or XLSX with the matching file extension.",
        )
    media = _image_type(head) or _video_type(head)
    if media is not None:
        return Target(
            raw, TargetKind.SOCIAL, LocatorKind.LOCAL_FILE, name, path=resolved, media_type=media
        )
    if suffix in _HTML_SUFFIXES or head.lstrip().lower().startswith((b"<!doctype html", b"<html")):
        return Target(
            raw,
            TargetKind.NEWS,
            LocatorKind.LOCAL_FILE,
            name,
            path=resolved,
            media_type="text/html",
        )
    if suffix == ".json" and _is_post_json(resolved):
        return Target(
            raw,
            TargetKind.SOCIAL,
            LocatorKind.LOCAL_FILE,
            name,
            path=resolved,
            media_type="application/json",
        )
    if suffix in TEXT_SUFFIXES:
        return Target(
            raw,
            TargetKind.SOCIAL,
            LocatorKind.LOCAL_FILE,
            name,
            path=resolved,
            media_type="text/plain",
        )
    if suffix in {".doc", ".xls"}:
        raise UnsupportedTargetError(
            f"{name} is a legacy binary {suffix} file",
            hint=f"Save it as {suffix}x or a searchable PDF first.",
        )
    if suffix == ".ppt":
        raise UnsupportedTargetError(
            f"{name} is a legacy binary .ppt file",
            hint="Save it as .pptx in PowerPoint or LibreOffice first.",
        )
    raise UnsupportedTargetError(f"unsupported file type: {name}")


def _check_listable(directory: Path) -> None:
    """OSError unless this user can list `directory` and look at what it lists. A post bundle
    is read by name, but finding code takes a listing; without this check a locked directory
    reads as empty (rglob, and on Python 3.14 is_file and exists, keep the error to themselves)
    and is called neither a code repository nor a post bundle."""
    with os.scandir(directory) as entries:
        first = next(entries, None)
    if first is not None:
        first.stat(follow_symlinks=False)


def _head(path: Path, size: int = 1024) -> bytes:
    with path.open("rb") as handle:
        return handle.read(size)


def _office_format(path: Path) -> str | None:
    """Identify a single Office root without unpacking. SafeZip validates before extraction."""
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            kinds = [ext for ext, part in _OFFICE_PARTS.items() if part in names]
            return kinds[0] if len(kinds) == 1 else None
    except OSError:
        return None
    except (zipfile.BadZipFile, NotImplementedError, ValueError) as exc:
        # A truncated download, a name that is not the UTF-8 it claims, an unknown ZIP version.
        raise InputError(f"{path.name} is not a valid ZIP container: {exc}") from exc


def _image_type(head: bytes) -> str | None:
    for magic, mime in _IMAGE_MAGIC:
        if head.startswith(magic):
            return mime
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def _video_type(head: bytes) -> str | None:
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        return "video/quicktime" if brand == b"qt  " else "video/mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    if head[:4] == b"RIFF" and head[8:11] == b"AVI":
        return "video/x-msvideo"
    return None


def _is_post_json(path: Path) -> bool:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        # ValueError covers JSONDecodeError, UnicodeDecodeError and Python's limit on the
        # digits of an integer; RecursionError is nesting deeper than the parser allows.
        return False
    return isinstance(data, dict) and isinstance(data.get("post"), str)


def _has_code(directory: Path) -> bool:
    for index, child in enumerate(directory.rglob("*")):
        if index > 2000:
            return False
        if child.is_file() and child.suffix in _CODE_SUFFIXES:
            return True
    return False
