"""The site builder checks cached and downloaded packages before extracting selected files."""

from __future__ import annotations

import hashlib
import io
import tarfile
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from hulansiao_testkit.scripts import load_script

if TYPE_CHECKING:
    from scripts import browser_ocr
else:
    browser_ocr = load_script("browser_ocr")


def test_ocr_cache_and_extract_allowlist(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name in ("package/dist/worker.js", "../unwanted.js"):
            member = tarfile.TarInfo(name)
            member.size = 3
            archive.addfile(member, io.BytesIO(b"abc"))

    data = buffer.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    package = browser_ocr._Archive(
        "@example/worker", "1.2.3", digest, (("dist/worker.js", "worker.js"),)
    )
    monkeypatch.setattr(browser_ocr, "_PACKAGES", (package,))
    calls: list[str] = []

    def download(url: str, *, timeout: int) -> io.BytesIO:
        calls.append(url)
        return io.BytesIO(data)

    monkeypatch.setattr(urllib.request, "urlopen", download)
    cache = tmp_path / "cache"
    out = tmp_path / "out"
    browser_ocr.write_ocr_assets(out, cache=cache)
    browser_ocr.write_ocr_assets(out, cache=cache)
    assert calls == ["https://registry.npmjs.org/@example/worker/-/worker-1.2.3.tgz"]
    assert (out / "ocr/worker.js").read_bytes() == b"abc"
    assert digest in (out / "ocr/NOTICE.txt").read_text(encoding="utf-8")
    assert not list(tmp_path.rglob("unwanted.js"))

    (cache / f"{digest}.tgz").write_bytes(b"corrupt")
    browser_ocr.write_ocr_assets(out, cache=cache)
    assert len(calls) == 2
    assert (cache / f"{digest}.tgz").read_bytes() == data


def test_bad_ocr_download_never_cached_or_extracted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(b"wrong"))
    with pytest.raises(ValueError, match="integrity"):
        browser_ocr.write_ocr_assets(tmp_path / "out", cache=tmp_path / "cache")
    assert not list((tmp_path / "cache").iterdir())
    assert not list((tmp_path / "out/ocr").iterdir())
