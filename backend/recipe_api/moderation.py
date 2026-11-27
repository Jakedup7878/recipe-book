"""Content checks before text is saved, using an Amazon Bedrock guardrail.

Two levels, both from one guardrail call (the levels only differ in which of its
findings count):
  "public"   everything the guardrail filters: hate, insults, sexual content,
             violence, criminal activity and profanity. For public recipes and
             display names, which anyone can see.
  "private"  criminal activity only. For family recipes, drafts and comments.

Web links are found here in code (find_link), with no AWS call.

In AWS the guardrail comes from GUARDRAIL_ID. Without it (tests and the local dev
server) a stand-in flags the words in LOCAL_TEST_WORDS, so the same code paths run.
"""

import os
import re

# Findings, in the words shown to people.
LABELS = {
    "HATE": "hateful content",
    "INSULTS": "insults",
    "SEXUAL": "sexual content",
    "VIOLENCE": "violence",
    "MISCONDUCT": "content that encourages crime",
    "PROFANITY": "profanity",
}

# The local stand-in: each word triggers the finding it names.
LOCAL_TEST_WORDS = {
    "testhate": "HATE", "testinsult": "INSULTS", "testsexual": "SEXUAL",
    "testviolence": "VIOLENCE", "testcrime": "MISCONDUCT", "testswear": "PROFANITY",
}

# A guardrail "text unit" is 1,000 characters, and the account has a per-second quota of
# them; a long recipe is checked in parts so one request never needs too many at once.
CHUNK_CHARACTERS = 20_000

# http(s):// or www. anywhere; otherwise a bare domain with a common top-level domain.
# The bare form is lowercase-only, so a missing space ("the dough.Top with cheese")
# isn't mistaken for a link.
LINK = re.compile(
    r"(?i:\bhttps?://\S+|\bwww\.\S+)"
    r"|\b[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*\.(?:com|net|org|info|biz|io|co|ly|gg|xyz|app|link|click|shop"
    r"|store|site|online|top|live|us|ru|cn|tk)\b(?:/\S*)?"
)


class Unavailable(Exception):
    """The guardrail couldn't be reached or answered with an error."""


_client = None


def _bedrock():
    global _client
    if _client is None:
        import boto3
        from botocore.config import Config
        # Fail fast: a save waits on this. Two tries at most, within the Lambda's timeout.
        _client = boto3.client("bedrock-runtime", config=Config(
            connect_timeout=2, read_timeout=4, retries={"mode": "adaptive", "total_max_attempts": 2}))
    return _client


def find_link(texts):
    """The first web address in `texts`, or None."""
    for text in texts:
        match = LINK.search(text or "")
        if match:
            return match.group(0)
    return None


def findings(texts, level):
    """The rules `texts` break at `level` ("public" or "private"), as LABELS keys.
    Raises Unavailable if the check couldn't be done."""
    text = "\n".join(t for t in texts if t)
    if not text.strip():
        return []
    guardrail = os.environ.get("GUARDRAIL_ID")
    found = set()
    for start in range(0, len(text), CHUNK_CHARACTERS):
        chunk = text[start:start + CHUNK_CHARACTERS]
        found |= _guardrail_findings(chunk, guardrail) if guardrail else _local_findings(chunk)
    if level == "private":
        found &= {"MISCONDUCT"}
    return sorted(found, key=list(LABELS).index)


def _guardrail_findings(text, guardrail):
    try:
        response = _bedrock().apply_guardrail(
            guardrailIdentifier=guardrail,
            guardrailVersion=os.environ.get("GUARDRAIL_VERSION", "DRAFT"),
            source="INPUT",
            content=[{"text": {"text": text}}],
        )
    except Exception as error:  # any failure to check is reported the same way
        raise Unavailable(str(error)) from error
    if response.get("action") != "GUARDRAIL_INTERVENED":
        return set()
    found = set()
    for assessment in response.get("assessments", []):
        for item in assessment.get("contentPolicy", {}).get("filters", []):
            if item.get("action") == "BLOCKED" and item.get("type") in LABELS:
                found.add(item["type"])
        words = assessment.get("wordPolicy", {})
        if any(w.get("action") == "BLOCKED" for w in words.get("managedWordLists", []) + words.get("customWords", [])):
            found.add("PROFANITY")
    return found


def _local_findings(text):
    words = set(re.findall(r"[a-z]+", text.lower()))
    return {kind for word, kind in LOCAL_TEST_WORDS.items() if word in words}


def describe(found):
    """["HATE", "INSULTS"] -> "hateful content and insults"."""
    labels = [LABELS[f] for f in found]
    return labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1]
