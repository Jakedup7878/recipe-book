"""The content checks in moderation.py, with a fake Bedrock client: how the guardrail's
answers are read, what counts at each level, long text, failures, and finding links."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "recipe_api"))
import moderation  # noqa: E402


def intervened(filters=(), profanity=False):
    """A trimmed ApplyGuardrail response, shaped like the real one."""
    return {
        "action": "GUARDRAIL_INTERVENED",
        "assessments": [{
            "contentPolicy": {"filters": [{"type": t, "confidence": "HIGH", "action": "BLOCKED"} for t in filters]},
            "wordPolicy": {"managedWordLists": [{"match": "x", "type": "PROFANITY", "action": "BLOCKED"}]
                           if profanity else []},
        }],
    }


class FakeBedrock:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def apply_guardrail(self, **request):
        self.calls.append(request)
        answer = self.responses.pop(0) if self.responses else {"action": "NONE"}
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def bedrock(monkeypatch):
    monkeypatch.setenv("GUARDRAIL_ID", "gr-test")
    monkeypatch.setenv("GUARDRAIL_VERSION", "DRAFT")

    def install(*responses):
        fake = FakeBedrock(*responses)
        monkeypatch.setattr(moderation, "_client", fake)
        return fake
    return install


def test_the_guardrail_is_asked_once_with_all_the_text(bedrock):
    fake = bedrock({"action": "NONE"})
    assert moderation.findings(["Pancakes", "", "flour", "milk"], "public") == []
    (call,) = fake.calls
    assert call["guardrailIdentifier"] == "gr-test" and call["guardrailVersion"] == "DRAFT"
    assert call["source"] == "INPUT" and call["content"] == [{"text": {"text": "Pancakes\nflour\nmilk"}}]


def test_public_counts_every_finding_and_private_only_crime(bedrock):
    answer = intervened(["VIOLENCE", "HATE", "MISCONDUCT"], profanity=True)
    bedrock(answer, answer)
    assert moderation.findings(["x"], "public") == ["HATE", "VIOLENCE", "MISCONDUCT", "PROFANITY"]
    assert moderation.findings(["x"], "private") == ["MISCONDUCT"]
    bedrock(intervened(["INSULTS"]))
    assert moderation.findings(["x"], "private") == []


def test_findings_the_guardrail_only_detected_or_doesnt_name_are_ignored(bedrock):
    answer = intervened(["HATE"])
    answer["assessments"][0]["contentPolicy"]["filters"] += [
        {"type": "SEXUAL", "confidence": "LOW", "action": "NONE"},          # detected, not blocked
        {"type": "PROMPT_ATTACK", "confidence": "HIGH", "action": "BLOCKED"},  # not a content rule here
    ]
    bedrock(answer)
    assert moderation.findings(["x"], "public") == ["HATE"]


def test_long_text_is_checked_in_parts(bedrock):
    fake = bedrock({"action": "NONE"}, intervened(["INSULTS"]))
    long_text = "a" * (moderation.CHUNK_CHARACTERS + 10)
    assert moderation.findings([long_text], "public") == ["INSULTS"]
    assert [len(c["content"][0]["text"]["text"]) for c in fake.calls] == [moderation.CHUNK_CHARACTERS, 10]


def test_empty_text_needs_no_check(bedrock):
    fake = bedrock()
    assert moderation.findings(["", "  "], "public") == []
    assert fake.calls == []


def test_a_failed_check_is_reported_as_unavailable(bedrock):
    bedrock(RuntimeError("ThrottlingException"))
    with pytest.raises(moderation.Unavailable):
        moderation.findings(["x"], "public")


def test_without_a_guardrail_the_local_stand_in_flags_test_words(monkeypatch):
    monkeypatch.delenv("GUARDRAIL_ID", raising=False)
    assert moderation.findings(["A testHATE and a TestSwear"], "public") == ["HATE", "PROFANITY"]
    assert moderation.findings(["testcrime"], "private") == ["MISCONDUCT"]
    assert moderation.findings(["contest hate"], "public") == []  # whole words only


def test_describe_lists_findings_in_plain_words():
    assert moderation.describe(["INSULTS"]) == "insults"
    assert moderation.describe(["HATE", "SEXUAL", "PROFANITY"]) == "hateful content, sexual content and profanity"


@pytest.mark.parametrize("text", [
    "https://example.com/deal", "HTTP://EXAMPLE.ORG", "see www.something.net", "bit.ly/abc",
    "visit cheap-meds.shop today", "shop.example.co.uk", "t.co/x",
])
def test_links_are_found(text):
    assert moderation.find_link([text])


@pytest.mark.parametrize("text", [
    "Bake 20 min.Serve warm", "Knead the dough.Top with cheese", "1.5 cups milk", "e.g. whole milk",
    "St. Louis-style ribs", "Mix well.Store in the fridge", "350°F for 25 minutes", "Mrs. Smith's pie",
])
def test_ordinary_recipe_text_is_not_a_link(text):
    assert moderation.find_link([text]) is None
