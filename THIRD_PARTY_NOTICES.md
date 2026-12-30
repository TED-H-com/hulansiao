# Third-party notices

hulansiao is released under the [MIT License](LICENSE). This file lists the third-party
material that the repository, its release archives or its website pass on. Apart from the
packages the website's in-browser deck check serves (listed below), dependencies that `uv` or
`pip` install from PyPI are not redistributed by this project; CI checks their licences with
`scripts/license_check.py` (no GPL, AGPL or LGPL among the runtime dependencies).

## In the repository and the source archive

**Noto Sans CJK TC Regular, subset** —
`tests/fixtures/guru_25d_office/font/NotoSansCJKtc-Regular-subset.otf`.
© 2014-2021 Adobe (http://www.adobe.com/). Noto is a trademark of Google Inc. Licensed under
the SIL Open Font License, Version 1.1; the full licence is in
`tests/fixtures/guru_25d_office/font/OFL.txt`. Upstream: https://github.com/notofonts/noto-cjk.
It is subset to the glyphs that the test kit draws into the fictional guru-post fixture and is
not part of the installed package.

**Quotations in the AI tool registry** — `src/hulansiao/data/ai_tool_registry.yaml` holds
short verbatim quotations from vendors' documentation and announcements. Each one names its
source URL, the date it was last checked and, when the page shows one, its publication date,
and serves as the evidence for one dated fact. The quoted text remains its publishers'.

## On the website

The in-browser deck check on https://ted-h-com.github.io/hulansiao/ serves these files
unmodified, each checked against a pinned digest when the site is built:

| Component | Version | Licence | Source |
|---|---|---|---|
| Pyodide runtime | 314.0.8 | Mozilla Public License 2.0 | https://github.com/pyodide/pyodide |
| CPython standard library (in the Pyodide runtime) | 3.14 | Python Software Foundation License 2.0 | https://github.com/python/cpython |
| micropip | 0.11.1 | Mozilla Public License 2.0 | https://github.com/pyodide/micropip |
| pydantic | 2.12.5 | MIT | https://github.com/pydantic/pydantic |
| pydantic-core | 2.41.5 | MIT | https://github.com/pydantic/pydantic-core |
| annotated-types | 0.7.0 | MIT | https://github.com/annotated-types/annotated-types |
| typing-extensions | 4.15.0 | Python Software Foundation License 2.0 | https://github.com/python/typing_extensions |
| typing-inspection | 0.4.2 | MIT | https://github.com/pydantic/typing-inspection |
| lxml (with libxml2 and libxslt) | 6.1.3 | BSD-3-Clause (libxml2, libxslt: MIT) | https://github.com/lxml/lxml |
| openpyxl | 3.1.5 | MIT | https://foss.heptapod.net/openpyxl/openpyxl |
| et-xmlfile | 2.0.0 | MIT | https://foss.heptapod.net/openpyxl/et_xmlfile |

The Pyodide runtime also contains the other libraries that the Pyodide project compiles into
it, under the licences that project lists. Every wheel carries its own licence files in its
`.dist-info` directory, and the site's `pyodide/NOTICE.txt` points to the Pyodide sources.

## Services queried at run time

Apart from one arXiv record that the Local Mock Upstream serves (arXiv:1706.03762: the metadata
arXiv releases under CC0 1.0, with that work's OpenAlex and Semantic Scholar ids), hulansiao
does not bundle data from the services it queries. Findings based on a lookup link the record
they used. Replies from [Cofacts](https://cofacts.tw) are published under CC BY-SA 4.0, and
every finding that uses them says so. Media Bias/Fact Check ratings are not included; you point
`HULANSIAO_MBFC_CSV` at an export you are licensed to use.

## Design references

[docs/DEEP_REPO_AUDIT.md](docs/DEEP_REPO_AUDIT.md) records twelve open-source repositories that
were read while hulansiao was designed. None of their code, data or rule text is included:
every behaviour hulansiao took from them, such as trimming unbalanced closing brackets from
the end of a DOI, is an independent implementation with its own tests. A line-by-line
comparison of `src/`, `tests/`, `scripts/` and `site/` with the twelve repositories at the
commits listed there finds only shared idioms, such as XML namespace URIs.
