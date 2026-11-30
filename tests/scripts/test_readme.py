import pathlib
import re

import check_readme as cr

ROOT = pathlib.Path(__file__).resolve().parents[2]
README = ROOT / "README.md"
TEXT = README.read_text()
CONFIGURATION = (ROOT / "docs" / "configuration.md").read_text()
TESTING = (ROOT / "docs" / "testing.md").read_text()


def problems_with(tmp_path, old, new):
    assert old in TEXT, old
    copy = tmp_path / "README.md"
    copy.write_text(TEXT.replace(old, new, 1))
    return cr.check_readme(ROOT, copy)


def test_the_readme_of_this_repository_passes_every_check():
    assert cr.check_readme(ROOT) == []


def test_the_checker_finds_a_removed_section_in_the_real_readme(tmp_path):
    problems = problems_with(tmp_path, "## Troubleshooting", "## Help")
    assert "missing heading: ## Troubleshooting" in problems


def test_the_checker_finds_a_wrong_target_in_the_real_readme(tmp_path):
    assert "make target not in the Makefile: cluster-upp" in problems_with(
        tmp_path, "make cluster-up\nmake verify-env\n", "make cluster-upp\nmake verify-env\n"
    )


def test_the_checker_finds_a_wrong_path_in_the_real_readme(tmp_path):
    assert "path does not exist: environment/steps/25-ingress.sh" in problems_with(
        tmp_path, "environment/steps/20-ingress.sh", "environment/steps/25-ingress.sh"
    )


def test_the_checker_finds_a_wrong_variable_in_the_real_configuration_page(tmp_path):
    assert "| `RESYNC_SECONDS` |" in CONFIGURATION
    page = tmp_path / "configuration.md"
    page.write_text(CONFIGURATION.replace("| `RESYNC_SECONDS` |", "| `RESYNC_SECS` |", 1))
    problems = cr.check_doc(ROOT, page)
    assert any(
        "environment variable not found in the repository: RESYNC_SECS" in p for p in problems
    )


def test_every_option_of_stress_and_chaos_is_in_the_testing_page():
    for script in ("stress", "chaos"):
        source = (ROOT / "scripts" / f"{script}.py").read_text()
        options = re.findall(r'add_argument\(\s*"(--[a-z-]+)"', source)
        assert len(options) >= 14
        for option in options:
            assert f"`{option}`" in TESTING, (
                f"{script}.py option {option} is not in docs/testing.md"
            )


def test_the_readme_names_every_make_target_that_this_plan_adds():
    for target in ("stress", "chaos", "readme-check", "scripts-test", "scripts-lint"):
        assert re.search(rf"make [a-z -]*\b{target}\b", TEXT), target


def test_the_configuration_page_covers_the_application_settings():
    config = (ROOT / "application" / "src" / "jobapi" / "config.py").read_text()
    names = set(re.findall(r'"([A-Z][A-Z0-9_]{3,})"', config))
    assert len(names) >= 15
    for name in names:
        assert f"`{name}`" in CONFIGURATION, name


def test_the_decision_table_links_every_decision_heading():
    doc = (ROOT / "docs/designs/architecture-decisions.md").read_text()
    for number, title in re.findall(r"^## (D\d+)\. (.*)$", doc, re.M):
        anchor = cr.slug(f"{number}. {title}")
        assert f"architecture-decisions.md#{anchor})" in TEXT, number


def test_the_readme_links_every_page_in_docs():
    for page in cr.DOC_FILES:
        assert f"]({page})" in TEXT, page
