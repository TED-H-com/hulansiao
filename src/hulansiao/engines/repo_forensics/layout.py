"""Path classification shared by the detectors: languages, tests, CI, auxiliary trees."""

from __future__ import annotations

import re
from typing import Final

#: Languages the AST detectors parse (tree-sitter grammar names).
LANGUAGES: Final[dict[str, str]] = {
    ".py": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
}
#: Source files of any language, used for inventory and test discovery.
CODE_SUFFIXES: Final = frozenset(
    {
        *LANGUAGES, ".pyi", ".go", ".rs", ".java", ".kt", ".kts", ".scala", ".rb", ".php",
        ".cs", ".fs", ".swift", ".m", ".mm", ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".ex",
        ".exs", ".erl", ".dart", ".lua", ".r", ".jl", ".clj", ".hs", ".ml", ".vue", ".svelte",
        ".sh", ".bash", ".ps1", ".zig", ".nim", ".sol",
    }
)  # fmt: skip
TEST_DIRS: Final = frozenset(
    {"test", "tests", "__tests__", "spec", "specs", "testing", "e2e", "unittests"}
)
AUX_DIRS: Final = frozenset(
    {
        "example", "examples", "sample", "samples", "demo", "demos", "doc", "docs",
        "documentation", "fixture", "fixtures", "testdata", "test_data", "mock", "mocks",
        "__mocks__", "__fixtures__", "stories", "storybook", "playground", "tutorial",
        "tutorials", "migrations",
    }
)  # fmt: skip
_TEST_NAME = re.compile(
    r"^(?:test_.+\.py|.+_test\.py|conftest\.py|.+\.(?:test|spec)\.[cm]?[jt]sx?|"
    r"(?:test[-_.]?setup|setup[-_.]?tests?|(?:jest|vitest)\.setup|test[-_]utils?)"
    r"\.[cm]?[jt]sx?|.+_test\.go|.+Tests?\.(?:java|kt|cs|swift)|.+_spec\.rb|test_.+\.rb)$",
    re.IGNORECASE,
)
_STORY_NAME = re.compile(r"\.(?:stories|story)\.[cm]?[jt]sx?$")
_README = re.compile(
    r"^readme(?:\.(?:md|markdown|mdown|rst|txt|adoc|org|textile))?$", re.IGNORECASE
)
_LICENCE = re.compile(r"^(?:licen[cs]e|copying|unlicense)(?:[.\-_][\w.\-]*)?$", re.IGNORECASE)

CI_FILES: Final[dict[str, str]] = {
    ".gitlab-ci.yml": "GitLab CI",
    ".travis.yml": "Travis CI",
    ".circleci/config.yml": "CircleCI",
    "azure-pipelines.yml": "Azure Pipelines",
    "bitbucket-pipelines.yml": "Bitbucket Pipelines",
    "Jenkinsfile": "Jenkins",
    ".drone.yml": "Drone",
    ".woodpecker.yml": "Woodpecker",
    "appveyor.yml": "AppVeyor",
    ".appveyor.yml": "AppVeyor",
    ".buildkite/pipeline.yml": "Buildkite",
    "cloudbuild.yaml": "Cloud Build",
}


def language_of(path: str) -> str | None:
    """tree-sitter language for a path, or None when no AST detector handles it."""
    if path.endswith(".d.ts"):
        return None
    dot = path.rfind(".")
    return LANGUAGES.get(path[dot:].lower()) if dot > path.rfind("/") else None


def is_code(path: str) -> bool:
    dot = path.rfind(".")
    return dot > path.rfind("/") and path[dot:].lower() in CODE_SUFFIXES


def is_test_path(path: str) -> bool:
    """Test code by directory (tests/, __tests__/, spec/) or by file name convention."""
    parts = path.split("/")
    if not is_code(path):
        return False
    return any(p.lower() in TEST_DIRS for p in parts[:-1]) or bool(_TEST_NAME.match(parts[-1]))


def is_auxiliary(path: str) -> bool:
    """Examples, docs, fixtures, mocks and stories: code that is allowed to be fake."""
    parts = path.split("/")
    return any(p.lower() in AUX_DIRS for p in parts[:-1]) or bool(_STORY_NAME.search(parts[-1]))


def ci_system(path: str) -> str | None:
    """The CI service a file configures, if any."""
    if path.startswith(".github/workflows/") and path.endswith((".yml", ".yaml")):
        return "GitHub Actions"
    if path.startswith(".woodpecker/") and path.endswith((".yml", ".yaml")):
        return "Woodpecker"
    return CI_FILES.get(path)


def is_readme(path: str) -> bool:
    return "/" not in path and bool(_README.match(path))


def is_licence(path: str) -> bool:
    return "/" not in path and bool(_LICENCE.match(path))
