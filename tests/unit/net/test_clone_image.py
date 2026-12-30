"""The Docker image can clone the repositories it is asked to audit.

GitCloner runs the git binary, whose https transport needs the CA certificates, and the
python slim base image has no git. The web app the image starts takes repositories by URL
only, so without git every repository audit there ends in "git is not installed". Building
the image needs network access; this test reads the Dockerfile instead.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Final

DOCKERFILE: Final = Path(__file__).resolve().parents[3] / "Dockerfile"


def runtime_stage(text: str) -> str:
    """The instructions of the last stage (the image that runs), continuation lines joined."""
    joined = re.sub(r"\\\n", " ", text)
    return re.split(r"(?m)^FROM\s", joined)[-1]


def apt_packages(stage: str) -> set[str]:
    """The packages named by the `apt-get install` commands of a stage."""
    packages: set[str] = set()
    for command in re.findall(r"apt-get install([^&;|\n]*)", stage):
        packages.update(word for word in command.split() if not word.startswith("-"))
    return packages


def test_the_image_installs_git_and_the_certificates_its_https_clones_need() -> None:
    stage = runtime_stage(DOCKERFILE.read_text(encoding="utf-8"))
    assert {"git", "ca-certificates"} <= apt_packages(stage), apt_packages(stage)
    assert "--no-install-recommends" in stage
    assert "rm -rf /var/lib/apt/lists/*" in stage
