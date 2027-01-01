"""Route identifiers, remote locations and local artifacts without fetching them."""

import os
import struct
import sys
from collections.abc import Callable
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import pytest

from hulansiao.core.errors import InputError, UnsupportedTargetError
from hulansiao.core.models import TargetKind
from hulansiao.core.router import LocatorKind, route


@pytest.mark.parametrize(
    ("url", "kind"),
    [
        ("https://github.com/example/repo", TargetKind.REPO),
        ("https://gitlab.com/team/project", TargetKind.REPO),
        ("https://example.org/code/project.git", TargetKind.REPO),
        ("https://example.org/paper.pdf", TargetKind.PAPER),
        ("https://example.org/deck.pptx", TargetKind.PPTX),
        ("https://facebook.com/posts/1", TargetKind.SOCIAL),
        ("https://m.facebook.com/posts/1", TargetKind.SOCIAL),
        ("https://x.com/user/status/1", TargetKind.SOCIAL),
        ("https://threads.net/@user/post/1", TargetKind.SOCIAL),
        ("https://www.linkedin.com/posts/1", TargetKind.SOCIAL),
        ("https://example.org/article", TargetKind.NEWS),
        ("https://examplex.com/article", TargetKind.NEWS),
    ],
)
def test_url_routing(url: str, kind: TargetKind) -> None:
    target = route(url)
    assert target.kind is kind
    assert target.locator is LocatorKind.URL
    assert target.url == url


@pytest.mark.parametrize(
    ("raw", "locator", "identifier"),
    [
        ("https://arxiv.org/abs/2401.01234", LocatorKind.ARXIV, "2401.01234"),
        ("https://arxiv.org/pdf/2401.01234v2.pdf", LocatorKind.ARXIV, "2401.01234v2"),
        ("https://arxiv.org/html/2401.01234v1", LocatorKind.ARXIV, "2401.01234v1"),
        ("https://doi.org/10.1000/xyz", LocatorKind.DOI, "10.1000/xyz"),
        ("doi:10.1000/xyz", LocatorKind.DOI, "10.1000/xyz"),
        ("10.1000/xyz", LocatorKind.DOI, "10.1000/xyz"),
        ("2401.01234", LocatorKind.ARXIV, "2401.01234"),
        ("arXiv:2401.01234v2", LocatorKind.ARXIV, "2401.01234v2"),
        ("hep-th/9901001", LocatorKind.ARXIV, "hep-th/9901001"),
    ],
)
def test_paper_identifiers(raw: str, locator: LocatorKind, identifier: str) -> None:
    target = route(raw)
    assert target.kind is TargetKind.PAPER
    assert target.locator is locator
    assert target.identifier == identifier


def test_url_without_host_is_invalid() -> None:
    with pytest.raises(InputError, match="no host"):
        route("https:///paper.pdf")


@pytest.mark.parametrize(
    ("url", "typed"),
    [
        ("https://news.fictional.tw／story", "／"),
        ("https://news.fictional.tw：8080/story", "："),
        ("https://user＠news.fictional.tw：8080／story?id=7", "＠：／"),
        ("https://news.fictional.tw﹕8080/story", "﹕"),
    ],
)
def test_url_typed_with_full_width_punctuation_asks_for_half_width(url: str, typed: str) -> None:
    """An input method in full-width mode types ／ and ：, which urlsplit refuses in a host."""
    for allow_local in (True, False):
        with pytest.raises(InputError) as caught:
            route(url, allow_local=allow_local)
        error = caught.value
        assert error.code == "input_error"
        assert error.message == f"URL has full-width punctuation ({typed}) in its host: {url}"
        assert error.hint.startswith("Retype the address with half-width ':' and '/'")


@pytest.mark.parametrize(
    "url",
    [
        "https://[2001:db8::1/fictional",
        "https://2001:db8::1]/fictional",
        "https://[zzz]/x",
        "https://[192.0.2.7]/x",
        "https://news.fictional[tw]/x",
        "https://[2001:db8::1]tw/x",
        "https://[v1]/x",
        "https://[2001:db8::1/路徑／二",
        "https://news.fictional.tw℀story/x",
    ],
)
def test_url_with_a_malformed_host_is_an_input_error(url: str) -> None:
    """Brackets that do not enclose one IPv6 address, or ℀ (NFKC 'a/c'): a bare ValueError."""
    with pytest.raises(InputError) as caught:
        route(url)
    error = caught.value
    assert error.code == "input_error"
    assert error.message == f"URL has a malformed host: {url}"
    assert "https://[2001:db8::1]/" in error.hint


def test_a_huge_refused_host_is_explained_without_searching_all_of_it() -> None:
    """Only the first 1024 characters are searched for full-width punctuation; the rest of a
    hostile megabyte-long host gets the general message, which is still true."""
    url = "https://" + "新" * 1_000_000 + "／story"
    with pytest.raises(InputError) as caught:
        route(url)
    assert caught.value.message == f"URL has a malformed host: {url}"


def test_full_width_characters_outside_the_host_still_route() -> None:
    target = route("https://news.fictional.tw/故事／第二頁？id＝7")
    assert target.kind is TargetKind.NEWS
    assert route("https://[2001:db8::1]:8443/story").kind is TargetKind.NEWS


@pytest.mark.parametrize(
    ("name", "data", "kind", "media_type"),
    [
        ("report.txt", b"%PDF-1.7", TargetKind.PAPER, "application/pdf"),
        ("slides.pdf", b" \r\n%PDF-1.7", TargetKind.PAPER, "application/pdf"),
        ("image.html", b"\x89PNG\r\n\x1a\n", TargetKind.SOCIAL, "image/png"),
        ("scan.bin", b"\xff\xd8\xff\xe0", TargetKind.SOCIAL, "image/jpeg"),
        ("old.bin", b"GIF87a", TargetKind.SOCIAL, "image/gif"),
        ("new.bin", b"GIF89a", TargetKind.SOCIAL, "image/gif"),
        ("photo.bin", b"RIFF....WEBP", TargetKind.SOCIAL, "image/webp"),
        ("clip.bin", b"....ftypisom", TargetKind.SOCIAL, "video/mp4"),
        ("page.html", b"<p>News</p>", TargetKind.NEWS, "text/html"),
        ("page.txt", b"  <!doctype html>", TargetKind.NEWS, "text/html"),
        ("data.json", b'{"post":"hello"}', TargetKind.SOCIAL, "application/json"),
        ("post.md", b"# Title", TargetKind.SOCIAL, "text/plain"),
        ("post.txt", b"Title", TargetKind.SOCIAL, "text/plain"),
        ("table.CSV", b"Title,Amount", TargetKind.SOCIAL, "text/plain"),
        ("table.tsv", b"Title\tAmount", TargetKind.SOCIAL, "text/plain"),
    ],
)
def test_local_file_routing(
    tmp_path: Path, name: str, data: bytes, kind: TargetKind, media_type: str
) -> None:
    path = tmp_path / name
    path.write_bytes(data)
    target = route(str(path))
    assert target.kind is kind
    assert target.locator is LocatorKind.LOCAL_FILE
    assert target.path == path.resolve()
    assert target.media_type == media_type


def test_relative_presentation_routed_by_zip_contents(tmp_path: Path) -> None:
    path = tmp_path / "slides.bin"
    with ZipFile(path, "w") as archive:
        archive.writestr(ZipInfo("ppt/presentation.xml"), b"<presentation/>")
    target = route(path.name, base_dir=tmp_path)
    assert target.kind is TargetKind.PPTX
    assert target.locator is LocatorKind.LOCAL_FILE
    assert target.path == path.resolve()


def test_zip_without_presentation_is_unsupported(tmp_path: Path) -> None:
    path = tmp_path / "slides.pptx"
    with ZipFile(path, "w") as archive:
        archive.writestr(ZipInfo("word/document.xml"), b"<doc/>")
    with pytest.raises(UnsupportedTargetError):
        route(str(path))


def _name_not_utf8(data: bytearray) -> bytearray:
    """Flag the last member name as UTF-8 in the central directory, then break one byte."""
    entry = data.rindex(b"PK\x01\x02")
    flags = struct.unpack_from("<H", data, entry + 8)[0]
    data[entry + 8 : entry + 10] = struct.pack("<H", flags | 0x800)
    data[entry + 46 + 3] = 0xFF
    return data


def _future_version(data: bytearray) -> bytearray:
    entry = data.rindex(b"PK\x01\x02")
    data[entry + 6 : entry + 8] = struct.pack("<H", 64)  # "version needed to extract" 6.4
    return data


def _truncated(data: bytearray) -> bytearray:
    return data[: len(data) // 2]


@pytest.mark.parametrize("damage", [_name_not_utf8, _future_version, _truncated])
def test_damaged_zip_is_reported_as_such(
    tmp_path: Path, damage: Callable[[bytearray], bytearray]
) -> None:
    """A damaged deck is neither a crash nor called 'not a PowerPoint file'."""
    path = tmp_path / "Quillmere seed deck.pptx"
    with ZipFile(path, "w") as archive:
        archive.writestr(ZipInfo("ppt/presentation.xml"), b"<presentation/>")
        archive.writestr(ZipInfo("docProps/app.xml"), b"<Properties/>")
    path.write_bytes(damage(bytearray(path.read_bytes())))
    with pytest.raises(InputError, match="is not a valid ZIP container") as caught:
        route(str(path))
    assert not isinstance(caught.value, UnsupportedTargetError)


@pytest.mark.parametrize("data", [b'{"post":42}', b'{"article":"text"}', b"invalid"])
def test_json_requires_a_string_post(tmp_path: Path, data: bytes) -> None:
    path = tmp_path / "data.json"
    path.write_bytes(data)
    with pytest.raises(UnsupportedTargetError):
        route(str(path))


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(
            b'{"post": "Fresh rye at Example Bakery today", "likes": ' + b"7" * 5000 + b"}",
            id="5000-digit-number",
        ),
        pytest.param(b"[" * 100_000, id="nested-100000-deep"),
        pytest.param(b'{"post": "\xff\xfe"}', id="not-utf8"),
    ],
)
def test_json_python_cannot_parse_is_not_routed_as_a_post(tmp_path: Path, data: bytes) -> None:
    """Python's int-digit and nesting limits raise ValueError and RecursionError, not a crash."""
    path = tmp_path / "post.json"
    path.write_bytes(data)
    with pytest.raises(UnsupportedTargetError, match="unsupported file type"):
        route(str(path))


def test_legacy_presentation_suggests_conversion(tmp_path: Path) -> None:
    path = tmp_path / "old.ppt"
    path.write_bytes(b"\xd0\xcf\x11\xe0")
    with pytest.raises(UnsupportedTargetError) as exc:
        route(str(path))
    assert ".pptx" in exc.value.hint


@pytest.mark.parametrize(
    ("marker", "kind"),
    [
        ("post.json", TargetKind.SOCIAL),
        (".git", TargetKind.REPO),
        ("src/main.py", TargetKind.REPO),
    ],
)
def test_directory_routing(tmp_path: Path, marker: str, kind: TargetKind) -> None:
    entry = tmp_path / marker
    if marker == ".git":
        entry.mkdir()
    else:
        entry.parent.mkdir(exist_ok=True)
        entry.write_text('{"post":"hello"}' if marker == "post.json" else "x = 1", encoding="utf-8")
    target = route(str(tmp_path))
    assert target.kind is kind
    assert target.locator is LocatorKind.LOCAL_DIR
    assert target.path == tmp_path.resolve()


def test_empty_directory_is_unsupported(tmp_path: Path) -> None:
    with pytest.raises(UnsupportedTargetError):
        route(str(tmp_path))


#: Permission bits bind only a non-root user on a POSIX system.
needs_permission_bits = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads files whatever their mode"
)


@needs_permission_bits
def test_unreadable_file_is_an_input_error(tmp_path: Path) -> None:
    deck = tmp_path / "Quillmere seed deck.pptx"
    deck.write_bytes(b"PK\x03\x04")
    deck.chmod(0)
    try:
        with pytest.raises(InputError) as caught:
            route(deck.name, base_dir=tmp_path)
    finally:
        deck.chmod(0o600)
    error = caught.value
    assert error.code == "input_error"
    assert error.message == "cannot read Quillmere seed deck.pptx: Permission denied"
    assert error.hint.startswith("Check its permissions")


@needs_permission_bits
@pytest.mark.parametrize(
    ("marker", "mode"),
    [
        pytest.param("post.json", 0o000, id="bundle-locked"),
        pytest.param("post.json", 0o600, id="bundle-listable-not-searchable"),
        pytest.param("src/main.py", 0o000, id="repo-locked"),
        pytest.param("src/main.py", 0o300, id="repo-searchable-not-listable"),
    ],
)
def test_unreadable_directory_is_an_input_error(tmp_path: Path, marker: str, mode: int) -> None:
    """Neither a PermissionError nor 'neither a code repository nor a post bundle'."""
    target = tmp_path / "Pat Lin bundle"
    entry = target / marker
    entry.parent.mkdir(parents=True)
    post = '{"post": "Fictional Pat Lin says Example Bakery tripled its revenue"}'
    entry.write_text(post if marker == "post.json" else "x = 1", encoding="utf-8")
    target.chmod(mode)
    try:
        with pytest.raises(InputError) as caught:
            route(str(target))
    finally:
        target.chmod(0o700)
    error = caught.value
    assert error.code == "input_error"
    assert error.message == f"cannot read {target}: Permission denied"
    assert error.hint.startswith("Check its permissions")


@needs_permission_bits
def test_post_bundle_that_cannot_be_listed_is_still_read_by_name(tmp_path: Path) -> None:
    """The social engine opens post.json and its media by name, which needs no listing."""
    bundle = tmp_path / "Pat Lin bundle"
    bundle.mkdir()
    (bundle / "post.json").write_text('{"post": "Fictional Pat Lin"}', encoding="utf-8")
    bundle.chmod(0o300)
    try:
        target = route(str(bundle))
    finally:
        bundle.chmod(0o700)
    assert target.kind is TargetKind.SOCIAL
    assert target.locator is LocatorKind.LOCAL_DIR


def test_missing_relative_path_is_not_a_post(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="not found"):
        route("./nope.pptx", base_dir=tmp_path)


@pytest.mark.parametrize(
    "post",
    [
        "Twelve chars",
        "This is a post.\nWith two lines.",
        pytest.param("This is a long single-line post. " * 10, id="long-single-line"),
    ],
)
def test_inline_text(tmp_path: Path, post: str) -> None:
    target = route(post, base_dir=tmp_path)
    assert target.kind is TargetKind.SOCIAL
    assert target.locator is LocatorKind.INLINE_TEXT
    assert target.text == post.strip()


@pytest.mark.parametrize("raw", ["", " \n ", "?", "12345678901"])
def test_empty_or_short_input_is_invalid(tmp_path: Path, raw: str) -> None:
    with pytest.raises(InputError):
        route(raw, base_dir=tmp_path)


@pytest.mark.parametrize(
    "raw",
    [
        r"C:\Decks\Q3 plan.pptx",
        "C:/Decks/Q3 plan.pptx",
        r"\\fileserver\share\Q3 plan.pptx",
        r".\Q3 plan.pptx",
        r"..\decks\Q3 plan.pptx",
        r"~\Q3 plan.pptx",
    ],
)
def test_missing_windows_paths_with_spaces_are_reported_as_missing(
    tmp_path: Path, raw: str
) -> None:
    with pytest.raises(InputError, match="file or directory not found"):
        route(raw, base_dir=tmp_path)


@pytest.mark.parametrize(
    "raw",
    ["/etc/hosts", "./deck.pptx", "deck.pptx", "~/notes.md", r"C:\Users\Pat Doe\deck.pptx"],
)
def test_local_paths_are_refused_when_not_allowed(raw: str) -> None:
    with pytest.raises(InputError, match="local file paths are not accepted"):
        route(raw, allow_local=False)


def test_remote_targets_still_route_when_local_paths_are_refused() -> None:
    assert route("https://github.com/acme/engine", allow_local=False).kind is TargetKind.REPO
    assert route("10.1234/abc.567", allow_local=False).kind is TargetKind.PAPER
    text = route("這家公司說營收翻倍，詳見 report.pdf", allow_local=False)
    assert text.kind is TargetKind.SOCIAL
    assert text.locator is LocatorKind.INLINE_TEXT


def test_tilde_text_is_a_post_and_unknown_home_is_a_missing_path(tmp_path: Path) -> None:
    post = route("~50% of our users renewed, says the founder", base_dir=tmp_path)
    assert post.locator is LocatorKind.INLINE_TEXT
    with pytest.raises(InputError, match="file or directory not found"):
        route("~no-such-user-hls/deck.pptx", base_dir=tmp_path)


def test_sentence_ending_in_a_domain_is_text_not_a_missing_file() -> None:
    target = route("Our AI company has zero humans, see example.com")
    assert target.locator is LocatorKind.INLINE_TEXT


@pytest.mark.skipif(sys.platform != "linux", reason="needs a file system that takes any name bytes")
def test_a_file_name_that_is_not_utf8_is_shown_with_a_replacement_character(
    tmp_path: Path,
) -> None:
    raw = os.fsdecode(b"paper\x9b.pdf")
    path = tmp_path / raw
    path.write_bytes(b"%PDF-1.7\n")
    target = route(raw, base_dir=tmp_path)
    assert target.kind is TargetKind.PAPER
    assert target.display_name == "paper\ufffd.pdf"
    assert target.path == path.resolve()
    assert target.path.read_bytes() == b"%PDF-1.7\n"


@pytest.mark.parametrize(
    ("suffix", "member", "media"),
    [
        ("DOCX", "word/document.xml", "wordprocessingml.document"),
        ("xlsx", "xl/workbook.xml", "spreadsheetml.sheet"),
    ],
)
def test_office_container_requires_a_matching_member(
    tmp_path: Path, suffix: str, member: str, media: str
) -> None:
    path = tmp_path / f"Quarterly.{suffix}"
    with ZipFile(path, "w") as archive:
        archive.writestr(ZipInfo(member), b"<root/>")
    target = route(str(path))
    assert target.kind is TargetKind.SOCIAL
    assert target.locator is LocatorKind.LOCAL_FILE
    assert target.media_type == "application/vnd.openxmlformats-officedocument." + media
    with ZipFile(path, "a") as archive:
        archive.writestr(ZipInfo("ppt/presentation.xml"), b"<presentation/>")
    with pytest.raises(UnsupportedTargetError):
        route(str(path))


@pytest.mark.parametrize("suffix", [".doc", ".xls"])
def test_older_office_formats_have_a_conversion_hint(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / f"Report{suffix}"
    path.write_bytes(b"unrecognized document")
    with pytest.raises(UnsupportedTargetError) as exc:
        route(str(path))
    assert f"{suffix}x" in (exc.value.hint or "")
