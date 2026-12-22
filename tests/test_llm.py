import json

import httpx
import pytest

from app.config import LLM, Config
from app.llm import Fit, LLMUnavailable, OllamaRanker, RankingFailed, build_system

FIT = {
    "title_score": 90,
    "skills_score": 130,
    "experience_score": 70,
    "preferences_score": 50,
    "summary": "Good",
    "strengths": ["Python"],
    "gaps": [],
}


def ollama(handler, **settings):
    ranker = OllamaRanker(LLM(provider="ollama", model="m", **settings), "system")
    ranker.client = httpx.Client(base_url="http://test", transport=httpx.MockTransport(handler))
    return ranker


def test_scores_are_kept_in_range():
    assert Fit(**FIT).skills_score == 100


@pytest.mark.parametrize(
    ("years", "expected"), [(5, "has 5 years"), (2.5, "has 2.5 years"), (0, "has 0 years")]
)
def test_years_of_experience_reach_the_prompt(years, expected):
    settings = {
        "resume": "resume.pdf",
        "search": {"titles": ["Engineer"], "min_skills": 0},
        "boards": {"lever": ["acme"]},
    }
    without = build_system(Config(**settings), "resume")
    assert "years of relevant experience" not in without
    assert expected in build_system(Config(**settings, years_of_experience=years), "resume")


def test_ollama_request_and_answer():
    def handler(request):
        body = json.loads(request.content)
        assert body["options"]["num_ctx"] == 16384
        assert "title_score" in body["format"]["properties"]
        return httpx.Response(200, json={"message": {"content": json.dumps(FIT)}})

    assert ollama(handler).rank("job").title_score == 90


def test_ollama_refuses_prompts_that_would_be_cut_off():
    with pytest.raises(RankingFailed, match="context_tokens"):
        ollama(lambda _: None).rank("x" * 50_000)


def test_ollama_missing_model():
    with pytest.raises(LLMUnavailable, match="ollama pull m"):
        ollama(lambda _: httpx.Response(404)).rank("job")


def test_ollama_cut_off_answer():
    answer = {"message": {"content": '{"title_score": 9'}}
    with pytest.raises(RankingFailed, match="incomplete"):
        ollama(lambda _: httpx.Response(200, json=answer)).rank("job")
