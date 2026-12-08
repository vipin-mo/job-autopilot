"""Essays: every factual sentence must trace to the sources (model check,
faked here), and within one application each story is the main story of
at most one essay with at most one brief mention elsewhere. Made-up text."""
import pytest

from job_scout.runner import answerer

LONG = ("I tuned slow queries at Globex by adding indexes and removing unused code, which cut page "
        "loads for teachers. That work taught me how much the access path matters for databases.")


def E(label, required=True):
    return {"id": label[:3], "label": label, "kind": "textarea", "options": [], "required": required}


@pytest.fixture
def fake(monkeypatch):
    """Model answers come from `essays`, checker verdicts from `verdicts`, in order."""
    state = {"essays": [], "verdicts": [], "prompts": []}

    def ask(f, posting, company, title, resume_text=None, essays=(), avoid=None):
        state["prompts"].append({"essays": list(essays), "avoid": avoid})
        return state["essays"].pop(0)

    def check(text, log=()):
        return state["verdicts"].pop(0)
    monkeypatch.setattr(answerer, "_ask_field", ask)
    monkeypatch.setattr(answerer, "fact_check", check)
    monkeypatch.setattr(answerer.banned_claims, "check", lambda *a, **k: False)
    return state


def V(main="", mentions=(), untraced=()):
    return {"main_story": main, "mentions": list(mentions),
            "untraced": [{"sentence": s, "why": "not in cv.md"} for s in untraced]}


def test_untraced_sentences_send_the_field_to_you(fake):
    fake["essays"] = [LONG + " So I rewrote the write-up to lead with the numbers I could defend."]
    fake["verdicts"] = [V("Globex index tuning", untraced=["So I rewrote the write-up to lead with the numbers I could defend."])]
    answers, needs = answerer.answer([E("Hardest challenge?")], "p", "Initech", "SWE", job={})
    assert answers == {}
    assert "lead with the numbers I could defend" in needs[0]["why"]
    assert needs[0]["untraced"][0]["why"] == "not in cv.md" and "draft" in needs[0]


def test_story_used_twice_is_rewritten_once_then_needs_you(fake):
    job = {}
    fake["essays"] = [LONG, LONG + " again", LONG + " third"]
    fake["verdicts"] = [V("Globex index tuning"), V("Globex index tuning"), V("Globex index tuning")]
    answers, needs = answerer.answer([E("Why Initech?"), E("Hardest challenge?")], "p", "Initech", "SWE", job=job)
    assert list(answers) == ["Why"]
    assert "story rule" in needs[0]["why"] and "already the main story" in needs[0]["why"]
    assert fake["prompts"][1]["essays"][0]["main"] == "Globex index tuning"       # earlier essays passed on
    assert fake["prompts"][2]["avoid"] == {"main": ["Globex index tuning"], "mentioned": []}


def test_one_brief_mention_elsewhere_is_fine_a_second_is_not(fake):
    job = {}
    fake["essays"] = [LONG, LONG + " b", LONG + " c", LONG + " d"]
    fake["verdicts"] = [V("Globex index tuning"),
                        V("Cache retry rewrite", mentions=["Globex index tuning"]),     # 1st mention: ok
                        V("Scheduler cost model", mentions=["globex index-tuning"]),   # 2nd mention: rewrite
                        V("Scheduler cost model")]
    answers, needs = answerer.answer([E("Q1 essay"), E("Q2 essay"), E("Q3 essay")], "p", "Initech", "SWE", job=job)
    assert len(answers) == 3 and needs == []
    assert [e["main"] for e in job["essay_log"]] == ["Globex index tuning", "Cache retry rewrite", "Scheduler cost model"]
    assert fake["prompts"][3]["avoid"]["mentioned"] == ["Globex index tuning"]


def test_the_log_carries_across_passes(fake):
    job = {}
    fake["essays"], fake["verdicts"] = [LONG], [V("Globex index tuning")]
    answerer.answer([E("Q1 essay")], "p", "Initech", "SWE", job=job)
    fake["essays"], fake["verdicts"] = [LONG + " x", LONG + " y"], [V("Globex index tuning"), V("Other story")]
    answers, needs = answerer.answer([E("Q2 essay")], "p", "Initech", "SWE", job=job)   # e.g. a later Workday step
    assert answers["Q2 "]["value"].endswith(" y")


def test_short_answers_and_failed_checks(fake, monkeypatch):
    fake["essays"] = ["New York, then Seattle."]
    answers, needs = answerer.answer([E("Preferred locations")], "p", "Initech", "SWE", job={})
    assert answers["Pre"]["value"] == "New York, then Seattle."                    # not an essay: no check
    fake["essays"] = [LONG]
    monkeypatch.setattr(answerer, "fact_check", lambda *a: (_ for _ in ()).throw(RuntimeError("down")))
    answers, needs = answerer.answer([E("Why Initech?")], "p", "Initech", "SWE", job={})
    assert answers == {} and "fact check failed" in needs[0]["why"]                  # fail closed


def test_same_story_matching():
    assert answerer.same_story("Cache retry rewrite", "cache retry-rewrite")
    assert not answerer.same_story("Cache retry rewrite", "Initech data import")


def test_checker_prompt_and_schema(monkeypatch):
    got = {}
    monkeypatch.setattr(answerer.answer_api, "ask_structured",
                        lambda system, prompt, schema, **k: got.update(system=system, prompt=prompt)
                        or {"untraced": [{"sentence": " ", "why": ""}], "main_story": " X ", "mentions": [""]})
    out = answerer.fact_check("Some essay.", [{"main": "A", "mentions": ["B"]}])
    assert out == {"untraced": [], "main_story": "X", "mentions": []}
    assert "UNTRACED if it adds any action" in got["system"] and '["A", "B"]' in got["prompt"]


def test_an_essay_in_a_one_line_text_field_is_checked_too(fake):
    f = {"id": "t1", "label": "What interests you about Initech?", "kind": "text", "options": [], "required": True}
    fake["essays"] = [LONG]
    fake["verdicts"] = [V("Globex index tuning", untraced=["That work taught me how much the access path matters."])]
    answers, needs = answerer.answer([f], "p", "Initech", "SWE", job={})
    assert answers == {} and "not traceable" in needs[0]["why"]
