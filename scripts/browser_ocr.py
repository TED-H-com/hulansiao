"""Package Tesseract's browser worker and bilingual data for same-origin use on Pages.

Only the first site build needs npm access. The cache is keyed by digest and rechecked
on every build. No npm install, lifecycle scripts or general tar extraction are involved.
"""

from __future__ import annotations

import hashlib
import io
import os
import tarfile
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Final


@dataclass(frozen=True)
class _Archive:
    package: str
    version: str
    sha256: str
    files: tuple[tuple[str, str], ...]

    @property
    def url(self) -> str:
        name = self.package.rsplit("/", 1)[-1]
        return f"https://registry.npmjs.org/{self.package}/-/{name}-{self.version}.tgz"


_PACKAGES: Final = (
    _Archive(
        "tesseract.js",
        "7.0.0",
        "9a93bf51c3387f945d10a24bf8b3a4bf2e45c7c7161b8242aafbaf9d3c4b606a",
        (
            ("dist/worker.min.js", "worker.min.js"),
            ("dist/worker.min.js.LICENSE.txt", "worker.min.js.LICENSE.txt"),
            ("LICENSE.md", "LICENSE-tesseract.js.txt"),
        ),
    ),
    _Archive(
        "tesseract.js-core",
        "7.0.0",
        "ba584355515eaff877552022853c0e71f2cb70466e759d1d6940484929718ee0",
        (
            ("tesseract-core-lstm.js", "tesseract-core-lstm.js"),
            ("tesseract-core-lstm.wasm", "tesseract-core-lstm.wasm"),
            ("LICENSE", "LICENSE-tesseract.js-core.txt"),
        ),
    ),
    _Archive(
        "@tesseract.js-data/chi_tra",
        "1.0.0",
        "3aa1760dbd11590d1b63a5914828bf54a4ecda9d7d0e4f631a271eaef2028109",
        (("4.0.0_best_int/chi_tra.traineddata.gz", "chi_tra.traineddata.gz"),),
    ),
    _Archive(
        "@tesseract.js-data/eng",
        "1.0.0",
        "c9bddf2e2f0a214ac7918f3f4a3caf45e09ce8674fe26662ae7787ac8927f7bb",
        (("4.0.0_best_int/eng.traineddata.gz", "eng.traineddata.gz"),),
    ),
)
_MAX_BYTES: Final = 32 * 1024 * 1024


def _verified_archive(package: _Archive, cache: Path) -> bytes:
    path = cache / f"{package.sha256}.tgz"
    data: bytes
    if path.is_file():
        with path.open("rb") as source:
            data = source.read(_MAX_BYTES + 1)
        if hashlib.sha256(data).hexdigest() == package.sha256:
            return data
    with urllib.request.urlopen(package.url, timeout=60) as response:
        data = bytes(response.read(_MAX_BYTES + 1))
    if len(data) > _MAX_BYTES or hashlib.sha256(data).hexdigest() != package.sha256:
        raise ValueError(f"OCR package failed integrity check: {package.package}")
    with tempfile.TemporaryDirectory(dir=cache) as work:
        temporary = Path(work) / "archive"
        temporary.write_bytes(data)
        temporary.replace(path)
    return data


def write_ocr_assets(out: Path, *, cache: Path | None = None) -> None:
    """Stage only the pinned worker, portable LSTM core, two models and licences."""
    if cache is None:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        cache = base / "hulansiao" / "ocr"
    cache.mkdir(parents=True, exist_ok=True)
    target = out / "ocr"
    target.mkdir(parents=True, exist_ok=True)
    sources = [
        "Tesseract.js worker and core (Apache-2.0). See accompanying licences.",
        "Tesseract traineddata (Apache-2.0) via @tesseract.js-data (MIT packaging).",
        "https://github.com/tesseract-ocr/tessdata_fast",
        "",
    ]
    for package in _PACKAGES:
        data = _verified_archive(package, cache)
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            for name, destination in package.files:
                member = archive.getmember(f"package/{name}")
                if not member.isfile() or (source := archive.extractfile(member)) is None:
                    raise ValueError(f"Invalid OCR asset: {name}")
                with source:
                    (target / destination).write_bytes(source.read())
        sources.append(f"{package.url}  SHA256 {package.sha256}")
    (target / "NOTICE.txt").write_text("\n".join(sources) + "\n", encoding="utf-8")
