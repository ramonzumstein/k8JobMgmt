#!/usr/bin/env python3
"""Check README.md against the repository. Standard library only.

Run `make readme-check`. It finds required headings and phrases, links, make targets,
repository paths, environment variables and command names that do not exist.
Exit code 0 means no problem found, 1 means problems, 2 means no README.
"""

import glob
import pathlib
import re
import shlex
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]

REQUIRED_HEADINGS = [
    "Prerequisites and creating the environment",
    "Ingress controller",
    "S3 object store and bucket",
    "Build and deploy",
    "API usage",
    "CLI usage (kjob)",
    "Reaching the service through the Ingress",
    "Reliability scenarios",
    "Monitoring, alerts and the latency SLO",
    "Architecture decisions",
    "Assumptions",
    "Known limitations",
    "Tests and verification",
    "Troubleshooting",
    "Repository map",
]
# Pages in docs/ that the README links to. They get the same checks as the README, except
# the required headings, phrases and decision table.
DOC_FILES = [
    "docs/prerequisites.md",
    "docs/configuration.md",
    "docs/api.md",
    "docs/cli.md",
    "docs/monitoring.md",
    "docs/testing.md",
    "docs/troubleshooting.md",
]
# Facts a reviewer must find. Each one comes from a decision that the README explains.
REQUIRED_PHRASES = [
    "ingress-nginx",
    "March 2026",
    "F5 NGINX Ingress Controller",
    "SeaweedFS",
    "MinIO",
    "jobs.localtest.me",
    "/etc/hosts",
    "--resolve",
    "JobApiDown",
    "JobSubmissionErrorsHigh",
    "JobFailureRateHigh",
    "JobApiLatencyHigh",
    "99%",
    "500 ms",
    "docs/monitoring.md",
    "docs/designs/architecture-decisions.md",
]
DECISIONS = [f"D{n}" for n in range(1, 21)]
FORBIDDEN = re.compile(r"\b(TODO|TBD|FIXME)\b|<your[ -]|lorem ipsum", re.I)
PATH_ROOTS = ("scripts", "environment", "helm", "application", "cli", "docs", "tests")
# Files that `make` or a tool creates. They are not in a fresh checkout.
# Created by the user or by a build, and ignored by Git.
GENERATED = ("cli/man", ".tools", "build", ".venv", "environment/local.env")
# MIME types look like paths under application/.
NOT_PATHS = {"application/json"}
# Where an environment variable named in a README table must appear.
VAR_SOURCES = [
    "application/src/jobapi/config.py",
    "Makefile",
    "environment/lib.sh",
    "environment/*.sh",
    "environment/versions.env",
    "scripts/*.py",
    "scripts/*.sh",
    "scripts/lib/*.py",
    "cli/src/kjob/*.py",
    "helm/job-api/values.yaml",
    "helm/job-api/templates/*",
]
ALLOWED_COMMANDS = {
    "make", "curl", "kubectl", "kjob", "docker", "helm", "kind", "sudo", "mkdir", "cp", "man",
    "echo", "printf", "export", "source", "git", "cd", "tee", "sed", "base64", "aws", "ss",
    "wsl", "time", "tail", "grep", "chmod", "python3", ".venv/bin/python", "cat", "mv", "tar",
}  # fmt: skip
# Shell syntax and small tools in loops of the demo recipes (docs/monitoring.md).
SHELL_WORDS = {"for", "do", "done", "while", "if", "then", "fi", "{", "}", "seq", "sleep", "true"}
KJOB_COMMANDS = {"create", "list", "inspect", "delete", "logs", "wait", "login"}
KJOB_OPTIONS_WITH_VALUE = {"-n", "--namespace", "--context"}
SEPARATORS = {"&&", "||", ";", "|", "&", "(", ")"}


def slug(heading: str) -> str:
    """GitHub anchor of a heading."""
    text = re.sub(r"[`*_]", "", heading.strip().lower())
    text = re.sub(r"[^\w\s-]", "", text)
    return re.sub(r"\s", "-", text)


def parse(text: str) -> dict:
    """Split Markdown into headings, prose lines and fenced code blocks."""
    headings, prose, blocks = [], [], []
    fence, lang, body = None, "", []
    for line in text.splitlines():
        marker = re.match(r"^(`{3,})\s*(\S*)\s*$", line)
        if fence is None and marker:
            fence, lang, body = marker.group(1), marker.group(2), []
        elif fence is not None and re.match(rf"^{fence}\s*$", line):
            blocks.append((lang, body))
            fence = None
        elif fence is not None:
            body.append(line)
        else:
            heading = re.match(r"^(#{1,6})\s+(.*?)\s*#*$", line)
            if heading:
                headings.append((len(heading.group(1)), heading.group(2)))
            prose.append(line)
    return {"headings": headings, "prose": prose, "blocks": blocks}


def code_text(doc: dict) -> str:
    """Inline code spans and code blocks. Prose words like 'make sure' stay out."""
    spans = [m for line in doc["prose"] for m in re.findall(r"`([^`]+)`", line)]
    lines = [line for _, body in doc["blocks"] for line in body]
    return "\n".join(spans + lines)


def makefile_targets(root: pathlib.Path) -> set[str]:
    text = (root / "Makefile").read_text()
    return set(re.findall(r"^([a-z][a-z0-9-]*)\s*:(?!=)", text, re.M))


def makefile_variables(root: pathlib.Path) -> set[str]:
    text = (root / "Makefile").read_text()
    names = set(re.findall(r"^([A-Z][A-Z0-9_]*)\s*[?:]?=", text, re.M))
    for line in re.findall(r"^export\s+(.*)$", text, re.M):
        names |= {w for w in line.split() if re.fullmatch(r"[A-Z][A-Z0-9_]*", w)}
    return names


# ---------------------------------------------------------------------- checks
def check_headings(doc: dict) -> list[str]:
    present = {title for level, title in doc["headings"] if level == 2}
    return [f"missing heading: ## {h}" for h in REQUIRED_HEADINGS if h not in present]


def check_phrases(text: str) -> list[str]:
    return [f"missing phrase: {p!r}" for p in REQUIRED_PHRASES if p not in text]


def check_placeholders(text: str) -> list[str]:
    return [f"placeholder text: {m.group(0)!r}" for m in FORBIDDEN.finditer(text)]


def check_decisions(doc: dict) -> list[str]:
    rows = " ".join(line for line in doc["prose"] if line.startswith("|"))
    return [f"decision table lacks {d}" for d in DECISIONS if not re.search(rf"\b{d}\b", rows)]


def check_links(root: pathlib.Path, doc: dict, base: pathlib.Path | None = None) -> list[str]:
    """Check links. Relative paths resolve from `base`, the directory of the document."""
    base = base or root
    problems = []
    own = {slug(title) for _, title in doc["headings"]}
    for line in doc["prose"]:
        for target in re.findall(r"\]\(([^)\s]+)\)", line):
            if re.match(r"^(https?:|mailto:)", target):
                continue
            path, _, anchor = target.partition("#")
            if not path:
                if anchor not in own:
                    problems.append(f"link to a heading that does not exist: #{anchor}")
                continue
            file = (base / path).resolve()
            if not file.exists():
                problems.append(f"broken link: {path}")
            elif anchor and file.suffix == ".md":
                titles = parse(file.read_text())["headings"]
                if anchor not in {slug(t) for _, t in titles}:
                    problems.append(f"link to a heading that does not exist: {path}#{anchor}")
    return problems


def check_make(root: pathlib.Path, doc: dict) -> list[str]:
    targets, variables = makefile_targets(root), makefile_variables(root)
    problems = []
    for line in code_text(doc).splitlines():
        try:
            tokens = shlex.split(line.replace("`", " "))
        except ValueError:
            tokens = line.replace("`", " ").split()
        for i, token in enumerate(tokens):
            if token != "make":
                continue
            for follow in tokens[i + 1 :]:
                if follow in SEPARATORS or follow.startswith(("#", "2>", ">")):
                    break
                if follow.startswith("-"):
                    continue
                if "=" in follow:
                    name = follow.split("=", 1)[0]
                    if name not in variables:
                        problems.append(f"make variable not in the Makefile: {name}")
                elif re.fullmatch(r"[a-z][a-z0-9-]*", follow):
                    if follow not in targets:
                        problems.append(f"make target not in the Makefile: {follow}")
                else:
                    break  # prose after a command, for example 'make cluster-up, then'
    return sorted(set(problems))


def check_paths(root: pathlib.Path, doc: dict) -> list[str]:
    pattern = re.compile(rf"(?<![\w./-])((?:{'|'.join(PATH_ROOTS)})/[A-Za-z0-9_./*<>{{}}$-]*)")
    problems = set()
    for raw in pattern.findall(code_text(doc)):
        path = raw.rstrip(".,;:)")
        if any(c in path for c in "*<>{}$") or path.startswith(GENERATED) or path in NOT_PATHS:
            continue
        if not (root / path).exists():
            problems.add(f"path does not exist: {path}")
    return sorted(problems)


def check_env_table(root: pathlib.Path, doc: dict) -> list[str]:
    sources = ""
    for pattern in VAR_SOURCES:
        for file in sorted(glob.glob(str(root / pattern))):
            if pathlib.Path(file).is_file():
                sources += pathlib.Path(file).read_text(errors="ignore") + "\n"
    problems, in_table = [], False
    for line in doc["prose"]:
        cells = [c.strip() for c in line.strip().strip("|").split("|")] if "|" in line else []
        if cells and cells[0] == "Variable":
            in_table = True
            continue
        if not line.startswith("|"):
            in_table = False
            continue
        if in_table and not set(cells[0]) <= set("-: "):
            name = cells[0].strip("`")
            if not re.fullmatch(r"[A-Z][A-Z0-9_]+", name):
                problems.append(f"environment table: {name!r} is not a variable name")
            elif not re.search(rf"\b{name}\b", sources):
                problems.append(f"environment variable not found in the repository: {name}")
    return problems


def _segments(line: str) -> list[list[str]]:
    lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = "#"
    try:
        tokens = list(lexer)
    except ValueError:
        tokens = line.split()
    segments, current, skip = [], [], False
    for i, token in enumerate(tokens):
        if skip:
            skip = False
        elif token in (">", ">>", "<") and not (token == "<" and tokens[i + 1 : i + 2] == ["("]):
            skip = True  # the next token is a file name
        elif token in SEPARATORS or token == "<":
            segments.append(current)
            current = []
        else:
            current.append(token)
    segments.append(current)
    return [s for s in segments if s]


def check_commands(root: pathlib.Path, doc: dict) -> list[str]:
    problems = set()
    flags = {
        "stress": set(re.findall(r'"(--[a-z-]+)"', _read(root, "scripts/stress.py"))),
        "chaos": set(re.findall(r'"(--[a-z-]+)"', _read(root, "scripts/chaos.py"))),
    }
    # Shell functions defined in the document, for example `api() { ... }`.
    functions = {
        m
        for lang, body in doc["blocks"]
        if lang in ("bash", "sh", "shell")
        for m in re.findall(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\(\)", "\n".join(body), re.M)
    }
    for lang, body in doc["blocks"]:
        if lang not in ("bash", "sh", "shell"):
            continue
        joined = re.sub(r"\\\n", " ", "\n".join(body))
        for line in joined.splitlines():
            line = re.sub(r"^\s*\$ ", "", line)
            if not line.strip() or line.strip().startswith("#"):
                continue
            for name in ("stress", "chaos"):
                if re.search(rf"scripts/{name}\.py|make {name}\b", line):
                    for flag in re.findall(r"(?<![\w-])(--[a-z][a-z-]*)", line):
                        if flag not in flags[name]:
                            problems.add(f"scripts/{name}.py has no option {flag}")
            for words in _segments(line):
                while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0]):
                    words = words[1:]
                if not words or words[0] in SHELL_WORDS or words[0] in functions:
                    continue
                if words[0].endswith("()"):
                    continue  # a function definition
                problems |= _command_problems(root, words)
    return sorted(problems)


def _read(root: pathlib.Path, rel: str) -> str:
    path = root / rel
    return path.read_text() if path.exists() else ""


def _command_problems(root: pathlib.Path, words: list[str]) -> set[str]:
    first = words[0]
    if first in ALLOWED_COMMANDS:
        if first == "kjob":
            rest = words[1:]
            while rest and rest[0] in KJOB_OPTIONS_WITH_VALUE:
                rest = rest[2:]
            if rest and not rest[0].startswith("-") and rest[0] not in KJOB_COMMANDS:
                return {f"kjob has no command {rest[0]!r}"}
        return set()
    if first.startswith("./") and (root / first[2:]).exists():
        return set()
    return {f"unknown command: {first}"}


def check_doc(root: pathlib.Path, path: pathlib.Path) -> list[str]:
    """Checks for a page in docs/. Problems start with the page path."""
    text = path.read_text()
    doc = parse(text)
    problems = check_placeholders(text) + check_links(root, doc, path.parent)
    for check in (check_make, check_paths, check_env_table, check_commands):
        problems += check(root, doc)
    rel = path.relative_to(root) if path.is_relative_to(root) else path
    return [f"{rel}: {problem}" for problem in problems]


def check_docs(root: pathlib.Path) -> list[str]:
    problems: list[str] = []
    for rel in DOC_FILES:
        if (root / rel).exists():
            problems += check_doc(root, root / rel)
    return problems


def check_readme(root: pathlib.Path, readme: pathlib.Path | None = None) -> list[str]:
    readme = readme or root / "README.md"
    if not readme.exists():
        return [f"{readme} not found"]
    text = readme.read_text()
    doc = parse(text)
    problems: list[str] = []
    for check in (check_headings, check_decisions):
        problems += check(doc)
    problems += check_phrases(text) + check_placeholders(text)
    for check in (
        check_links, check_make, check_paths, check_env_table, check_commands,
    ):  # fmt: skip
        problems += check(root, doc)
    return problems + check_docs(root)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    root = pathlib.Path(args[0]).resolve() if args else ROOT
    if not (root / "README.md").exists():
        print(f"README.md not found in {root}")
        return 2
    problems = check_readme(root)
    for problem in problems:
        print(f"README: {problem}")
    print(f"{len(problems)} problem(s) found." if problems else "README checks passed.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
