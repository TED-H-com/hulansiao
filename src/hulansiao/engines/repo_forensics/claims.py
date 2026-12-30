"""README claim grounding: whether the code backs what the README says the project does.

The README's title and opening paragraphs are its headline (CORE_THESIS); the sentences of its
feature, overview and architecture sections are supporting claims. Sentences about plans,
questions and instructions are not claims. Each claim is checked three ways:

* code it names in a code span (`Orchestrator.dispatch()`) is resolved to its definitions;
* capabilities whose absence is telling (AI models, agents, vector search, blockchain,
  quantum computing) are looked up as names in the code, imports of the libraries that
  provide them, and the files and API endpoints that use them;
* its other content words are stemmed and matched against the names of functions, methods
  and classes: a definition that shares two of them is taken as the code the sentence means.

Code found this way is implemented, hollow (a stub, hard-coded data or simulated work, as the
code stage reported) or neutral (interfaces, data classes), and it is dead when the
reachability stage found that no entry point reaches its module. A class is implemented when
one of its methods is, special methods included (a callable object works in `__call__`), but a
constructor that only keeps its arguments does no work: a class of such a constructor and
stubs is hollow. A claim is VERIFIED when implemented code that is not dead backs everything
it names, and UNVERIFIED_BOAST when the code it names is hollow or dead; names are a lexical
link, so both are PROBABILISTIC. A claim that names, in a code span, a function whose every
definition is a deterministic stub is FABRICATED_OR_ANACHRONISM: the README credits code that
does nothing. An interface declared the conventional way, a method that raises a
not-implemented error (or a class with one), is not: subclasses implement it, often in other
packages. A capability that is merely missing from the code is not evidence on its own (it may
ship as a binary, run as a service or live in another repository): it is reported only next to
hollow or dead code, and only when nearly all source files were parsed.

When every headline claim checked is unbacked, and the headline rests on at least two hollow
or dead definitions other than such interfaces (or on one and a headline capability missing
from the code), the report is labelled VAPORWARE and gets one summary finding. A README that
calls the project a prototype or a work in progress gets neither the label nor FABRICATED
verdicts. Status badges whose value is fixed in the image URL are README claims too (see
badges.py).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from functools import lru_cache
from typing import Final

from pydantic import JsonValue

from hulansiao.core.models import (
    Basis,
    EngineId,
    EvidenceAnchor,
    Finding,
    FindingTag,
    ImpactTier,
    ReportLabel,
    Verdict,
)
from hulansiao.core.text import agree, counted, split_sentences, truncate
from hulansiao.engines.base import make_finding
from hulansiao.engines.repo_forensics.badges import badge_findings
from hulansiao.engines.repo_forensics.codeindex import CodeIndex, FileFacts
from hulansiao.engines.repo_forensics.layout import is_auxiliary, is_code, is_test_path
from hulansiao.engines.repo_forensics.markdown import (
    Block,
    BlockKind,
    MarkdownDoc,
    parse_markdown,
    strip_inline,
)
from hulansiao.engines.repo_forensics.reach import Reach
from hulansiao.engines.repo_forensics.smells import CodeFindings
from hulansiao.engines.repo_forensics.snapshot import Snapshot
from hulansiao.engines.repo_forensics.syntax import (
    STUB_KINDS,
    BodyKind,
    ClassInfo,
    FunctionInfo,
)
from hulansiao.engines.repo_forensics.tree import RepoFile

#: Claim findings reported; headline claims and unbacked claims come first.
CAP_CLAIMS: Final = 12
#: Opening paragraphs and bullets of the README read as its headline.
INTRO_BLOCKS: Final = 3
#: Sentences read per paragraph or bullet.
SENTENCES_PER_BLOCK: Final = 4
#: Content words a function or class name must share with a sentence to be the code it means.
MIN_SHARED_STEMS: Final = 2
#: Share of the source files outside tests that must be parsed before missing code is reported.
MIN_PARSED_SHARE: Final = 0.8
#: Code anchors per finding and code locations named per explanation sentence.
CODE_ANCHORS: Final = 3
#: Hollow or dead definitions behind the headline before the report is labelled VAPORWARE
#: (one is enough when a headline capability is also missing from the code).
VAPORWARE_EVIDENCE: Final = 2
GROUNDED_CONFIDENCE: Final = 0.6
NAMED_GROUNDED_CONFIDENCE: Final = 0.7
PROVEN_HOLLOW_CONFIDENCE: Final = 0.75
HOLLOW_CONFIDENCE: Final = 0.65
DEAD_CONFIDENCE: Final = 0.7
FABRICATED_CONFIDENCE: Final = 0.9
VAPORWARE_CONFIDENCE: Final = 0.8
#: Confidence factor when the README itself says the project is unfinished.
DISCLOSED_FACTOR: Final = 0.75

_WORD = re.compile(r"[A-Z]?[a-z]+[0-9]*|[A-Z]+[0-9]*(?![a-z])|[0-9]+")
_CODE_SPAN = re.compile(r"`+([^`\n]+?)`+")
_SPAN_NAME = re.compile(r"^[A-Za-z_$][\w$]*(?:(?:\.|::|#)[A-Za-z_$][\w$]*)*(?:\([^()]*\))?$")
_SPAN_SPLIT = re.compile(r"\.|::|#")
_SUBTITLE = re.compile(r"\s*(?::|\s[-–—|]\s)\s*")
_TASK_BOX = re.compile(r"^\[([ xX])\]\s*")
_HEDGE = re.compile(
    r"(?i:\b(?:will|shall|would|could|might|planned|plans? to|coming soon|soon|roadmap|"
    r"upcoming|in progress|not yet|eventually|in the future|future (?:release|version)s?|"
    r"aims? to|goal is to|intends? to|intended to|hope to|todo|wip|tbd|experimental)\b)"
)
_INSTRUCTION = re.compile(
    r"(?i:^(?:install|see|read|check|clone|visit|join|follow|click|copy|note|download|star|"
    r"fork|contact|email|please|refer|learn|type|enter|edit|replace|set|configure|export|"
    r"register|call|import|implement|override|subclass|extend|define|write|pass|specify|add|"
    r"create|open|run|use|try|choose|pick|select|start|go|navigate|launch|paste|press|tap|"
    r"upload|connect|switch|ensure|make sure|do not|don't|if you|to (?:install|use|run|get|"
    r"build|start|try|set up)\b)\b|^(?:in|from|with|on|after|before|once|for)\b[^,]{0,40},"
    r"\s*(?:run|install|use|type|open|call|add|set|create|clone|copy|start|execute)\b)"
)
_DISCLOSURE = re.compile(
    r"(?i:\bwork[- ]in[- ]progress\b|\bWIP\b|\bunder (?:active |heavy )?development\b|"
    r"\bunder construction\b|"
    r"\bnot (?:yet )?(?:production[- ]ready|ready for production|implemented|functional|"
    r"feature[- ]complete|complete)\b|\bearly[- ](?:stage|alpha|access|prototype|preview)\b|"
    r"\bpre-?alpha\b|\bprototype\b|\bproof[- ]of[- ]concept\b|\bconcept only\b|\bmock-?up\b|"
    r"\bdemo only\b|\bfor demo(?:nstration)? purposes\b|\bthis is a demo\b|"
    r"\bsimulated (?:data|results|responses|trading|output)\b|"
    r"\bmock (?:data|responses|implementations?)\b|\bsample data\b|\bplaceholders?\b)"
)
_STATUS_SECTION = re.compile(
    r"(?i:\bstatus\b|disclaimer|caveat|\bwarning\b|\bnotes?\b|limitation|known issues|"
    r"project state|狀態|状态|注意|免責|免责)"
)
_CLAIM_SECTION = re.compile(
    r"(?i:feature|capabilit|highlight|what\b.*\bdoes|what(?:'s| is)\b|why\b|overview|about|"
    r"introduction|intro\b|key\b|benefit|how\b.*\bworks|under the hood|internals|"
    r"architecture|design|components?\b|core\b|concepts?\b|agents?\b|pipeline|workflow|"
    r"功能|特色|特性|亮點|亮点|簡介|简介|介紹|介绍|架構|架构)"
)
_SKIP_SECTION = re.compile(
    r"(?i:install|setup|set up|getting started|quick ?start|usage|example|tutorial|configur|"
    r"contribut|licen[cs]e|acknowledg|credit|thank|changelog|change log|release|history|"
    r"roadmap|todo|to-do|planned|future|faq|support|contact|sponsor|citation|cite\b|community|"
    r"security|conduct|disclaimer|author|maintainer|team\b|related|alternative|star history|"
    r"test|develop|deploy|docker|requirement|prerequisite|安裝|安装|使用|用法|範例|示例|貢獻|"
    r"贡献|授權|授权|路線|路线)"
)
_NEGATION = re.compile(r"(?i:\b(?:no|not|without|non|never|free of|instead of)[\s-]+(?:\w+\s+)?$)")
#: Names a code span may use for the language or its runtime rather than for the project.
_GENERIC_NAMES: Final = frozenset(
    {"main", "init", "start", "stop", "call", "self", "this", "test", "true", "false", "none",
     "null", "json", "yaml", "data", "config", "setup", "index", "default", "value", "name",
     "import", "require", "fetch", "print", "eval", "exec", "open", "input", "super", "async",
     "await", "yield", "return", "then", "catch", "console", "window", "document", "process",
     "module", "exports", "export", "string", "number", "boolean", "object", "array",
     "promise", "error", "symbol", "list", "dict", "tuple", "range", "type", "format",
     "filter", "reduce", "sorted", "apply", "bind", "parse", "stringify", "assert", "lambda",
     "class", "function"}
)  # fmt: skip
_STOP_TEXT: Final = """
    a about above across after again against all almost along also although always am among
    an and another any anyone anything are around as at away be because been before being
    below between both but by can cannot could did do does doing done down during each either
    else enough etc even ever every everything few for from further get gets getting give
    given gives go goes going got had has have having he her here hers him his how however i
    if in into is it its itself just keep let lets like make makes making many may me might
    more most much must my need needs never new no nor not now of off often on once one only
    onto or other others our ours out over own per please put quite rather really same see
    seem shall she should since so some something such than that the their them then there
    these they this those though through thus to too under until up upon us use used uses
    using very via want wants was way ways we well were what whatever when where whether which
    while who whom whose why will with within without would yet you your yours
    able ability abilities advanced amazing api apis app apps application applications auto
    automatic automatically automated based beautiful best better blazing built build builds
    class code complete completely comprehensive cutting data designed developer developers
    driven easy easily edge efficient efficiently effortless effortlessly end enterprise
    everyone experience extensible fast faster fastest feature features file files first
    flexible framework frameworks free full fully future grade great high highly innovative
    intelligent intuitive key latest leading level library libraries lightweight lot lots
    millions modern multi native next open optimized perfect performance platform platforms
    plug plugin plugins powerful powered production project projects provide provides
    providing quick quickly ready real reliable revolutionary robust scalable seamless
    seamlessly secure self service services simple simply smart software solution solutions
    source state support supports supported system systems team teams thing things thousands
    time times today tool toolkit tools top ultimate unique user users version world work
    works working
"""
_STOP: Final = frozenset(_STOP_TEXT.split())


class Status(StrEnum):
    GROUNDED = "grounded"  # implemented code that no finding says is dead
    DEAD = "dead"  # implemented code only in modules no entry point reaches
    HOLLOW = "hollow"  # only stubs, hard-coded data or simulated work
    ABSENT = "absent"  # no code at all for a capability whose absence is telling
    UNKNOWN = "unknown"  # only interfaces or data classes: not judged


_NEGATIVE: Final = frozenset({Status.DEAD, Status.HOLLOW, Status.ABSENT})
_CONCRETE: Final = frozenset({Status.DEAD, Status.HOLLOW})


class _State(StrEnum):
    REAL = "implemented"
    HOLLOW = "hollow"
    NEUTRAL = "neutral"


@dataclass(frozen=True)
class Concept:
    """A capability whose absence from the code is telling, and what implements it."""

    key: str
    label: str
    trigger: re.Pattern[str]
    looked_for: str
    words: frozenset[str] = frozenset()
    prefixes: tuple[str, ...] = ()
    libraries: frozenset[str] = frozenset()  # Python modules and npm packages; "x*" = prefix
    suffixes: tuple[str, ...] = ()
    filenames: frozenset[str] = frozenset()
    endpoints: re.Pattern[str] | None = None

    def mentioned_in(self, text: str) -> bool:
        return any(
            not _NEGATION.search(text[max(0, m.start() - 24) : m.start()])
            for m in self.trigger.finditer(text)
        )

    def named_in(self, names: Iterable[str]) -> bool:
        return any(w in self.words or w.startswith(self.prefixes) for w in names)

    def library(self, target: str) -> str | None:
        """The library of this concept that an import names, if any."""
        scoped = target.startswith("@")
        name = "/".join(target.split("/")[:2]) if scoped else target.split("/", 1)[0]
        parts = name.split(".")
        for i in range(len(parts), 0, -1):
            if ".".join(parts[:i]) in self.libraries:
                return ".".join(parts[:i])
        for entry in self.libraries:
            if entry.endswith("*") and name.startswith(entry[:-1]):
                return name
        return None


_AI_LIBRARIES: Final = frozenset(
    {"openai", "anthropic", "google.generativeai", "google.genai", "vertexai", "mistralai",
     "cohere", "groq", "together", "replicate", "transformers", "huggingface_hub",
     "sentence_transformers", "langchain*", "langgraph*", "llama_index*", "llamaindex",
     "litellm", "ollama", "vllm", "llama_cpp", "gpt4all", "dspy", "instructor", "outlines",
     "torch*", "tensorflow*", "keras", "jax", "flax", "sklearn", "xgboost", "lightgbm",
     "catboost", "onnxruntime*", "spacy", "nltk", "gensim", "fastai", "diffusers", "timm",
     "ultralytics", "whisper", "tiktoken", "pydantic_ai", "crewai", "autogen*", "smolagents",
     "agno", "semantic_kernel", "haystack", "@anthropic-ai/*", "@google/generative-ai",
     "@google/genai", "ai", "@ai-sdk/*", "@langchain/*", "groq-sdk", "cohere-ai",
     "@mistralai/*", "@huggingface/*", "@xenova/transformers", "@tensorflow/*", "brain.js",
     "ml5", "@openai/*", "@mastra/*", "openai-edge"}
)  # fmt: skip
#: Cheap substrings, one of which every endpoint below contains.
_ENDPOINT_HINTS: Final = (
    "openai", "anthropic", "googleapis", "mistral", "groq", "cohere", "openrouter", "together",
    "huggingface", "deepseek", "x.ai", "perplexity", "11434", "/completions", "/embeddings",
)  # fmt: skip
_AI_ENDPOINTS = re.compile(
    r"api\.openai\.com|api\.anthropic\.com|generativelanguage\.googleapis\.com|"
    r"aiplatform\.googleapis\.com|api\.mistral\.ai|api\.groq\.com|api\.cohere\.(?:ai|com)|"
    r"openrouter\.ai|api\.together\.xyz|api-inference\.huggingface\.co|api\.deepseek\.com|"
    r"api\.x\.ai|api\.perplexity\.ai|(?:localhost|127\.0\.0\.1):11434|/v1/chat/completions|"
    r"/v1/completions|/v1/embeddings"
)
_AI_PREFIXES: Final = (
    "prompt", "embedding", "neural", "predict", "classif", "inferenc", "torch", "tensor",
    "sklearn", "huggingface", "chatbot", "finetun", "train", "learner", "perceptron",
    "regressor", "diffusion", "gemini", "claude", "mistral", "llama",
)  # fmt: skip
_AGENT_LIBRARIES: Final = _AI_LIBRARIES | {
    "agents", "swarm", "camel", "metagpt", "letta", "phi", "praisonaiagents", "@voltagent/*",
}  # fmt: skip
_VECTOR_LIBRARIES: Final = _AI_LIBRARIES | {
    "faiss", "chromadb", "qdrant_client", "pinecone", "weaviate", "pgvector", "lancedb",
    "pymilvus", "annoy", "hnswlib", "usearch", "txtai", "redisvl", "@pinecone-database/*",
    "@qdrant/*", "weaviate-ts-client", "weaviate-client", "@lancedb/*", "vectordb",
    "hnswlib-node", "vectra", "@zilliz/*",
}  # fmt: skip
_VECTOR_PREFIXES: Final = (
    "embedding", "embed", "vector", "retriev", "semantic", "similarit", "faiss", "chroma",
    "qdrant", "pinecone", "weaviate", "milvus", "cosine", "rerank",
)  # fmt: skip
_CHAIN_LIBRARIES: Final = frozenset(
    {"web3", "eth_account", "eth_abi", "eth_utils", "eth_typing", "solana", "solders",
     "anchorpy", "bitcoinlib", "brownie", "ape", "vyper", "ethers", "viem", "wagmi", "@wagmi/*",
     "@solana/*", "@coral-xyz/*", "@project-serum/*", "hardhat", "@nomicfoundation/*",
     "@nomiclabs/*", "@openzeppelin/*", "bitcoinjs-lib", "thirdweb", "@thirdweb-dev/*",
     "@rainbow-me/*", "@metamask/*", "@cosmjs/*", "near-api-js", "@polkadot/*",
     "@web3-react/*", "@ethersproject/*"}
)  # fmt: skip
_CHAIN_WORDS: Final = frozenset(
    {"nft", "nfts", "evm", "erc20", "erc721", "erc1155", "dao", "defi", "dapp", "web3"}
)  # fmt: skip
_CHAIN_PREFIXES: Final = (
    "blockchain", "ethereum", "solana", "solidity", "onchain", "wallet", "bitcoin", "ledger",
    "smartcontract",
)  # fmt: skip
_CHAIN_FILES: Final = frozenset(
    {"hardhat.config.js", "hardhat.config.ts", "foundry.toml", "truffle-config.js",
     "anchor.toml"}
)  # fmt: skip
_QUANTUM_LIBRARIES: Final = frozenset(
    {"qiskit*", "cirq", "pennylane", "braket", "pyquil", "qutip", "projectq",
     "strawberryfields", "pytket", "qsharp", "tensorflow_quantum", "quantum-circuit"}
)  # fmt: skip
CONCEPTS: Final = (
    Concept(
        key="ai",
        label="AI or machine-learning models",
        trigger=re.compile(
            r"\b(?:AI|A\.I\.|ML|LLMs?|GPTs?(?:-?[0-9][\w.]*)?|NLP|GenAI)\b|"
            r"(?i:\bartificial intelligence\b|\bmachine[- ]learning\b|\bdeep[- ]learning\b|"
            r"\bneural networks?\b|\blanguage models?\b|\bgenerative\b|\bchatgpt\b|\bopenai\b)"
        ),
        looked_for=(
            "no function, class or module is named for models, prompts, inference or "
            "training, no AI or machine-learning library is imported and no AI API endpoint "
            "is called"
        ),
        words=frozenset(
            {"ai", "llm", "llms", "gpt", "ml", "nlp", "openai", "anthropic", "ollama", "genai"}
        ),
        prefixes=_AI_PREFIXES,
        libraries=_AI_LIBRARIES,
        endpoints=_AI_ENDPOINTS,
    ),
    Concept(
        key="agents",
        label="agents",
        trigger=re.compile(r"(?i:\bmulti[- ]?agents?\b|\bagentic\b|(?<!user[- ])\bagents?\b)"),
        looked_for=(
            "no function, class or module is named for agents or assistants, and no agent "
            "framework or language-model library is imported"
        ),
        words=frozenset({"bot", "bots", "crew", "crews"}),
        prefixes=("agent", "multiagent", "swarm", "assistant", "autonomous"),
        libraries=_AGENT_LIBRARIES,
        endpoints=_AI_ENDPOINTS,
    ),
    Concept(
        key="vector",
        label="vector search or embeddings",
        trigger=re.compile(
            r"\bRAG\b|(?i:retrieval[- ]augmented|\bvector (?:databases?|stores?|search|db|"
            r"indexe?s?|embeddings?)\b|\bembeddings?\b|\bsemantic search\b|"
            r"\bsimilarity search\b)"
        ),
        looked_for=(
            "no function, class or module is named for embeddings, vectors or retrieval, and "
            "no vector-store or embedding library is imported"
        ),
        words=frozenset({"rag", "knn", "ann", "hnsw"}),
        prefixes=_VECTOR_PREFIXES,
        libraries=_VECTOR_LIBRARIES,
        endpoints=_AI_ENDPOINTS,
    ),
    Concept(
        key="blockchain",
        label="blockchain",
        trigger=re.compile(
            r"(?i:\bblockchains?\b|\bon[- ]chain\b|\bsmart contracts?\b|\bweb3\b|\bdefi\b|"
            r"\bnfts?\b|\bethereum\b|\bsolana\b|\bbitcoin\b|\bcryptocurrenc(?:y|ies)\b|"
            r"\bdapps?\b)"
        ),
        looked_for=(
            "no function, class or module is named for chains, wallets or contracts, no "
            "blockchain library is imported and there are no contract sources"
        ),
        words=_CHAIN_WORDS,
        prefixes=_CHAIN_PREFIXES,
        libraries=_CHAIN_LIBRARIES,
        suffixes=(".sol", ".vy", ".move", ".cairo"),
        filenames=_CHAIN_FILES,
    ),
    Concept(
        key="quantum",
        label="quantum computing",
        trigger=re.compile(
            r"(?i:(?<!post[- ])\bquantum\b(?![- ]?(?:leaps?|safe|resistant|proof|secure)\b))"
        ),
        looked_for=(
            "no function, class or module is named for qubits or quantum circuits, and no "
            "quantum computing library is imported"
        ),
        prefixes=("quantum", "qubit", "qiskit", "cirq", "superposition", "entangl"),
        libraries=_QUANTUM_LIBRARIES,
        suffixes=(".qasm", ".qs"),
    ),
)
#: Source files that are not product logic for coverage: shell scripts, type stubs.
_NOT_PRODUCT: Final = (".sh", ".bash", ".ps1", ".pyi", ".d.ts")


@dataclass
class ClaimFindings:
    findings: list[Finding] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    labels: tuple[ReportLabel, ...] = ()
    read: int = 0  # claims taken from the README
    checked: int = 0  # claims the code could be matched to


@lru_cache(maxsize=65536)
def name_words(name: str) -> frozenset[str]:
    """Lower-case words of an identifier, path or sentence; trailing digits stay (web3)."""
    return frozenset(w.lower() for w in _WORD.findall(name))


@lru_cache(maxsize=65536)
def stem(word: str) -> str:
    """A light English stemmer, so README prose matches code names: analysis, analyzer and
    analyze_market share "analyz"; orchestrates and Orchestrator share "orchestr"."""
    w = word.lower()
    w = re.sub(r"ys(e|ed|es|er|ers|ing)$", r"yz\1", w)
    w = re.sub(r"is(e|ed|es|er|ers|ing|ation|ations)$", r"iz\1", w)
    if w.endswith("ysis"):
        w = w[:-4] + "yz"
    for _ in range(2):
        w = _strip_suffix(w)
    if len(w) > 4 and w.endswith("e"):
        w = w[:-1]
    if len(w) >= 4 and w[-1] == w[-2] and w[-1] not in "aeiouylsz":
        w = w[:-1]  # running, planner: run, plan
    if len(w) > 4 and w.endswith("y"):
        w = w[:-1] + "i"  # classify and classifier, query and queries meet
    return w


_SUFFIXES: Final = (
    "ifications", "ification", "ational", "ization", "ations", "ation", "ators", "ating",
    "ities", "ments", "ator", "ated",
    "ates", "ings", "ment", "ness", "ions", "ives", "ally", "able", "ible", "ing", "ers", "ies",
    "ied", "ors", "ion", "ive", "ics", "ate", "ity", "als", "ed", "er", "es", "or", "ic", "al",
    "ly", "s",
)  # fmt: skip


_REPLACED: Final = {"ies": "y", "ied": "y", "ification": "ify", "ifications": "ify"}


def _strip_suffix(w: str) -> str:
    for suffix in _SUFFIXES:
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            if suffix == "s" and w.endswith(("ss", "us", "is")):
                continue
            base = w[: -len(suffix)]
            return base + _REPLACED.get(suffix, "")
    return w


_STOP_STEMS: Final = frozenset(stem(w) for w in _STOP)


def content_stems(text: str, exclude: frozenset[str] = frozenset()) -> frozenset[str]:
    """Stems of the words of text that can name code: no function words or marketing words."""
    out: set[str] = set()
    for word in name_words(text):
        if len(word) < 3 or word in _STOP or word.isdigit():
            continue
        s = stem(word)
        if len(s) >= 3 and s not in _STOP_STEMS and s not in exclude:
            out.add(s)
    return frozenset(out)


# --------------------------------------------------------------------------- the code


@dataclass(frozen=True)
class _Item:
    """A piece of code a claim may rest on."""

    path: str
    line: int
    end: int
    what: str
    state: _State
    dead: bool
    reason: str = ""  # why it is hollow
    proof: Finding | None = None  # the code-stage finding that shows it is hollow
    proven: bool = False  # hollow by deterministic findings only
    #: An interface declared the conventional way: a method that raises a not-implemented
    #: error (subclasses, often in other packages, implement it), or a class with one.
    declared: bool = False

    def describe(self) -> str:
        tail = "; no entry point reaches it" if self.dead else ""
        return f"{self.reason or self.what} ({self.path}:{self.line}{tail})"


@dataclass(frozen=True)
class _Def:
    item: _Item
    name: str
    owner: str | None
    module: str
    words: frozenset[str]


class _Code:
    """Definitions, imports and files of the product code, indexed for matching claims."""

    def __init__(self, snap: Snapshot, index: CodeIndex, code: CodeFindings, reach: Reach) -> None:
        self.snap = snap
        self.dead = reach.dead
        self.defs: list[_Def] = []
        self.file_defs: dict[str, list[_Def]] = {}
        self.file_words: dict[str, frozenset[str]] = {}
        self.imports: list[tuple[str, int, str]] = []
        self.by_stem: dict[str, list[_Def]] = {}
        self.by_name: dict[str, list[_Def]] = {}
        self._concepts: dict[str, list[_Item]] = {}
        self.local_heads = _local_heads(index)
        for path, facts in index.files.items():
            if not (facts.generated or is_test_path(path) or is_auxiliary(path)):
                self._add_file(facts, code.hollow)

    def _add_file(self, facts: FileFacts, hollow: dict[str, Finding]) -> None:
        path = facts.path
        dead = path in self.dead
        defs: list[_Def] = []
        methods: dict[str, list[_Def]] = {}
        working: set[str] = set()  # classes whose special methods do work of their own
        for fn in facts.functions:
            if _dunder(fn.name):
                if fn.class_name is not None and _works(fn, hollow.get(fn.key)):
                    working.add(fn.qualname.rsplit(".", 1)[0])
                continue
            proof = hollow.get(fn.key)
            item = _Item(
                path,
                fn.line_start,
                fn.line_end,
                fn.qualname,
                _function_state(fn, proof),
                dead,
                reason=proof.title if proof else "",
                proof=proof,
                proven=proof is not None and proof.basis is Basis.DETERMINISTIC,
                declared=fn.class_name is not None and fn.kind is BodyKind.NOT_IMPLEMENTED,
            )
            definition = self._define(item, fn.name, fn.class_name, path)
            defs.append(definition)
            if fn.class_name is not None:
                methods.setdefault(fn.qualname.rsplit(".", 1)[0], []).append(definition)
        for cls in facts.classes:
            own = [m.item for m in methods.get(cls.qualname, [])]
            real = cls.qualname in working or any(m.state is _State.REAL for m in own)
            hollow_methods = [m for m in own if m.state is _State.HOLLOW]
            if real or not hollow_methods or _inherits(cls):
                state = _State.REAL if real else _State.NEUTRAL
                item = _Item(path, cls.line_start, cls.line_start, cls.qualname, state, dead)
            else:
                item = _Item(
                    path,
                    cls.line_start,
                    cls.line_start,
                    cls.qualname,
                    _State.HOLLOW,
                    dead,
                    reason=f"no method of {cls.qualname} is implemented",
                    proof=hollow_methods[0].proof,
                    proven=all(m.proven for m in own),
                    declared=any(m.declared for m in hollow_methods),
                )
            defs.append(self._define(item, cls.name, None, path))
        self.file_defs[path] = defs
        self.file_words[path] = name_words(path.rsplit(".", 1)[0])
        self.imports.extend(
            (path, ref.line, ref.target)
            for ref in facts.imports
            if ref.target and not ref.computed and not ref.target.startswith((".", "/"))
        )

    def _define(self, item: _Item, name: str, owner: str | None, path: str) -> _Def:
        found = name_words(name) | (name_words(owner) if owner else frozenset())
        stems = frozenset(s for w in found if len(w) >= 3 and len(s := stem(w)) >= 3)
        module = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        definition = _Def(item, name, owner, module, found)
        self.defs.append(definition)
        for s in stems:
            self.by_stem.setdefault(s, []).append(definition)
        self.by_name.setdefault(name, []).append(definition)
        return definition

    def matching(self, stems: frozenset[str]) -> list[_Def]:
        """Definitions whose names share at least MIN_SHARED_STEMS of the stems."""
        shared: dict[int, int] = {}
        candidates: dict[int, _Def] = {}
        for s in sorted(stems):
            for definition in self.by_stem.get(s, ()):
                key = id(definition)
                shared[key] = shared.get(key, 0) + 1
                candidates[key] = definition
        return [d for key, d in candidates.items() if shared[key] >= MIN_SHARED_STEMS]

    def named(self, span: str) -> list[_Def]:
        """Definitions a code span names: `name`, `Owner.name`, `module.name`, `name()`."""
        text = span.strip()
        if not _SPAN_NAME.match(text):
            return []
        parts = _SPAN_SPLIT.split(text.split("(", 1)[0])
        name = parts[-1]
        if len(name) < 4 or name.lower() in _GENERIC_NAMES:
            return []
        found = self.by_name.get(name, [])
        if len(parts) > 1:
            owner = parts[-2]
            found = [d for d in found if owner in (d.owner, d.module)]
        return found

    def concept_items(self, concept: Concept) -> list[_Item]:
        if concept.key not in self._concepts:
            self._concepts[concept.key] = self._gather(concept)
        return self._concepts[concept.key]

    def _gather(self, concept: Concept) -> list[_Item]:
        items = [d.item for d in self.defs if concept.named_in(d.words)]
        for path, found in self.file_words.items():
            if concept.named_in(found):
                items.extend(d.item for d in self.file_defs[path])
        for path, line, target in self.imports:
            library = concept.library(target)
            head = target.split(".")[0]
            if library is not None and not (path.endswith(".py") and head in self.local_heads):
                items.append(
                    _Item(path, line, line, f"imports {library}", _State.REAL, path in self.dead)
                )
        if concept.suffixes or concept.filenames:
            items.extend(
                _Item(f.path, 1, 1, f.name, _State.REAL, False)
                for f in self.snap.tree.files
                if _product(f.path)
                and (f.path.endswith(concept.suffixes) or f.name.lower() in concept.filenames)
            )
        grounded = any(i.state is _State.REAL and not i.dead for i in items)
        if concept.endpoints is not None and not grounded:
            items.extend(self._endpoints(concept.endpoints))
        unique = {(i.path, i.line, i.what): i for i in items}
        return sorted(unique.values(), key=lambda i: (i.path, i.line, i.what))

    def _endpoints(self, pattern: re.Pattern[str]) -> list[_Item]:
        """The first API endpoint per file that appears in a string, not in a comment."""
        items: list[_Item] = []
        for path in self.file_defs:
            file = self.snap.tree.get(path)
            if file is None or file.data is None:
                continue
            text = file.text
            if not any(hint in text for hint in _ENDPOINT_HINTS):
                continue
            for match in pattern.finditer(text):
                head = text[text.rfind("\n", 0, match.start()) + 1 : match.start()]
                if head.lstrip().startswith(("#", "//", "*", "/*")) or not any(
                    quote in head for quote in "'\"`"
                ):
                    continue
                line = text.count("\n", 0, match.start()) + 1
                what = f"calls {match.group(0)}"
                items.append(_Item(path, line, line, what, _State.REAL, path in self.dead))
                break
        return items


def _dunder(name: str) -> bool:
    return (name.startswith("__") and name.endswith("__")) or name == "constructor"


def _inherits(cls: ClassInfo) -> bool:
    """Whether a class has a base that may implement what its own methods do not."""
    return any(base.split("[", 1)[0].strip() not in ("", "object") for base in cls.bases)


def _works(fn: FunctionInfo, proof: Finding | None) -> bool:
    """Whether a special method (`__call__`, `__iter__`, a constructor) does work of its own.

    A constructor that only keeps its arguments on the object does not: a class of such a
    constructor and placeholder methods is as hollow as one without a constructor.
    """
    return not fn.stores_only and _function_state(fn, proof) is _State.REAL


def _function_state(fn: FunctionInfo, proof: Finding | None) -> _State:
    if proof is not None:
        return _State.HOLLOW
    if fn.kind in STUB_KINDS or fn.kind is BodyKind.SIMULATED:
        return _State.NEUTRAL  # interfaces, hooks and honestly named simulations
    return _State.REAL


def _local_heads(index: CodeIndex) -> frozenset[str]:
    """Top-level Python packages and modules of the repository (also under src/)."""
    heads: set[str] = set()
    for path in index.files:
        if not path.endswith(".py"):
            continue
        parts = path[:-3].split("/")
        if parts[0] == "src" and len(parts) > 1:
            parts = parts[1:]
        heads.add(parts[0])
    return frozenset(heads)


def _product(path: str) -> bool:
    return not (is_test_path(path) or is_auxiliary(path))


def _status(items: Sequence[_Item]) -> tuple[Status, list[_Item]]:
    real = [i for i in items if i.state is _State.REAL]
    live = [i for i in real if not i.dead]
    if live:
        return Status.GROUNDED, live
    if real:
        return Status.DEAD, real
    hollow = [i for i in items if i.state is _State.HOLLOW]
    if hollow:
        return Status.HOLLOW, hollow
    return (Status.UNKNOWN if items else Status.ABSENT), []


# --------------------------------------------------------------------------- the README


@dataclass(frozen=True)
class _Claim:
    text: str
    line_start: int
    line_end: int
    impact: ImpactTier
    spans: tuple[str, ...]


@dataclass(frozen=True)
class _Disclosure:
    phrase: str
    line: int


def _claims(doc: MarkdownDoc, lines: Sequence[str]) -> list[_Claim]:
    out: list[_Claim] = []
    title = doc.title
    if title is not None and (_SUBTITLE.search(title.text) or len(title.text.split()) >= 3):
        spans = _spans_in(title.text, _CODE_SPAN.findall(lines[title.line_start - 1]))
        out.append(
            _Claim(title.text, title.line_start, title.line_start, ImpactTier.CORE_THESIS, spans)
        )
    intro, intro_blocks = True, 0
    for block in doc.blocks:
        if block.kind is BlockKind.HEADING:
            intro = intro and block is title
            continue
        if block.kind not in (BlockKind.PARAGRAPH, BlockKind.BULLET):
            continue
        if intro:
            if intro_blocks < INTRO_BLOCKS and len(block.text.split()) >= 4:
                intro_blocks += 1
                out.extend(_sentences(block, lines, ImpactTier.CORE_THESIS))
        elif _claim_section(block.section):
            out.extend(_sentences(block, lines, ImpactTier.SUPPORTING_DETAIL))
    return out


def _claim_section(section: tuple[str, ...]) -> bool:
    headings = section[1:] if len(section) > 1 else section
    return any(_CLAIM_SECTION.search(h) for h in headings) and not any(
        _SKIP_SECTION.search(h) for h in headings
    )


def _sentences(block: Block, lines: Sequence[str], impact: ImpactTier) -> list[_Claim]:
    out: list[_Claim] = []
    text = block.text.lstrip("> ").strip()
    box = _TASK_BOX.match(text)
    if box and box.group(1) == " ":
        return out  # an open task-list item is a plan
    text = text[box.end() :] if box else text
    for sentence in split_sentences(text)[:SENTENCES_PER_BLOCK]:
        said = sentence.text
        if (
            len(said.split()) < 4
            or said.endswith(("?", ":"))
            or said.count("|") >= 2
            or _HEDGE.search(said)
            or _INSTRUCTION.match(said)
        ):
            continue
        start, end = _line_range(block, said)
        found = [span for n in range(start, end + 1) for span in _CODE_SPAN.findall(lines[n - 1])]
        out.append(_Claim(said, start, end, impact, _spans_in(said, found)))
    return out


def _spans_in(sentence: str, spans: Iterable[str]) -> tuple[str, ...]:
    """The code spans of the README lines that this sentence quotes (lines may hold several)."""
    return tuple(s for s in spans if (head := s.strip().split("(", 1)[0]) and head in sentence)


def _line_range(block: Block, sentence: str) -> tuple[int, int]:
    """The README lines a sentence of a block is on; the whole block when unsure."""
    raw = block.raw.split("\n")
    if len(raw) == 1 or block.line_end - block.line_start + 1 != len(raw):
        return block.line_start, block.line_end
    flat = [strip_inline(line) for line in raw]
    found = sentence.split()
    head, tail = " ".join(found[:3]), " ".join(found[-3:])
    first = next((i for i, line in enumerate(flat) if head in line), None)
    last = next((i for i in range(len(flat) - 1, -1, -1) if tail in flat[i]), None)
    if first is None or last is None or last < first:
        return block.line_start, block.line_end
    return block.line_start + first, block.line_start + last


def _disclosure(doc: MarkdownDoc) -> _Disclosure | None:
    """Where the README says the project is unfinished: in its headline, a heading, a status
    or disclaimer section, or a quoted note."""
    candidates: list[Block] = []
    opening = 0
    title = doc.title
    for block in doc.blocks:
        if block.kind is not BlockKind.HEADING:
            opening += 1
        sections = block.section[1:] if title is not None else block.section
        if (
            block.kind is BlockKind.HEADING
            or opening <= INTRO_BLOCKS
            or block.raw.lstrip().startswith(">")
            or any(_STATUS_SECTION.search(h) for h in sections)
        ):
            candidates.append(block)
    for block in candidates:
        match = _DISCLOSURE.search(block.text)
        if match:
            return _Disclosure(match.group(0), block.line_start)
    return None


# --------------------------------------------------------------------------- grounding


@dataclass(frozen=True)
class _Aspect:
    kind: str  # "named", "concept" or "match"
    subject: str
    status: Status
    items: tuple[_Item, ...]
    concept: Concept | None = None

    def sentence(self, seen: set[tuple[str, int]]) -> str:
        """One sentence on this aspect; code already described (in seen) is only named."""
        parts: list[str] = []
        for item in self.items[:CODE_ANCHORS]:
            place = (item.path, item.line)
            parts.append(f"{item.what} (above)" if place in seen else item.describe())
            seen.add(place)
        shown = "; ".join(parts)
        more = (
            f"; and {len(self.items) - CODE_ANCHORS} more" if len(self.items) > CODE_ANCHORS else ""
        )
        listed = f"{shown}{more}"
        if self.kind == "concept":
            subject = f"Code for {self.subject}"
        elif self.kind == "named":
            subject = f"`{self.subject}`"
        else:
            subject = "Code with matching names"
        if self.status is Status.GROUNDED:
            return f"{subject} is implemented: {listed}."
        if self.status is Status.DEAD:
            return (
                f"{subject} is implemented only in modules that no entry point reaches: {listed}."
            )
        if self.status is Status.HOLLOW:
            return f"{subject} is not implemented: {listed}."
        looked_for = self.concept.looked_for if self.concept else ""
        return f"No code for {self.subject} was found: {looked_for}."


@dataclass(frozen=True)
class _Result:
    claim: _Claim
    aspects: tuple[_Aspect, ...]
    verdict: Verdict
    fabricated_by: _Aspect | None = None

    @property
    def negative(self) -> tuple[_Aspect, ...]:
        """Hollow and dead code first, then capabilities missing from the code."""
        concrete = [a for a in self.aspects if a.status in (Status.HOLLOW, Status.DEAD)]
        missing = [a for a in self.aspects if a.status is Status.ABSENT]
        return (*concrete, *missing)


def _evaluate(
    claim: _Claim,
    code: _Code,
    *,
    project: frozenset[str],
    absence_checked: bool,
    disclosed: bool,
) -> _Result | None:
    aspects: list[_Aspect] = []
    for span in dict.fromkeys(claim.spans):
        defs = code.named(span)
        status, items = _status([d.item for d in defs])
        if defs and status is not Status.UNKNOWN:
            aspects.append(_Aspect("named", span.strip(), status, tuple(items)))
    for concept in CONCEPTS:
        if not concept.mentioned_in(claim.text):
            continue
        status, items = _status(code.concept_items(concept))
        if status is Status.UNKNOWN or (status is Status.ABSENT and not absence_checked):
            continue
        aspects.append(_Aspect("concept", concept.label, status, tuple(items), concept))
    if not any(a.kind == "named" for a in aspects):
        defs = code.matching(content_stems(claim.text, project))
        status, items = _status(sorted((d.item for d in defs), key=lambda i: (i.path, i.line)))
        if defs and status is not Status.UNKNOWN:
            aspects.append(_Aspect("match", "", status, tuple(items)))
    judged = [a for a in aspects if a.status is not Status.ABSENT]
    if not judged:
        return None  # a capability missing from the code is not evidence on its own
    if not any(a.status in _NEGATIVE for a in judged):
        if len(judged) < len(aspects):
            return None  # partly backed, partly missing: not judged
        if claim.impact is not ImpactTier.CORE_THESIS and all(a.kind == "match" for a in aspects):
            return None  # a supporting sentence that merely shares words with some code
        return _Result(claim, tuple(aspects), Verdict.VERIFIED)
    proven = next(
        (
            a
            for a in aspects
            if a.kind == "named"
            and a.status is Status.HOLLOW
            and all(i.proven and not i.declared for i in a.items)
        ),
        None,
    )
    if proven is not None and not disclosed:
        return _Result(claim, tuple(aspects), Verdict.FABRICATED_OR_ANACHRONISM, proven)
    return _Result(claim, tuple(aspects), Verdict.UNVERIFIED_BOAST)


def claim_findings(
    snap: Snapshot, index: CodeIndex, code: CodeFindings, reach: Reach
) -> ClaimFindings:
    out = ClaimFindings()
    readme = snap.readme
    if readme is None:
        return out
    doc = parse_markdown(readme.lines, rst=readme.suffix == ".rst")
    out.findings.extend(badge_findings(snap, readme, doc.badges))
    claims = _claims(doc, readme.lines)
    if not claims:
        return out
    out.read = len(claims)
    lexicon = _Code(snap, index, code, reach)
    parsed, total = _coverage(snap, index)
    absence_checked = parsed > 0 and parsed >= MIN_PARSED_SHARE * total
    disclosure = _disclosure(doc)
    project = _project_stems(snap, doc)
    results = [
        result
        for claim in claims
        if (
            result := _evaluate(
                claim,
                lexicon,
                project=project,
                absence_checked=absence_checked,
                disclosed=disclosure is not None,
            )
        )
        is not None
    ]
    out.checked = len(results)
    if not absence_checked and any(
        c.mentioned_in(claim.text) for claim in claims for c in CONCEPTS
    ):
        out.notices.append(
            f"Only {parsed} of {counted(total, 'source file')} outside tests "
            f"{agree(parsed, 'was', 'were')} parsed (hulansiao parses Python, JavaScript and "
            "TypeScript, not minified bundles), so capabilities the README names were not "
            "looked for in the rest."
        )
    ranked = sorted(
        enumerate(results),
        key=lambda pair: (
            pair[1].claim.impact is not ImpactTier.CORE_THESIS,
            pair[1].verdict is Verdict.VERIFIED,
            pair[0],
        ),
    )
    for _, result in ranked[:CAP_CLAIMS]:
        out.findings.append(_finding(snap, readme, result, disclosure))
    if len(results) > CAP_CLAIMS:
        out.notices.append(
            f"{len(results)} README claims were checked against the code; the first "
            f"{CAP_CLAIMS} (headline and unbacked claims first) are reported."
        )
    summary = _vaporware(snap, readme, results, disclosure)
    if summary is not None:
        out.findings.append(summary)
        out.labels = (ReportLabel.VAPORWARE,)
    return out


def _coverage(snap: Snapshot, index: CodeIndex) -> tuple[int, int]:
    """Parsed and all source files outside tests and examples (bundles count as unparsed)."""
    parsed = total = 0
    for file in snap.tree.files:
        path = file.path
        if not is_code(path) or not _product(path) or path.endswith(_NOT_PRODUCT):
            continue
        if file.data is None:
            continue  # not read (size or budget limits): neither parsed nor counted
        total += 1
        parsed += path in index.files
    return parsed, total


def _project_stems(snap: Snapshot, doc: MarkdownDoc) -> frozenset[str]:
    """Stems of the project's name, which appears in its code without naming a capability."""
    names = [snap.name]
    if doc.title is not None:
        names.append(_SUBTITLE.split(doc.title.text, maxsplit=1)[0])
    return frozenset(stem(w) for name in names for w in name_words(name))


# --------------------------------------------------------------------------- findings


def _finding(
    snap: Snapshot, readme: RepoFile, result: _Result, disclosure: _Disclosure | None
) -> Finding:
    claim = result.claim
    said = snap.anchor(readme, claim.line_start, claim.line_end)
    quoted = truncate(claim.text, 160)
    shown = truncate(claim.text, 70)
    verdict = result.verdict
    basis = Basis.PROBABILISTIC
    tags: list[FindingTag] = []
    if verdict is Verdict.VERIFIED:
        named = any(a.kind == "named" for a in result.aspects)
        confidence = NAMED_GROUNDED_CONFIDENCE if named else GROUNDED_CONFIDENCE
        title = f'README claim matches implemented code: "{shown}"'
        tail = (
            "Names were matched, not behaviour: whether this code does what the sentence says "
            "was not checked."
        )
        shown_aspects = list(result.aspects)
    else:
        tags.append(FindingTag.CAPABILITY_MISMATCH)
        shown_aspects = [
            *result.negative,
            *(a for a in result.aspects if a.status not in _NEGATIVE),
        ]
        for aspect in result.negative:
            for item in aspect.items:
                if item.proof is not None:
                    tags.extend(item.proof.tags)
                if item.dead:
                    tags.append(FindingTag.DEAD_MODULE)
        if result.fabricated_by is not None:
            basis, confidence = Basis.DETERMINISTIC, FABRICATED_CONFIDENCE
            title = f"README credits {result.fabricated_by.subject}, which is not implemented"
            tail = (
                "The README names this code for the claim, and its body does no work. Flag "
                "for human review."
            )
        else:
            confidence = max(_confidence(a) for a in result.negative if a.status in _CONCRETE)
            title = f'README claim not backed by working code: "{shown}"'
            tail = (
                "Code was matched by name; flag for human review: the work may be done under "
                "other names or in another repository."
            )
        if disclosure is not None:
            confidence *= DISCLOSED_FACTOR
            tail += (
                f' The README describes the project as "{disclosure.phrase}" '
                f"({readme.path}:{disclosure.line})."
            )
    seen: set[tuple[str, int]] = set()
    explanation = " ".join(
        [
            f'As of {snap.as_of}, {readme.path}:{claim.line_start} says "{quoted}".',
            *(a.sentence(seen) for a in shown_aspects),
            tail,
        ]
    )
    evidence: list[EvidenceAnchor] = [said]
    for item in [i for a in shown_aspects for i in a.items][: CODE_ANCHORS * 2]:
        file = snap.tree.get(item.path)
        if file is None or file.line_count == 0 or len(evidence) > CODE_ANCHORS:
            continue
        anchor = snap.anchor(file, item.line, item.end)
        if anchor not in evidence:
            evidence.append(anchor)
    trace: dict[str, JsonValue] = {
        "aspects": [
            {
                "kind": a.kind,
                "about": a.subject,
                "status": a.status.value,
                "code": [i.describe() for i in a.items[:CODE_ANCHORS]],
            }
            for a in result.aspects
        ],
        "readme_lines": f"{claim.line_start}-{claim.line_end}",
    }
    return make_finding(
        engine=EngineId.REPO,
        detector="repo.claims.readme",
        title=title,
        claim_text=truncate(claim.text, 300),
        impact=claim.impact,
        verdict=verdict,
        basis=basis,
        confidence=confidence,
        explanation=explanation,
        evidence=evidence,
        claim_anchors=[said],
        tags=tags,
        trace=trace,
        key=f"{readme.path}:{claim.line_start}:{claim.text[:120]}",
    )


def _confidence(aspect: _Aspect) -> float:
    if aspect.status is Status.HOLLOW:
        proven = all(i.proven for i in aspect.items)
        return PROVEN_HOLLOW_CONFIDENCE if proven else HOLLOW_CONFIDENCE
    return DEAD_CONFIDENCE


def _feature_note(total: int, unbacked: int) -> str:
    """How the feature claims fared, after the sentence saying no headline claim is backed."""
    if total == 0:
        return ""
    if total == 1:
        fared = "is not backed either" if unbacked else "matches implemented code"
        return f" The feature claim checked {fared}."
    if unbacked == 0:
        return f" The {total} feature claims checked match implemented code."
    if unbacked == total:
        return f" None of the {total} feature claims checked is backed either."
    return (
        f" {unbacked} of the {total} feature claims checked {agree(unbacked, 'is', 'are')} "
        "not backed either."
    )


def _vaporware(
    snap: Snapshot, readme: RepoFile, results: Sequence[_Result], disclosure: _Disclosure | None
) -> Finding | None:
    """One summary finding when no headline claim checked is backed by working code."""
    core = [r for r in results if r.claim.impact is ImpactTier.CORE_THESIS]
    if disclosure is not None or not core or any(r.verdict is Verdict.VERIFIED for r in core):
        return None
    behind = {
        (i.path, i.line)
        for r in core
        for a in r.negative
        if a.status in _CONCRETE
        for i in a.items
        if not i.declared
    }
    missing = any(a.status is Status.ABSENT for r in core for a in r.aspects)
    if len(behind) < VAPORWARE_EVIDENCE and not missing:
        return None
    reasons = [
        f'"{truncate(r.claim.text, 80)}" ({readme.path}:{r.claim.line_start}): {_short_reason(r)}'
        for r in core[:3]
    ]
    others = [r for r in results if r.claim.impact is not ImpactTier.CORE_THESIS]
    unbacked = sum(1 for r in others if r.verdict is not Verdict.VERIFIED)
    headline = (
        f"the headline claim checked in {readme.path} is not backed by working code"
        if len(core) == 1
        else (
            f"none of the {len(core)} headline claims checked in {readme.path} is backed by "
            "working code"
        )
    )
    evidence: list[EvidenceAnchor] = [
        snap.anchor(readme, result.claim.line_start, result.claim.line_end) for result in core[:3]
    ]
    concrete_items = [
        i for r in results for a in r.negative if a.status in _CONCRETE for i in a.items
    ]
    for item in concrete_items:
        file = snap.tree.get(item.path)
        if file is None or file.line_count == 0 or len(evidence) >= len(core[:3]) + CODE_ANCHORS:
            continue
        anchor = snap.anchor(file, item.line, item.end)
        if anchor not in evidence:
            evidence.append(anchor)
    return make_finding(
        engine=EngineId.REPO,
        detector="repo.claims.vaporware",
        title="README headline claims are not backed by working code",
        claim_text="The project does what the headline of its README says",
        impact=ImpactTier.CORE_THESIS,
        verdict=Verdict.UNVERIFIED_BOAST,
        basis=Basis.PROBABILISTIC,
        confidence=VAPORWARE_CONFIDENCE,
        explanation=(
            f"As of {snap.as_of}, {headline}: {'; '.join(reasons)}."
            f"{_feature_note(len(others), unbacked)} Flag for human review: the README may "
            "describe planned work, or the implementation may live in another repository."
        ),
        evidence=evidence,
        claim_anchors=evidence[:1],
        tags=(FindingTag.VAPORWARE, FindingTag.CAPABILITY_MISMATCH),
        trace={
            "headline_claims": len(core),
            "claims_checked": len(results),
            "unbacked_feature_claims": unbacked,
        },
        key=f"{readme.path}:vaporware",
    )


def _short_reason(result: _Result) -> str:
    return result.negative[0].items[0].describe()
