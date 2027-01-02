"""scripts/install.sh under /bin/sh: option checks, the dry-run plan and a real install.

The real install resolves dependencies from PyPI, so it is a `live` test; CI also runs the
script against the freshly built wheel in its own job.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from hulansiao import __version__

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "install.sh"


def isolated(tmp_path: Path, *, offline: bool = True) -> dict[str, str]:
    """uv tool and systemd unit locations inside tmp_path; offline unless a test is live."""
    env = {
        **os.environ,
        "UV_TOOL_DIR": str(tmp_path / "tools"),
        "UV_TOOL_BIN_DIR": str(tmp_path / "bin"),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "NO_COLOR": "1",
    }
    if offline:
        env["UV_OFFLINE"] = "1"
    return env


def install(tmp_path: Path, *args: str, offline: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/sh", str(SCRIPT), *args],
        env=isolated(tmp_path, offline=offline),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--port", "0"], "--port must be a number between 1 and 65535"),
        (["--port", "http"], "--port must be a number between 1 and 65535"),
        (["--extras", "ocr;touch x"], "--extras takes a comma-separated list"),
        (["--ref"], "--ref needs a value"),
        (["--wheel", "missing.whl"], "wheel not found: missing.whl"),
    ],
)
def test_bad_options_are_refused(tmp_path: Path, args: list[str], message: str) -> None:
    result = install(tmp_path, *args)
    assert result.returncode == 1
    assert message in result.stderr


def test_unknown_option_prints_usage(tmp_path: Path) -> None:
    result = install(tmp_path, "--frobnicate")
    assert result.returncode == 2
    assert "unknown option: --frobnicate" in result.stderr
    assert "--service" in result.stdout


def test_dry_run_shows_the_plan_and_changes_nothing(tmp_path: Path) -> None:
    result = install(tmp_path, "--dry-run", "--service", "--port", "8799", "--extras", "ocr")
    assert result.returncode == 0, result.stderr
    out = result.stdout
    spec = f"hulansiao[ocr] @ git+https://github.com/TED-H-com/hulansiao@v{__version__}"
    assert f"+ uv tool install --force --python 3.12 {spec}" in out
    assert f"ExecStart={tmp_path / 'bin' / 'hulansiao'} serve --host 127.0.0.1 --port 8799" in out
    assert "+ systemctl --user enable hulansiao.service" in out
    assert "+ systemctl --user restart hulansiao.service" in out
    assert "WantedBy=default.target" in out
    assert not (tmp_path / "config").exists()
    assert not (tmp_path / "tools").exists()


@pytest.mark.live
@pytest.mark.slow
def test_installs_the_built_wheel_and_uninstalls(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    assert uv, "uv must be on PATH to build the wheel"
    dist = tmp_path / "dist"
    subprocess.run(
        [uv, "build", "--wheel", "--out-dir", str(dist), str(ROOT)],
        env=isolated(tmp_path),
        capture_output=True,
        check=True,
        timeout=300,
    )
    (wheel,) = dist.glob("hulansiao-*.whl")

    result = install(tmp_path, "--wheel", str(wheel), offline=False)
    assert result.returncode == 0, result.stderr
    assert f"hulansiao {__version__}" in result.stdout
    binary = tmp_path / "bin" / "hulansiao"
    version = subprocess.run(
        [str(binary), "--version"], capture_output=True, text=True, check=True, timeout=60
    )
    assert version.stdout.strip() == f"hulansiao {__version__}"

    removed = install(tmp_path, "--uninstall")
    assert removed.returncode == 0, removed.stderr
    assert not binary.exists()
