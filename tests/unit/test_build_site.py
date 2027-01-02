"""scripts/build_site.py: the demo reports, the index the page renders and the in-browser
checker's files. The checker tests use a fictional Pyodide release served by a fake in place
of the npm registry, the Pyodide CDN and PyPI, so nothing here touches the network."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import subprocess
import tarfile
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from hulansiao import __version__
from hulansiao.browser import MAX_DECK_BYTES
from hulansiao.core.models import Severity, TargetKind
from hulansiao.report.labels import SEVERITY_LABELS
from hulansiao_testkit.scripts import load_script

if TYPE_CHECKING:
    from scripts import build_site
else:
    build_site = load_script("build_site")

ENTRY_KEYS = {
    "id",
    "kind",
    "title",
    "summary",
    "score",
    "band",
    "findings",
    "report",
    "card",
    "json",
    "markdown",
}
FILE_KEYS = ("report", "card", "json", "markdown")
ULID = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")
CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("site") / "out"
    return build_site.build(out, bench_runs=0, browser_checker=False)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def index_entries(site: Path) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = read_json(site / "reports" / "index.json")["reports"]
    return entries


def tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


# --------------------------------------------------------------------------- demo reports


def test_index_lists_every_demo_in_order(site: Path) -> None:
    index = read_json(site / "reports" / "index.json")
    assert index["version"] == __version__
    assert index["generated_at"] == "2026-12-30"
    assert [entry["id"] for entry in index["reports"]] == [d.id for d in build_site.DEMOS]
    for entry in index["reports"]:
        assert set(entry) == ENTRY_KEYS
        assert re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", entry["id"])
        for key in ("title", "summary"):
            assert set(entry[key]) == {"en", "zh-TW"}
            assert all(isinstance(text, str) and text.strip() for text in entry[key].values())


def test_index_links_are_relative_files_of_the_site(site: Path) -> None:
    for entry in index_entries(site):
        for key in FILE_KEYS:
            link = entry[key]
            assert not re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:|[/\\]", link), link
            assert ".." not in Path(link).parts, link
            assert link.startswith(f"reports/{entry['id']}/"), link
            assert (site / link).is_file(), link


def test_index_restates_each_report(site: Path) -> None:
    for entry in index_entries(site):
        report = read_json(site / entry["json"])
        assert entry["kind"] == report["target"]["kind"]
        assert entry["score"] == report["score"]["value"]
        assert entry["band"] == report["score"]["band"]
        assert entry["findings"] == len(report["findings"])
        kind_en, kind_zh = build_site.KIND_LABELS[TargetKind(report["target"]["kind"])]
        title = build_site.shorten(report["title"])
        assert entry["title"] == {"en": f"{kind_en}: {title}", "zh-TW": f"{kind_zh}：{title}"}


def test_summaries_use_only_numbers_from_the_report(site: Path) -> None:
    for entry in index_entries(site):
        report = read_json(site / entry["json"])
        en, zh = entry["summary"]["en"], entry["summary"]["zh-TW"]
        counts = Counter(Severity(finding["severity"]) for finding in report["findings"])
        total = len(report["findings"])
        assert f"{total} finding" in en
        assert f"共 {total} 項發現" in zh
        allowed = {str(total)}
        for severity, count in counts.items():
            label_en, label_zh = SEVERITY_LABELS[severity]
            assert f"{count} {label_en.lower()}" in en
            assert f"{label_zh} {count} 項" in zh
            allowed.add(str(count))
        for floor in report["score"]["floors"]:
            assert f"keeps the score at {floor['floor']:.0f} or more" in en
            assert f"分數至少為 {floor['floor']:.0f}" in zh
            allowed.add(f"{floor['floor']:.0f}")
        top = build_site.shorten(report["findings"][0]["title"], 140) if total else ""
        assert top in en
        assert top in zh
        numbers = set(re.findall(r"\d+(?:[.,]\d+)*", en.replace(top, "")))
        assert numbers <= allowed, entry["id"]


def test_demo_reports_are_dated_reproducible_and_carry_no_local_path(site: Path) -> None:
    ids = []
    for demo, entry in zip(build_site.DEMOS, index_entries(site), strict=True):
        report = read_json(site / entry["json"])
        assert report["started_at"] == "2026-12-30T09:00:00Z"
        assert report["stages"] == []
        assert report["notices"][-1] == build_site.DEMO_NOTICE
        assert report["target"]["raw"] == demo.path
        assert ULID.fullmatch(report["id"])
        millis = 0
        for char in report["id"][:10]:
            millis = millis * 32 + CROCKFORD.index(char)
        assert millis == int(build_site.AUDIT_TIME.timestamp() * 1000)
        ids.append(report["id"])
        for name in ("hulan-report.html", "hulan-report.md"):
            text = (site / "reports" / demo.id / name).read_text(encoding="utf-8")
            assert report["id"] in text
            assert str(build_site.ROOT) not in text
            assert "hulansiao-demo-" not in text  # the scratch directory of a built input
    assert len(set(ids)) == len(ids)


def test_rebuilding_writes_identical_files(site: Path, tmp_path: Path) -> None:
    again = build_site.build(tmp_path / "again", bench_runs=0, browser_checker=False)
    first, second = tree(site), tree(again)
    assert sorted(first) == sorted(second)
    changed = [name for name in first if first[name] != second[name]]
    assert changed == []


# --------------------------------------------------------------------------- the page


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []
        self.ids: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name == "id" and value:
                self.ids.add(value)
            if name in {"href", "src"} and value:
                self.links.append(value)


def test_page_links_only_to_shipped_files_anchors_or_https(site: Path) -> None:
    parser = _Links()
    parser.feed((site / "index.html").read_text(encoding="utf-8"))
    assert {"styles.css", "app.js", "try.js", "favicon.svg"} <= set(parser.links)
    for link in parser.links:
        if link.startswith("#"):
            assert link[1:] in parser.ids, link
        elif re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", link):
            assert link.startswith("https://"), link
        else:
            assert not link.startswith(("/", "\\")), link
            assert (site / link).is_file(), link
    assert (site / "try-worker.mjs").is_file()


def test_build_without_the_checker_says_so(site: Path) -> None:
    assert read_json(site / "try.json") == {"version": __version__, "included": False}
    assert not (site / "pyodide").exists()
    assert not (site / "wheels").exists()
    assert not (site / "perf.json").exists()
    assert read_json(site / "reports" / "index.json")["benchmarks"] is False


# --------------------------------------------------------------------------- output directory


@pytest.mark.parametrize("where", ["checkout", "site", "parent", "inside-site"])
def test_prepare_out_refuses_the_checkout(where: str) -> None:
    out = {
        "checkout": build_site.ROOT,
        "site": build_site.SITE,
        "parent": build_site.ROOT.parent,
        "inside-site": build_site.SITE / "nested",
    }[where]
    with pytest.raises(build_site.BuildError, match="refusing to build into"):
        build_site.prepare_out(out)


def test_prepare_out_leaves_other_directories_alone(tmp_path: Path) -> None:
    notes = tmp_path / "notes.txt"
    notes.write_text("keep me", encoding="utf-8")
    with pytest.raises(build_site.BuildError, match="not empty"):
        build_site.prepare_out(tmp_path)
    with pytest.raises(build_site.BuildError, match="not a directory"):
        build_site.prepare_out(notes)
    assert notes.read_text(encoding="utf-8") == "keep me"


def test_prepare_out_replaces_a_previous_build(tmp_path: Path) -> None:
    out = tmp_path / "out"
    (out / "reports").mkdir(parents=True)
    (out / "reports" / "index.json").write_text("{}", encoding="utf-8")
    (out / "stale.txt").write_text("old", encoding="utf-8")
    assert build_site.prepare_out(out) == out.resolve()
    assert not (out / "stale.txt").exists()
    assert (out / "index.html").is_file()


@pytest.mark.parametrize("where", ["checkout", "home"])
def test_check_privacy_rejects_local_paths(tmp_path: Path, where: str) -> None:
    needle = build_site.ROOT if where == "checkout" else Path.home()
    if needle == Path(needle.anchor):
        pytest.skip("the home directory is the file-system root here")
    report = tmp_path / "reports" / "demo" / "hulan-report.md"
    report.parent.mkdir(parents=True)
    report.write_text("Audited deck.pptx\n", encoding="utf-8")
    build_site.check_privacy(tmp_path)
    report.write_text(f"Audited {needle / 'deck.pptx'}\n", encoding="utf-8")
    with pytest.raises(build_site.BuildError, match="contains the local path"):
        build_site.check_privacy(tmp_path)


@dataclass
class FakeBench:
    """Stands in for the scripts/bench.py subprocess and records what it was asked to time."""

    returncode: int = 0
    targets: list[Path] = field(default_factory=list)
    existed: list[bool] = field(default_factory=list)
    argv: list[str] = field(default_factory=list)

    def __call__(self, command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        self.argv = command
        self.targets = [Path(arg) for arg in command[2 : command.index("--runs")]]
        self.existed = [target.exists() for target in self.targets]
        table = "| Measurement | Runs | Median | Range |"
        return subprocess.CompletedProcess(command, self.returncode, table, "boom")


def test_perf_times_every_demo_input(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bench = FakeBench()
    monkeypatch.setattr(build_site, "subprocess", SimpleNamespace(run=bench))
    build_site.write_perf(tmp_path, runs=3, warmup=1)
    assert [t.name for t in bench.targets] == [Path(d.path).name for d in build_site.DEMOS]
    assert all(bench.existed), "every input exists while the benchmark runs"
    built = [t for t, d in zip(bench.targets, build_site.DEMOS, strict=True) if d.build]
    assert built, "fixture 3 is built for the benchmark"
    assert not any(t.exists() for t in built), "built inputs are removed afterwards"
    perf = str(tmp_path / "perf.json")
    assert bench.argv[-6:] == ["--runs", "3", "--warmup", "1", "--json", perf]


def test_perf_reports_a_failed_benchmark(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(build_site, "subprocess", SimpleNamespace(run=FakeBench(returncode=1)))
    with pytest.raises(build_site.BuildError, match=re.escape("bench.py failed:\nboom")):
        build_site.write_perf(tmp_path, runs=1, warmup=0)


def test_main_reports_build_errors(capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["--out", str(build_site.ROOT), "--bench-runs", "0", "--no-browser-checker"]
    assert build_site.main(argv) == 1
    assert "refusing to build into" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [["--bench-runs", "-1"], ["--pyodide-dir", "missing-dir"], ["--wheel", "missing.whl"]],
)
def test_main_rejects_bad_options(tmp_path: Path, argv: list[str]) -> None:
    argv = [str(tmp_path / arg) if arg.startswith("missing") else arg for arg in argv]
    with pytest.raises(SystemExit) as raised:
        build_site.main(argv)
    assert raised.value.code == 2


# --------------------------------------------------------------------------- in-browser checker

RUNTIME = {
    "pyodide.mjs": b"export async function loadPyodide() {}\n",
    "pyodide.asm.mjs": b"// fictional runtime\n",
    "pyodide.asm.wasm": b"\x00asm\x01\x00\x00\x00",
    "python_stdlib.zip": b"PK\x05\x06" + bytes(18),
}
#: lock key -> (wheel file name, dependencies as the lock spells them)
PACKAGES = {
    "micropip": ("micropip-0.1.0-py3-none-any.whl", []),
    "pydantic": ("pydantic-2.0.0-py3-none-any.whl", ["pydantic_core", "Typing-Extensions"]),
    "pydantic-core": ("pydantic_core-2.0.0-cp314-cp314-wasm32.whl", ["typing-extensions"]),
    "typing-extensions": ("typing_extensions-4.0.0-py3-none-any.whl", []),
    "lxml": ("lxml-6.0.0-cp314-cp314-wasm32.whl", []),
    "numpy": ("numpy-2.0.0-cp314-cp314-wasm32.whl", []),
}
SHIPPED_PACKAGES = ("micropip", "pydantic", "pydantic-core", "typing-extensions", "lxml")
PYPI_NAME = "fictional_xlsx-1.0.0-py3-none-any.whl"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def wheel_bytes(name: str) -> bytes:
    return f"fictional wheel {name}\n".encode()


@dataclass
class Upstream:
    """The npm registry, the Pyodide CDN and PyPI for one fictional release."""

    files: dict[str, bytes]
    fetched: list[str] = field(default_factory=list)

    def fetch(self, url: str) -> bytes:
        self.fetched.append(url)
        if url not in self.files:
            raise build_site.BuildError(f"could not download {url}: HTTP 404")
        return self.files[url]


@dataclass(frozen=True)
class Sources:
    release: build_site.PyodideRelease
    upstream: Upstream
    pypi: list[build_site.Artifact]
    wheel: Path
    #: every file the checker ships under pyodide/ or wheels/, by name
    files: dict[str, bytes]


def lock_bytes() -> bytes:
    packages = {
        key: {"name": key, "file_name": name, "sha256": sha256(wheel_bytes(name)), "depends": deps}
        for key, (name, deps) in PACKAGES.items()
    }
    return json.dumps({"info": {"version": "0.0.1"}, "packages": packages}).encode()


def tarball(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in {**files, "README.md": b"# fictional\n"}.items():
            info = tarfile.TarInfo(f"package/{name}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def hulansiao_wheel(directory: Path, *, version: str = __version__, browser: bool = True) -> Path:
    path = directory / f"hulansiao-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("hulansiao/__init__.py", "")
        if browser:
            archive.writestr("hulansiao/browser.py", "")
    return path


@pytest.fixture
def sources(tmp_path: Path) -> Sources:
    runtime = {**RUNTIME, build_site.LOCK_FILE: lock_bytes()}
    package = tarball(runtime)
    integrity = base64.b64encode(hashlib.sha512(package).digest()).decode("ascii")
    release = build_site.PyodideRelease(
        version="0.0.1",
        tarball="https://registry.example.org/pyodide/-/pyodide-0.0.1.tgz",
        tarball_integrity=f"sha512-{integrity}",
        cdn="https://cdn.example.org/pyodide/v0.0.1/full/",
        files={name: sha256(data) for name, data in runtime.items()},
        packages=("micropip", "pydantic", "lxml"),
    )
    wheels = {name: wheel_bytes(name) for name, _ in PACKAGES.values()}
    pypi_url = f"https://files.example.org/packages/{PYPI_NAME}"
    upstream = Upstream(
        {
            release.tarball: package,
            pypi_url: wheel_bytes(PYPI_NAME),
            **{release.cdn + name: data for name, data in wheels.items()},
        }
    )
    pypi = [build_site.Artifact(PYPI_NAME, pypi_url, sha256(wheel_bytes(PYPI_NAME)))]
    shipped = {PACKAGES[key][0]: wheels[PACKAGES[key][0]] for key in SHIPPED_PACKAGES}
    wheel_dir = tmp_path / "dist"
    wheel_dir.mkdir()
    return Sources(
        release=release,
        upstream=upstream,
        pypi=pypi,
        wheel=hulansiao_wheel(wheel_dir),
        files={**runtime, **shipped, PYPI_NAME: wheel_bytes(PYPI_NAME)},
    )


def local_copy(sources: Sources, directory: Path, *, leave_out: tuple[str, ...] = ()) -> Path:
    directory.mkdir()
    for name, data in sources.files.items():
        if name not in leave_out:
            (directory / name).write_bytes(data)
    return directory


def write_checker(
    sources: Sources, out: Path, pyodide_dir: Path | None = None
) -> dict[str, object]:
    out.mkdir(exist_ok=True)
    return build_site.write_browser_checker(
        out,
        pyodide_dir=pyodide_dir,
        wheel=sources.wheel,
        pypi=sources.pypi,
        release=sources.release,
        fetch=sources.upstream.fetch,
    )


def test_checker_from_the_npm_tarball_and_the_cdn(sources: Sources, tmp_path: Path) -> None:
    out = tmp_path / "out"
    manifest = write_checker(sources, out)

    release = sources.release
    assert sorted(sources.upstream.fetched) == sorted(
        [release.tarball, sources.pypi[0].url]
        + [release.cdn + PACKAGES[key][0] for key in SHIPPED_PACKAGES]
    )
    pyodide = {path.name: path.read_bytes() for path in (out / "pyodide").iterdir()}
    notice = pyodide.pop("NOTICE.txt").decode()
    assert "Mozilla Public License 2.0" in notice
    assert "Pyodide 0.0.1" in notice
    assert "numpy-2.0.0-cp314-cp314-wasm32.whl" not in pyodide
    wheels = {path.name: path.read_bytes() for path in (out / "wheels").iterdir()}
    assert wheels == {
        sources.wheel.name: sources.wheel.read_bytes(),
        PYPI_NAME: sources.files[PYPI_NAME],
    }
    assert {**pyodide, PYPI_NAME: wheels[PYPI_NAME]} == sources.files

    assert manifest == read_json(out / "try.json")
    assert manifest["version"] == __version__
    assert manifest["included"] is True
    assert manifest["max_deck_bytes"] == MAX_DECK_BYTES
    assert manifest["pyodide"] == {
        "version": "0.0.1",
        "url": "pyodide/",
        "packages": ["micropip", "pydantic", "lxml"],
    }
    assert manifest["download_bytes"] == sum(map(len, [*pyodide.values(), *wheels.values()]))
    expected_wheels = []
    for name in (sources.wheel.name, PYPI_NAME):
        digest = base64.b64encode(hashlib.sha256(wheels[name]).digest()).decode("ascii")
        expected_wheels.append(
            {
                "name": name,
                "url": f"wheels/{name}",
                "bytes": len(wheels[name]),
                "integrity": f"sha256-{digest}",
            }
        )
    assert manifest["wheels"] == expected_wheels


def test_checker_from_a_local_directory_downloads_nothing(sources: Sources, tmp_path: Path) -> None:
    local = local_copy(sources, tmp_path / "local")
    write_checker(sources, tmp_path / "out", local)
    assert sources.upstream.fetched == []
    shipped = {path.name for path in (tmp_path / "out").rglob("*") if path.is_file()}
    assert set(sources.files) <= shipped


def test_checker_downloads_only_what_the_local_directory_lacks(
    sources: Sources, tmp_path: Path
) -> None:
    missing = PACKAGES["lxml"][0]
    local = local_copy(sources, tmp_path / "local", leave_out=(missing, PYPI_NAME))
    write_checker(sources, tmp_path / "out", local)
    assert sorted(sources.upstream.fetched) == sorted(
        [sources.release.cdn + missing, sources.pypi[0].url]
    )


@pytest.mark.parametrize(
    ("tampered", "message"),
    [
        ("tarball", "sha512 integrity is"),
        ("cdn-wheel", "SHA-256 is"),
        ("pypi-wheel", "SHA-256 is"),
    ],
)
def test_checker_refuses_downloads_that_do_not_match_their_digest(
    sources: Sources, tmp_path: Path, tampered: str, message: str
) -> None:
    url = {
        "tarball": sources.release.tarball,
        "cdn-wheel": sources.release.cdn + PACKAGES["pydantic"][0],
        "pypi-wheel": sources.pypi[0].url,
    }[tampered]
    sources.upstream.files[url] += b"tampered"
    with pytest.raises(build_site.BuildError, match=message):
        write_checker(sources, tmp_path / "out")


@pytest.mark.parametrize("name", ["pyodide.asm.wasm", build_site.LOCK_FILE, "micropip"])
def test_checker_refuses_local_files_that_do_not_match_their_digest(
    sources: Sources, tmp_path: Path, name: str
) -> None:
    local = local_copy(sources, tmp_path / "local")
    file_name = PACKAGES[name][0] if name in PACKAGES else name
    (local / file_name).write_bytes(b"tampered")
    with pytest.raises(build_site.BuildError, match="SHA-256 is"):
        write_checker(sources, tmp_path / "out", local)


def test_checker_needs_the_whole_runtime_in_a_local_directory(
    sources: Sources, tmp_path: Path
) -> None:
    local = local_copy(sources, tmp_path / "local", leave_out=("pyodide.asm.wasm",))
    with pytest.raises(build_site.BuildError, match=r"pyodide\.asm\.wasm is missing"):
        write_checker(sources, tmp_path / "out", local)
    assert sources.upstream.fetched == []


def test_package_closure_follows_each_dependency_once() -> None:
    lock = {
        "packages": {
            "a": {"depends": ["B_Pkg"]},
            "b-pkg": {"depends": ["a", "c"]},
            "c": {"depends": []},
            "unused": {"depends": []},
        }
    }
    assert build_site.package_closure(lock, ["a"]) == ["a", "b-pkg", "c"]
    with pytest.raises(build_site.BuildError, match="has no package missing"):
        build_site.package_closure(lock, ["missing"])
    with pytest.raises(build_site.BuildError, match="has no packages table"):
        build_site.package_closure({}, ["a"])


def test_pypi_wheels_are_the_ones_uv_lock_pins() -> None:
    lock_text = (build_site.ROOT / "uv.lock").read_text(encoding="utf-8")
    artifacts = build_site.pypi_artifacts(build_site.PYPI_WHEELS, lock_text)
    assert "pypdf" in build_site.PYPI_WHEELS
    assert len(artifacts) == len(build_site.PYPI_WHEELS)
    for name, artifact in zip(build_site.PYPI_WHEELS, artifacts, strict=True):
        assert artifact.name.startswith(name.replace("-", "_") + "-")
        assert artifact.name.endswith("-none-any.whl")
        assert artifact.url.startswith("https://files.pythonhosted.org/")
        assert artifact.url.endswith("/" + artifact.name)
        assert re.fullmatch(r"[0-9a-f]{64}", artifact.sha256)


@pytest.mark.parametrize(
    ("wheels", "message"),
    [
        ("", "pins 0 pure-Python wheels"),
        (
            '{ url = "https://files.example.org/x-1-py3-none-any.whl", hash = "md5:00" }',
            "gives a md5 digest",
        ),
        (
            (
                '{ url = "https://files.example.org/x-1-py2-none-any.whl", hash = "sha256:00" },'
                '{ url = "https://files.example.org/x-1-py3-none-any.whl", hash = "sha256:00" }'
            ),
            "pins 2 pure-Python wheels",
        ),
    ],
)
def test_pypi_wheels_need_one_sha256_pinned_wheel(wheels: str, message: str) -> None:
    lock_text = f'[[package]]\nname = "x"\nversion = "1"\nwheels = [{wheels}]\n'
    with pytest.raises(build_site.BuildError, match=message):
        build_site.pypi_artifacts(["x"], lock_text)
    with pytest.raises(build_site.BuildError, match=r"not in uv\.lock"):
        build_site.pypi_artifacts(["y"], lock_text)


def test_the_hulansiao_wheel_must_be_this_checkout_with_the_facade(tmp_path: Path) -> None:
    good = hulansiao_wheel(tmp_path)
    assert build_site.hulansiao_wheel(good, tmp_path) == good
    old = tmp_path / "old"
    old.mkdir()
    with pytest.raises(build_site.BuildError, match="not hulansiao-"):
        build_site.hulansiao_wheel(hulansiao_wheel(old, version="0.0.0"), tmp_path)
    bare = tmp_path / "bare"
    bare.mkdir()
    with pytest.raises(build_site.BuildError, match=r"no hulansiao/browser\.py"):
        build_site.hulansiao_wheel(hulansiao_wheel(bare, browser=False), tmp_path)


def test_downloads_are_https_only() -> None:
    with pytest.raises(build_site.BuildError, match="only https URLs"):
        build_site.download("http://files.example.org/x-1-py3-none-any.whl")


def test_integrity_strings_name_a_sha2_algorithm() -> None:
    with pytest.raises(build_site.BuildError, match="unsupported integrity algorithm 'md5'"):
        build_site.verify_integrity(b"data", "md5-AAAA", "x.tgz")


def test_the_pinned_release_has_what_the_worker_loads() -> None:
    release = build_site.PYODIDE
    worker = (build_site.SITE / "try-worker.mjs").read_text(encoding="utf-8")
    assert '"pyodide.mjs"' in worker
    assert "micropip" in worker
    assert {"pyodide.mjs", build_site.LOCK_FILE} <= set(release.files)
    assert "micropip" in release.packages
    assert all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in release.files.values())
    for url in (release.tarball, release.cdn):
        assert url.startswith("https://")
        assert release.version in url


@pytest.mark.parametrize(
    "origin",
    [
        "http://example.org",
        "https://someone@example.org",
        "https://demo.invalid/?key=secret",
        "https://demo.invalid/path",
        "https://demo.invalid; script-src *",
        "https://demo.example:8443",
    ],
)
def test_demo_rejects_non_origin_and_secrets(origin: str, tmp_path: Path) -> None:
    with pytest.raises(build_site.BuildError, match="HTTPS origin"):
        build_site.configure_demo(tmp_path, origin)
