# Fixture 4: paper with an invented and a misquoted reference

`paper.pdf` is written by `citation_fixture_paper()` in `tests/hulansiao_testkit/pdfs.py`
(byte for byte; `tests/regression/test_fixture_paper_citations.py` checks that the committed
file still matches). Regenerate it with:

    uv run --frozen python tests/hulansiao_testkit/pdfs.py

Contents (two pages, text layer only):

- Authors, lab and the SparseGate model are fictional ("Northfold Institute for Language
  Systems (fictional)").
- Reference [1] carries the DOI `10.99999/jnsm.2019.0312` and a title that no index knows.
  The `10.99999` prefix is not assigned to any registrant; the Local Mock Upstream answers
  404 for it, as the real Crossref, OpenAlex and Semantic Scholar APIs do for unknown DOIs.
- Reference [2] is the real preprint arXiv:1706.03762 ("Attention Is All You Need"). The
  paper cites it for "Transformer models rely on recurrence and convolutions", the opposite
  of its abstract ("dispensing with recurrence and convolutions entirely"). The abstract the
  mock serves is arXiv's own metadata, released under CC0 1.0
  (https://export.arxiv.org/api/query?id_list=1706.03762).
- Reference [3] is a fictional work (`10.99999/flrt.2021.0014`) the Local Mock Upstream
  knows; it is cited for what its abstract says.
- The results section overclaims: "best result reported to date" and "significant
  (p < 0.05)" from a single training run with no baseline, variance or named test.

Expected engine result against the mock: [1] FABRICATED_OR_ANACHRONISM (external lookup,
confidence 0.95, label HALLUCINATED_CITATIONS), [2] CONTRADICTED_BY_SOURCE (probabilistic,
citation laundering), [3] verified, and three overclaim findings.
