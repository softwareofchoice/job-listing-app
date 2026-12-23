from pathlib import Path

import docx
import pytest

from app.config import ConfigError, load_config
from app.resume import read_resume

EXAMPLE = Path("config/config.example.yaml")
TEXT = "Backend engineer with eight years of Python, PostgreSQL and Docker experience. " * 2


def test_example_config_is_valid():
    config = load_config(EXAMPLE)
    assert config.companies.use_built_in


@pytest.mark.parametrize(
    ("before", "after", "message"),
    [
        ("provider: anthropic", "provider: other", "llm.provider"),
        ("min_skills: 1", "min_skils: 1", "search.min_skils"),
        ("years_of_experience: ", "years_of_experience: -", "years_of_experience"),
        ("years_of_experience: ", "years_of_experience: about ", "years_of_experience"),
        ("greenhouse: []", "greenhouse: [git/lab]", "boards.greenhouse"),
        ("resume: resume.pdf", "resume: [", "not valid YAML"),
        ("  lever: []", "  lever: []\n  greenhouse: [acme]", "'greenhouse' appears twice"),
    ],
)
def test_config_problems_name_the_setting(tmp_path, before, after, message):
    text = EXAMPLE.read_text(encoding="utf-8")
    assert before in text
    path = tmp_path / "config.yaml"
    path.write_text(text.replace(before, after, 1), encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        load_config(path)


def test_missing_config_explains_what_to_do(tmp_path):
    with pytest.raises(ConfigError, match="config.example.yaml"):
        load_config(tmp_path / "config.yaml")


def test_docx_includes_tables(tmp_path):
    document = docx.Document()
    document.add_paragraph(TEXT)
    document.add_table(1, 1).cell(0, 0).text = "Kubernetes"
    path = tmp_path / "resume.docx"
    document.save(str(path))
    assert "Kubernetes" in read_resume(path)


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("resume.txt", "too short", "almost no text"),
        ("resume.pdf", "not a pdf", "Could not read"),
        ("resume.odt", TEXT, "must be a"),
    ],
)
def test_unusable_resumes(tmp_path, name, content, message):
    path = tmp_path / name
    path.write_text(content)
    with pytest.raises(ConfigError, match=message):
        read_resume(path)


def test_a_list_with_nothing_under_it_is_empty(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("resume: a.pdf\nsearch: {titles: [Engineer], skills: [Python], locations: }\n")
    assert load_config(path).search.locations == []


def test_unknown_country(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "resume: a.pdf\nsearch: {titles: [Engineer], skills: [Go], remote_in: [Mars]}\n"
    )
    with pytest.raises(ConfigError, match="'Mars' is not a country"):
        load_config(path)
