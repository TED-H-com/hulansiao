"""Build the project site for GitHub Pages into one static directory.

    uv run --frozen python scripts/build_site.py --out _site [--pyodide-dir DIR]

The output holds site/ (HTML, CSS and JavaScript) plus the files generated here:

* reports/<id>/hulan-report.{html,json,md} and hulan-card.png for every demo fixture in
  DEMOS, audited offline (no network lookups, no LLM) with the clock fixed at 2026-12-30
  09:00 UTC, and reports/index.json listing them. Report ids are derived from the input
  and stage timings are left out, so every build writes the same report files.
* perf.json, every demo input measured on this machine by scripts/bench.py (--bench-runs 0
  leaves it out).
* wheels/: the hulansiao wheel (built with uv, or --wheel) and the pure-Python wheels the
  deck engine needs that Pyodide does not ship, pinned by uv.lock.
* pyodide/: the Pyodide runtime and the packages the in-browser checker loads, copied from
  --pyodide-dir or downloaded from the npm registry and the Pyodide CDN. Every file is
  checked against a SHA-256 digest pinned here or in the pinned pyodide-lock.json.
* try.json: what site/try.js loads, with file sizes and integrity digests.

The page loads nothing from other sites at run time. --no-browser-checker leaves out
wheels/ and pyodide/ and writes a try.json that says so; the page then says that the
checker is not available.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.request
import zipfile
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from hulansiao import __version__
from hulansiao.browser import MAX_DECK_BYTES
from hulansiao.core.models import AuditReport, Severity, TargetKind, VetoFloorRule
from hulansiao.core.ports import FixedClock
from hulansiao.report.files import FORMATS, REPORT_NAMES, write_reports
from hulansiao.report.labels import SEVERITY_LABELS
from hulansiao.service.audit import AuditService

ROOT: Final = Path(__file__).resolve().parents[1]
SITE: Final = ROOT / "site"
AUDIT_TIME: Final = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
MB: Final = 1024 * 1024
DOWNLOAD_LIMIT: Final = 64 * MB
USER_AGENT: Final = f"hulansiao-site-build/{__version__}"
_CROCKFORD: Final = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def vaporware_repo(workdir: Path) -> None:
    """Fixture 3 as a git repository in workdir/ozzlewick. Its commits use a fixed, fictional
    identity and fixed dates, so every build audits the same history."""
    tests = str(ROOT / "tests")
    if tests not in sys.path:
        sys.path.insert(0, tests)
    from hulansiao_testkit.repos import ozzlewick_repo

    ozzlewick_repo(workdir / "ozzlewick")


@dataclass(frozen=True)
class Demo:
    """A fictional fixture audited for the site. `path` is relative to the repository, or,
    when `build` is set, to the scratch directory that `build` creates the input in."""

    id: str
    path: str
    build: Callable[[Path], None] | None = None


#: The demo reports, in the order the page shows them. Adding a demo is one entry here.
DEMOS: Final = (
    Demo("pitch-deck", "tests/fixtures/fixture_pitch_deck_forensics.pptx"),
    Demo("guru-post", "tests/fixtures/guru_25d_office"),
    Demo("vaporware-repo", "ozzlewick", build=vaporware_repo),
    Demo("paper", "tests/fixtures/paper_citations/paper.pdf"),
    Demo("news-article", "tests/fixtures/news_article/article.html"),
)

KIND_LABELS: Final[Mapping[TargetKind, tuple[str, str]]] = {
    TargetKind.PPTX: ("Pitch deck", "募資簡報"),
    TargetKind.SOCIAL: ("Guru post", "大師貼文"),
    TargetKind.REPO: ("Repository", "程式碼儲存庫"),
    TargetKind.PAPER: ("Paper", "學術論文"),
    TargetKind.NEWS: ("News article", "新聞報導"),
}

FLOOR_REASONS: Final[Mapping[VetoFloorRule, tuple[str, str]]] = {
    VetoFloorRule.FABRICATION_FLOOR: (
        "A confirmed fabrication or anachronism",
        "確認有捏造或時代錯置",
    ),
    VetoFloorRule.FINANCIAL_OMISSION_FLOOR: (
        "A confirmed critical omission with a slide-vs-notes contradiction in a financial deck",
        "財務簡報中確認有重大遺漏與投影片對講者備忘稿矛盾",
    ),
}

DEMO_NOTICE: Final = (
    "Demo report built for the project site: audited offline (no network lookups, no LLM "
    f"review) with the clock fixed at {AUDIT_TIME:%Y-%m-%d %H:%M} UTC. The report id is "
    "derived from the input and the stage timings are left out, so rebuilding the site "
    "reproduces this report."
)


@dataclass(frozen=True)
class PyodideRelease:
    """A pinned Pyodide release: where to get it and what every runtime file must hash to."""

    version: str
    #: npm package tarball and its npm integrity string ("sha512-<base64>").
    tarball: str
    tarball_integrity: str
    #: Base URL of the release's package wheels; pyodide-lock.json pins their digests.
    cdn: str
    #: Runtime file name -> SHA-256 (hex).
    files: Mapping[str, str]
    #: Packages the in-browser checker loads; their dependencies come from the lock file.
    packages: tuple[str, ...]


LOCK_FILE: Final = "pyodide-lock.json"
PYODIDE: Final = PyodideRelease(
    version="314.0.8",
    tarball="https://registry.npmjs.org/pyodide/-/pyodide-314.0.8.tgz",
    tarball_integrity=(
        "sha512-74Wq1kXOC+CCEzAfxuRAO701nAcCMLjf8NrwvWpu8S41dVMXwXmLQ05dYB+F4e46AdnGo0oq7YHSVUpHsoarLQ=="
    ),
    cdn="https://cdn.jsdelivr.net/pyodide/v314.0.8/full/",
    files={
        "pyodide.mjs": "1bb8cc14f9405aaa7cd4e00c12edd0a8539de9cc026618d6ee5a9663f367dc70",
        "pyodide.asm.mjs": "22514b8be6980e28a02c8b1d6387ce8dfe666fc4edf8d547cff5dce29ff4d972",
        "pyodide.asm.wasm": "e14d49ceca9b4a0e274ea918f3a898de2d3880b6e5573a6cfe1a2267ecc70329",
        "python_stdlib.zip": "2bd3394a145bfbbe5bbc9d9d6ab9136abbb986c6fef6c142b3a2962227aa5c28",
        LOCK_FILE: "5dc2fc119108bc148c7457dc86e7675b5c87e1cafd420b9c34c1eaef7b36c010",
    },
    packages=("micropip", "pydantic", "lxml", "pyyaml"),
)

#: Pure-Python dependencies of the deck engine that the Pyodide distribution lacks. Their
#: versions, URLs and digests come from uv.lock, so the browser runs what the tests ran.
PYPI_WHEELS: Final = ("openpyxl", "et-xmlfile", "pypdf")


class BuildError(Exception):
    """The site cannot be built as asked; the message says why."""


@dataclass(frozen=True)
class Artifact:
    """A file to ship, with where to download it and the SHA-256 (hex) it must have."""

    name: str
    url: str
    sha256: str


Fetch = Callable[[str], bytes]


# --------------------------------------------------------------------------- downloads


def download(url: str) -> bytes:
    """GET an https URL (three attempts), refusing bodies over DOWNLOAD_LIMIT."""
    if not url.startswith("https://"):
        raise BuildError(f"refusing to download {url}: only https URLs are fetched")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    failure: OSError | None = None
    for attempt in range(3):
        if attempt:
            time.sleep(2 * attempt)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                data: bytes = response.read(DOWNLOAD_LIMIT + 1)
        except OSError as error:  # URLError, HTTPError and timeouts are all OSErrors
            failure = error
            continue
        if len(data) > DOWNLOAD_LIMIT:
            raise BuildError(f"{url} is larger than {DOWNLOAD_LIMIT // MB} MB")
        return data
    raise BuildError(f"could not download {url}: {failure}")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify(data: bytes, expected: str, origin: str) -> None:
    actual = sha256_hex(data)
    if actual != expected:
        raise BuildError(f"{origin}: SHA-256 is {actual}, expected {expected}")


def verify_integrity(data: bytes, integrity: str, origin: str) -> None:
    """Check an npm/SRI integrity string such as "sha512-<base64>"."""
    algorithm, _, expected = integrity.partition("-")
    if algorithm not in {"sha256", "sha384", "sha512"}:
        raise BuildError(f"{origin}: unsupported integrity algorithm {algorithm!r}")
    actual = base64.b64encode(hashlib.new(algorithm, data).digest()).decode("ascii")
    if actual != expected:
        raise BuildError(f"{origin}: {algorithm} integrity is {actual}, expected {expected}")


def subresource_integrity(data: bytes) -> str:
    return "sha256-" + base64.b64encode(hashlib.sha256(data).digest()).decode("ascii")


def obtain(artifact: Artifact, local_dir: Path | None, dest: Path, fetch: Fetch) -> Path:
    """Copy the artifact from local_dir when it is there, else download it; verify either."""
    local = local_dir / artifact.name if local_dir is not None else None
    if local is not None and local.is_file():
        data, origin = local.read_bytes(), str(local)
    else:
        data, origin = fetch(artifact.url), artifact.url
    verify(data, artifact.sha256, origin)
    target = dest / artifact.name
    target.write_bytes(data)
    return target


# --------------------------------------------------------------------------- demo reports


def shorten(text: str, limit: int = 60) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def demo_report_id(demo: Demo, report: AuditReport) -> str:
    """ULID-shaped like core.ids.report_id: the audit time, then 80 bits of a digest of the
    input in place of the random part, so a rebuild gives the same id."""
    millis = int(report.started_at.timestamp() * 1000) & ((1 << 48) - 1)
    seed = f"{demo.id}\x1f{report.target.sha256 or report.target.raw}".encode()
    value = (millis << 80) | int.from_bytes(hashlib.sha256(seed).digest()[:10], "big")
    return "".join(_CROCKFORD[(value >> shift) & 31] for shift in range(125, -1, -5))


def demo_input(demo: Demo, scratch: Path) -> Path:
    """The demo's input file or directory, built in scratch when the demo has a builder."""
    if demo.build is None:
        return ROOT / demo.path
    demo.build(scratch)
    return scratch / demo.path


def audit_demo(demo: Demo, service: AuditService) -> AuditReport:
    if demo.build is None:
        report = service.audit(demo.path, base_dir=ROOT)
    else:
        with tempfile.TemporaryDirectory(prefix="hulansiao-demo-") as tmp:
            demo_input(demo, Path(tmp))
            report = service.audit(demo.path, base_dir=Path(tmp))
    return report.model_copy(
        update={
            "id": demo_report_id(demo, report),
            "stages": (),
            "notices": (*report.notices, DEMO_NOTICE),
        }
    )


def summarize(report: AuditReport) -> dict[str, str]:
    """Two short paragraphs built only from the report's own counts, titles and floors."""
    counts = Counter(f.severity for f in report.findings)
    present = [(SEVERITY_LABELS[s], counts[s]) for s in Severity if counts[s]]
    total = len(report.findings)
    if total:
        en_counts = ", ".join(f"{n} {labels[0].lower()}" for labels, n in present)
        zh_counts = "、".join(f"{labels[1]} {n} 項" for labels, n in present)
        top = shorten(report.findings[0].title, 140)
        en = [f"{total} finding{'s' * (total != 1)}: {en_counts}.", f"Top finding: “{top}”."]
        zh = [f"共 {total} 項發現：{zh_counts}。", f"最主要的發現：「{top}」。"]
    else:
        en, zh = ["No findings."], ["沒有發現。"]
    for floor in report.score.floors:
        reason_en, reason_zh = FLOOR_REASONS[floor.rule]
        en.append(f"{reason_en} keeps the score at {floor.floor:.0f} or more.")
        zh.append(f"{reason_zh}，分數至少為 {floor.floor:.0f}。")
    return {"en": " ".join(en), "zh-TW": "".join(zh)}


def index_entry(demo: Demo, report: AuditReport) -> dict[str, object]:
    kind_en, kind_zh = KIND_LABELS[report.target.kind]
    title = shorten(report.title)
    base = f"reports/{demo.id}/"
    return {
        "id": demo.id,
        "kind": report.target.kind.value,
        "title": {"en": f"{kind_en}: {title}", "zh-TW": f"{kind_zh}：{title}"},
        "summary": summarize(report),
        "score": report.score.value,
        "band": report.score.band.value,
        "findings": len(report.findings),
        "report": base + REPORT_NAMES["html"],
        "card": base + REPORT_NAMES["png"],
        "json": base + REPORT_NAMES["json"],
        "markdown": base + REPORT_NAMES["md"],
    }


def write_demos(out: Path, *, benchmarks: bool) -> None:
    """reports/<id>/ for every demo and reports/index.json, the list the page renders."""
    service = AuditService(clock=FixedClock(AUDIT_TIME))
    entries: list[dict[str, object]] = []
    for demo in DEMOS:
        report = audit_demo(demo, service)
        notices: list[str] = []
        write_reports(report, out / "reports" / demo.id, FORMATS, notices=notices)
        for notice in notices:
            print(f"warning: {demo.id}: {notice}", file=sys.stderr)
        entries.append(index_entry(demo, report))
        print(f"demo {demo.id}: {report.score.value:.1f} {report.score.band.value}")
    write_json(
        out / "reports" / "index.json",
        {
            "version": __version__,
            "generated_at": AUDIT_TIME.date().isoformat(),
            "reports": entries,
            "benchmarks": benchmarks,
        },
    )


def write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    path.write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------- perf.json


def write_perf(out: Path, *, runs: int, warmup: int) -> None:
    """Run scripts/bench.py on every demo input; its numbers are measured on this machine,
    never estimated."""
    with tempfile.TemporaryDirectory(prefix="hulansiao-bench-") as tmp:
        targets = [str(demo_input(demo, Path(tmp))) for demo in DEMOS]
        command = [sys.executable, str(ROOT / "scripts" / "bench.py"), *targets]
        command += ["--runs", str(runs), "--warmup", str(warmup)]
        command += ["--json", str(out / "perf.json")]
        result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=3600)
    if result.returncode != 0:
        raise BuildError(f"scripts/bench.py failed:\n{result.stderr.strip()[-2000:]}")
    print(result.stdout.strip())


# --------------------------------------------------------------------------- wheels


def hulansiao_wheel(prebuilt: Path | None, workdir: Path) -> Path:
    """The wheel to ship: `prebuilt` when given, else one built from this checkout by uv."""
    if prebuilt is None:
        uv = shutil.which("uv")
        if uv is None:
            raise BuildError("uv is not on PATH; build a wheel and pass it with --wheel FILE")
        command = [uv, "build", "--wheel", "--out-dir", str(workdir), str(ROOT)]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise BuildError(f"uv build failed:\n{result.stderr.strip()[-2000:]}")
        built = sorted(workdir.glob("hulansiao-*.whl"))
        if len(built) != 1:
            raise BuildError(f"uv build left {len(built)} hulansiao wheels in {workdir}")
        prebuilt = built[0]
    expected = f"hulansiao-{__version__}-py3-none-any.whl"
    if prebuilt.name != expected:
        raise BuildError(f"{prebuilt.name} is not {expected}, the wheel of this checkout")
    with zipfile.ZipFile(prebuilt) as archive:
        if "hulansiao/browser.py" not in archive.namelist():
            raise BuildError(f"{prebuilt.name} has no hulansiao/browser.py")
    return prebuilt


def pypi_artifacts(names: Iterable[str], lock_text: str) -> list[Artifact]:
    """The pure-Python wheel uv.lock pins for each package."""
    packages = {p["name"]: p for p in tomllib.loads(lock_text)["package"]}
    artifacts = []
    for name in names:
        if name not in packages:
            raise BuildError(f"{name} is not in uv.lock")
        wheels = [w for w in packages[name].get("wheels", []) if w["url"].endswith("none-any.whl")]
        if len(wheels) != 1:
            raise BuildError(f"uv.lock pins {len(wheels)} pure-Python wheels for {name}, not 1")
        algorithm, _, digest = wheels[0]["hash"].partition(":")
        if algorithm != "sha256":
            raise BuildError(f"uv.lock gives a {algorithm} digest for {name}, not sha256")
        url = wheels[0]["url"]
        artifacts.append(Artifact(name=url.rsplit("/", 1)[1], url=url, sha256=digest))
    return artifacts


# --------------------------------------------------------------------------- Pyodide


def runtime_files(
    release: PyodideRelease, local_dir: Path | None, fetch: Fetch
) -> dict[str, bytes]:
    """The release's runtime files from local_dir or the npm tarball, each verified."""
    files: dict[str, bytes] = {}
    if local_dir is not None:
        for name in release.files:
            path = local_dir / name
            if not path.is_file():
                raise BuildError(
                    f"{path} is missing: --pyodide-dir must hold Pyodide "
                    f"{release.version} ({', '.join(release.files)})"
                )
            files[name] = path.read_bytes()
        origin = str(local_dir)
    else:
        tarball = fetch(release.tarball)
        verify_integrity(tarball, release.tarball_integrity, release.tarball)
        with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz") as archive:
            for name in release.files:
                member = archive.extractfile(f"package/{name}")
                if member is None:
                    raise BuildError(f"{release.tarball} has no regular file package/{name}")
                files[name] = member.read()
        origin = release.tarball
    for name, data in files.items():
        verify(data, release.files[name], f"{origin}: {name}")
    return files


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def package_closure(lock: Mapping[str, object], wanted: Iterable[str]) -> list[str]:
    """The lock entries of `wanted` and everything they depend on, in a stable order."""
    entries = lock.get("packages")
    if not isinstance(entries, dict):
        raise BuildError(f"{LOCK_FILE} has no packages table")
    keys = {canonical(key): key for key in entries}
    order: list[str] = []
    queue = [canonical(name) for name in wanted]
    while queue:
        name = queue.pop(0)
        if name not in keys:
            raise BuildError(f"{LOCK_FILE} has no package {name}")
        key = keys[name]
        if key in order:
            continue
        order.append(key)
        queue.extend(canonical(dep) for dep in entries[key].get("depends", []))
    return order


def write_pyodide(
    out: Path, release: PyodideRelease, local_dir: Path | None, fetch: Fetch
) -> list[Path]:
    """pyodide/: the runtime and the package wheels the checker loads, each verified."""
    dest = out / "pyodide"
    dest.mkdir(parents=True)
    written = []
    files = runtime_files(release, local_dir, fetch)
    for name, data in files.items():
        (dest / name).write_bytes(data)
        written.append(dest / name)
    lock = json.loads(files[LOCK_FILE])
    for key in package_closure(lock, release.packages):
        entry = lock["packages"][key]
        artifact = Artifact(entry["file_name"], release.cdn + entry["file_name"], entry["sha256"])
        written.append(obtain(artifact, local_dir, dest, fetch))
    (dest / "NOTICE.txt").write_text(
        f"Pyodide {release.version} (https://pyodide.org), Mozilla Public License 2.0.\n"
        "Source code: https://github.com/pyodide/pyodide\n"
        f"The runtime files are the unmodified files of the npm package pyodide@"
        f"{release.version}. The package wheels are the unmodified wheels of that release and "
        "carry their own license files in their .dist-info directories.\n",
        encoding="utf-8",
    )
    return written


def write_browser_checker(
    out: Path,
    *,
    pyodide_dir: Path | None,
    wheel: Path | None,
    pypi: Sequence[Artifact],
    release: PyodideRelease = PYODIDE,
    fetch: Fetch = download,
) -> dict[str, object]:
    """wheels/ (hulansiao and `pypi`), pyodide/ and try.json, the manifest site/try.js reads.

    Files found in pyodide_dir are copied from there; the others are fetched. Either way
    each one must match its pinned digest."""
    wheels_dir = out / "wheels"
    wheels_dir.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="hulansiao-wheel-") as tmp:
        built = hulansiao_wheel(wheel, Path(tmp))
        shipped = [Path(shutil.copy2(built, wheels_dir / built.name))]
    shipped += [obtain(artifact, pyodide_dir, wheels_dir, fetch) for artifact in pypi]
    runtime = write_pyodide(out, release, pyodide_dir, fetch)
    manifest: dict[str, object] = {
        "version": __version__,
        "included": True,
        "max_deck_bytes": MAX_DECK_BYTES,
        "download_bytes": sum(path.stat().st_size for path in [*runtime, *shipped]),
        "pyodide": {
            "version": release.version,
            "url": "pyodide/",
            "packages": list(release.packages),
        },
        "wheels": [
            {
                "name": path.name,
                "url": f"wheels/{path.name}",
                "bytes": path.stat().st_size,
                "integrity": subresource_integrity(path.read_bytes()),
            }
            for path in shipped
        ],
    }
    write_json(out / "try.json", manifest)
    return manifest


# --------------------------------------------------------------------------- the build


def prepare_out(out: Path) -> Path:
    """Empty `out` (only if a previous build made it) and copy site/ into it."""
    out = out.resolve()
    if out in {ROOT, SITE} or out in ROOT.parents or SITE in out.parents:
        raise BuildError(f"refusing to build into {out}; choose a directory such as _site")
    if out.exists():
        if not out.is_dir():
            raise BuildError(f"{out} is not a directory")
        if any(out.iterdir()) and not (out / "reports" / "index.json").is_file():
            raise BuildError(f"{out} is not empty and does not hold a previous site build")
        shutil.rmtree(out)
    shutil.copytree(SITE, out)
    return out


def check_privacy(out: Path) -> None:
    """Fail when a generated file names a local path of the machine that built it."""
    needles = {str(ROOT)}
    if (home := Path.home()) != Path(home.anchor):
        needles.add(str(home))
    generated = [*out.glob("reports/**/*"), out / "perf.json", out / "try.json"]
    for path in generated:
        if path.suffix in {".html", ".json", ".md"} and path.is_file():
            text = path.read_text(encoding="utf-8")
            for needle in needles:
                if needle in text:
                    raise BuildError(f"{path.relative_to(out)} contains the local path {needle}")


def configure_demo(out: Path, origin: str) -> None:
    """Pin the public excerpt service to one origin. No arbitrary URLs in Pages."""
    if not origin:
        return
    if len(origin) > 260 or not re.fullmatch(
        r"(?:https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}"
        r"|http://127\.0\.0\.1:8792)",
        origin,
    ):
        raise BuildError("Demo gateway must be an HTTPS origin or the loopback test server")
    page = out / "index.html"
    html = page.read_text(encoding="utf-8")
    key = 'name="hulansiao-demo" content=""'
    csp = "connect-src 'self'"
    if html.count(key) != 1 or html.count(csp) != 1:
        raise BuildError("Cannot locate the demo configuration and CSP")
    html = html.replace(key, f'name="hulansiao-demo" content="{origin}"')
    page.write_text(html.replace(csp, f"{csp} {origin}/v1/demo/"), encoding="utf-8")


def build(
    out: Path,
    *,
    pyodide_dir: Path | None = None,
    wheel: Path | None = None,
    bench_runs: int = 10,
    bench_warmup: int = 2,
    browser_checker: bool = True,
    demo_origin: str = "",
) -> Path:
    out = prepare_out(out)
    configure_demo(out, demo_origin)
    write_demos(out, benchmarks=bool(bench_runs))
    if bench_runs:
        write_perf(out, runs=bench_runs, warmup=bench_warmup)
    if browser_checker:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from scripts.browser_ocr import write_ocr_assets

        write_ocr_assets(out)
        pypi = pypi_artifacts(PYPI_WHEELS, (ROOT / "uv.lock").read_text(encoding="utf-8"))
        manifest = write_browser_checker(out, pyodide_dir=pyodide_dir, wheel=wheel, pypi=pypi)
        print(f"in-browser checker: {manifest['download_bytes']} bytes to download")
    else:
        write_json(out / "try.json", {"version": __version__, "included": False})
    check_privacy(out)
    print(f"site written to {out}")
    return out


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--demo-origin", default=os.environ.get("HULANSIAO_DEMO_GATEWAY", ""))
    parser.add_argument("--out", type=Path, default=ROOT / "_site", help="output directory")
    parser.add_argument(
        "--pyodide-dir",
        type=Path,
        help=f"local Pyodide {PYODIDE.version} files (e.g. node_modules/pyodide) to copy "
        "instead of downloading; package wheels missing there are downloaded",
    )
    parser.add_argument(
        "--wheel", type=Path, help="ship this hulansiao wheel instead of building one"
    )
    parser.add_argument(
        "--bench-runs", type=int, default=10, help="timed runs per perf.json row; 0 leaves it out"
    )
    parser.add_argument("--bench-warmup", type=int, default=2, help="untimed runs before timing")
    parser.add_argument(
        "--no-browser-checker",
        action="store_true",
        help="leave out the in-browser checker (no wheels/ or pyodide/; try.json says so)",
    )
    args = parser.parse_args(argv)
    if args.bench_runs < 0 or args.bench_warmup < 0:
        parser.error("--bench-runs and --bench-warmup must be at least 0")
    if args.pyodide_dir is not None and not args.pyodide_dir.is_dir():
        parser.error(f"--pyodide-dir {args.pyodide_dir} is not a directory")
    if args.wheel is not None and not args.wheel.is_file():
        parser.error(f"--wheel {args.wheel} is not a file")
    try:
        build(
            args.out,
            pyodide_dir=args.pyodide_dir,
            wheel=args.wheel,
            bench_runs=args.bench_runs,
            bench_warmup=args.bench_warmup,
            browser_checker=not args.no_browser_checker,
            demo_origin=args.demo_origin,
        )
    except BuildError as error:
        print(f"build_site: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
