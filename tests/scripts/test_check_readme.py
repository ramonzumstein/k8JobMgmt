import pathlib

import check_readme as cr
import pytest

# Built from two pieces, so a scan for the word does not hit this file.
PLACEHOLDER = "TO" + "DO"

DECISION_ROWS = "\n".join(
    f"| D{n} | Topic {n} | [Decision {n}](docs/designs/architecture-decisions.md"
    f"#d{n}-implementation-language) |"
    for n in range(1, 21)
)

GOOD = f"""# Job platform

Intro. Run `make cluster-up` first.

## Prerequisites and creating the environment

See [prerequisites](docs/prerequisites.md#inotify-limits). Run `make verify-env`.
The script `environment/setup.sh` does the work.

## Ingress controller

The assignment says ingress-nginx. It was retired in March 2026. The F5 NGINX Ingress Controller
is used.

## S3 object store and bucket

SeaweedFS replaces MinIO.

## Build and deploy

| Variable | Meaning |
|----------|---------|
| `JOB_NAMESPACE` | Namespace of the jobs |
| `CLUSTER_NAME` | Kind cluster |

## API usage

```bash
curl --resolve jobs.localtest.me:80:127.0.0.1 http://jobs.localtest.me/health
```

## CLI usage (kjob)

```bash
kjob create test-job --command "sleep 60"
kjob -n jobs list
```

## Reaching the service through the Ingress

Host jobs.localtest.me, or add it to /etc/hosts.

## Reliability scenarios

Text.

## Monitoring, alerts and the latency SLO

JobApiDown, JobSubmissionErrorsHigh, JobFailureRateHigh, JobApiLatencyHigh. 99% under 500 ms.
See [monitoring](docs/monitoring.md).

## Tests and verification

```bash
make stress STRESS_ARGS="--jobs 50"
make chaos CHAOS_ARGS="--scenario pod-kill"
.venv/bin/python scripts/stress.py --jobs 10 && echo done
```

## Architecture decisions

| # | Topic | Decision |
|---|-------|----------|
{DECISION_ROWS}

Full text: [decisions](docs/designs/architecture-decisions.md).

## Assumptions

Text.

## Known limitations

Text.

## Troubleshooting

Text.

## Repository map

`scripts/stress.py`, `scripts/chaos.py`, `scripts/e2e.sh`, `cli/man/` (generated).
"""


def make_repo(root: pathlib.Path, readme: str = GOOD) -> pathlib.Path:
    files = {
        "Makefile": (
            "CLUSTER_NAME ?= jobplatform\nSTRESS_ARGS ?=\nCHAOS_ARGS ?=\n"
            ".PHONY: cluster-up\ncluster-up:\n> x\nverify-env:\n> x\nstress:\n> x\nchaos:\n> x\n"
            "VENV := .venv\n"
        ),
        "scripts/stress.py": 'p.add_argument("--jobs")\np.add_argument("--concurrency")\n',
        "scripts/chaos.py": 'p.add_argument("--scenario")\n',
        "scripts/e2e.sh": "#!/bin/sh\n",
        "environment/setup.sh": "#!/bin/sh\n",
        "docs/prerequisites.md": "# Prerequisites\n\n## inotify limits\n",
        "docs/monitoring.md": "# Monitoring\n",
        "docs/designs/architecture-decisions.md": (
            "# Decisions\n\n"
            + "".join(f"## D{n}. Implementation language\n\n" for n in range(1, 21))
        ),
        "application/src/jobapi/config.py": 'JOB_NAMESPACE = "JOB_NAMESPACE"\n',
        "README.md": readme,
    }
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return root


def problems_of(tmp_path, readme):
    return cr.check_readme(make_repo(tmp_path, readme))


def test_a_good_readme_has_no_problems(tmp_path):
    assert problems_of(tmp_path, GOOD) == []


def test_the_list_of_required_headings_is_the_assignment_list():
    assert len(cr.REQUIRED_HEADINGS) == 15
    assert cr.DECISIONS[0] == "D1" and cr.DECISIONS[-1] == "D20" and len(cr.DECISIONS) == 20


def test_main_returns_0_for_a_good_readme_and_1_for_a_bad_one(tmp_path, capsys):
    make_repo(tmp_path)
    assert cr.main([str(tmp_path)]) == 0
    assert "README checks passed." in capsys.readouterr().out
    (tmp_path / "README.md").write_text(GOOD.replace("## Troubleshooting", "## Help"))
    assert cr.main([str(tmp_path)]) == 1
    assert "missing heading: ## Troubleshooting" in capsys.readouterr().out


def test_main_returns_2_without_a_readme(tmp_path):
    assert cr.main([str(tmp_path)]) == 2


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("## Troubleshooting", "## Help", "missing heading: ## Troubleshooting"),
        ("March 2026", "last spring", "missing phrase: 'March 2026'"),
        ("F5 NGINX Ingress Controller", "NGINX", "missing phrase: 'F5 NGINX Ingress Controller'"),
        (
            "[prerequisites](docs/prerequisites.md#inotify-limits)",
            "[prerequisites](docs/missing.md)",
            "broken link: docs/missing.md",
        ),
        (
            "docs/prerequisites.md#inotify-limits",
            "docs/prerequisites.md#nope",
            "link to a heading that does not exist: docs/prerequisites.md#nope",
        ),
        (
            "[monitoring](docs/monitoring.md)",
            "[monitoring](#no-such-heading)",
            "link to a heading that does not exist: #no-such-heading",
        ),
        ("`make verify-env`", "`make verify-envs`", "make target not in the Makefile: verify-envs"),
        (
            "make stress STRESS_ARGS",
            "make stress STRESS_ARG",
            "make variable not in the Makefile: STRESS_ARG",
        ),
        (
            "`environment/setup.sh`",
            "`environment/setup2.sh`",
            "path does not exist: environment/setup2.sh",
        ),
        ("`scripts/e2e.sh`", "`scripts/e2e2.sh`", "path does not exist: scripts/e2e2.sh"),
        (
            "| `JOB_NAMESPACE` |",
            "| `JOB_NAMESPCE` |",
            "environment variable not found in the repository: JOB_NAMESPCE",
        ),
        (
            "| `CLUSTER_NAME` |",
            "| `cluster name` |",
            "environment table: 'cluster name' is not a variable name",
        ),
        ("kjob create test-job", "kjob make test-job", "kjob has no command 'make'"),
        ("kjob -n jobs list", "kjob -n jobs lst", "kjob has no command 'lst'"),
        ("curl --resolve", "curll --resolve", "unknown command: curll"),
        ('"--jobs 50"', '"--jobz 50"', "scripts/stress.py has no option --jobz"),
        (
            "scripts/stress.py --jobs 10",
            "scripts/stress.py --bogus 10",
            "scripts/stress.py has no option --bogus",
        ),
        ("--scenario pod-kill", "--scenari pod-kill", "scripts/chaos.py has no option --scenari"),
        ("Intro.", f"Intro. {PLACEHOLDER} write this.", f"placeholder text: {PLACEHOLDER!r}"),
        ("| D7 |", "| X7 |", "decision table lacks D7"),
    ],
)
def test_a_broken_readme_is_reported(tmp_path, old, new, expected):
    assert old in GOOD, old
    problems = problems_of(tmp_path, GOOD.replace(old, new, 1))
    assert expected in problems, problems


def test_quoted_make_arguments_are_not_targets(tmp_path):
    block = (
        '```bash\nmake chaos CHAOS_ARGS="--scenario pod-kill --scenario s3-outage"\n'
        "curl -H 'content-type: application/json' http://x\n"
        "curl -fsSL http://x | tar -xz -C /tmp\nmv /tmp/a /tmp/b\n```\n"
    )
    text = GOOD.replace("## Reliability scenarios", block + "\n## Reliability scenarios")
    assert problems_of(tmp_path, text) == []


def test_prose_words_after_make_are_not_targets(tmp_path):
    text = GOOD.replace("Intro.", "Intro. Make sure it works, then `make cluster-up`, then rest.")
    assert problems_of(tmp_path, text) == []


def test_generated_paths_and_globs_are_not_checked(tmp_path):
    text = GOOD.replace("Intro.", "Intro. See `cli/man/*.1` and `build/stress-summary.json`.")
    assert problems_of(tmp_path, text) == []


def test_a_command_with_a_redirect_and_a_variable_prefix_passes(tmp_path):
    block = (
        "```bash\n_KJOB_COMPLETE=bash_source kjob > ~/.local/share/kjob.bash\n"
        "source <(_KJOB_COMPLETE=bash_source kjob)\nmake cluster-up GRAFANA=false\n```\n"
    )
    text = GOOD.replace("## Reliability scenarios", block + "\n## Reliability scenarios")
    # GRAFANA is not in this mini Makefile, so only that variable is reported.
    assert problems_of(tmp_path, text) == ["make variable not in the Makefile: GRAFANA"]


def test_slug_matches_github_anchors():
    assert cr.slug("D4. Completion handling and S3 artifact upload") == (
        "d4-completion-handling-and-s3-artifact-upload"
    )
    assert (
        cr.slug("Monitoring, alerts and the latency SLO") == "monitoring-alerts-and-the-latency-slo"
    )
    assert cr.slug("CLI usage (kjob)") == "cli-usage-kjob"
    assert cr.slug("`make` targets") == "make-targets"


def test_parse_ignores_headings_inside_code_blocks():
    doc = cr.parse("# A\n```bash\n## not a heading\n```\n## B\n````text\n```\n````\n")
    assert doc["headings"] == [(1, "A"), (2, "B")]
    assert len(doc["blocks"]) == 2


def test_a_page_in_docs_gets_the_path_link_and_command_checks(tmp_path):
    make_repo(tmp_path)
    (tmp_path / "docs/api.md").write_text(
        "# API\n\nSee [the README](../README.md#api-usage) and [missing](nope.md).\n\n"
        "```bash\nmake no-such-target\nfrobnicate --now\n```\n\n`scripts/gone.sh`\n"
    )
    problems = cr.check_readme(tmp_path)
    assert "docs/api.md: broken link: nope.md" in problems
    assert "docs/api.md: make target not in the Makefile: no-such-target" in problems
    assert "docs/api.md: unknown command: frobnicate" in problems
    assert "docs/api.md: path does not exist: scripts/gone.sh" in problems
    assert not any("api-usage" in p for p in problems)  # the link to the README heading is valid


def test_links_in_docs_resolve_from_the_docs_directory(tmp_path):
    make_repo(tmp_path)
    (tmp_path / "docs/api.md").write_text("[ok](prerequisites.md#inotify-limits)\n")
    assert cr.check_readme(tmp_path) == []
