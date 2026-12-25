"""Passwords, tokens and codes are never spoken, on any speaker: recordings and transcripts are kept. OMI_SPEAK_SECRETS=1 allows it."""
from __future__ import annotations

import os
import re
import unicodedata
from urllib.parse import unquote

REFUSED = ("NOT SPOKEN: passwords, tokens and codes are never said aloud, because recordings are kept. Send it with tell_damon "
           "and say \"I've put that in Telegram.\"")
_WHAT = (r"(?:pass ?(?:words?|codes?|phrases?|keys?)|pins?(?: codes?| numbers?)?|otp|(?:api|access|secret|recovery|private|license|encryption|product) keys?"
         r"|(?:access |api |auth |login )?tokens?|credentials?|combination"
         r"|(?:verification|security|door|gate|garage|alarm|safe|lock|access|login|log-in|backup|recovery|entry|key ?pad|unlock|two[- ]factor|2fa|confirmation|one[- ]time) codes?)")
# "the password is in Telegram", "the token is expired": about it, not it
_NOT = (r"(?:in|on|at|not|no|now|saved|stored|sent|set|the|a|an|your|yours|expired|wrong|correct|right|still|out|too|missing|being|needed|required|invalid|valid"
        r"|working|changed|unchanged|only|under|there|here|private|fine|ok|okay|good|up|ready|old|new|something|never|always|from|for|where|what|how|about|and|or|that|this|it|kept"
        r"|written|due|okayed|accepted|rejected|blocked|hidden|gone|available|unavailable|managed|rotated|reset)\b")
_NUM = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"
_RULES = [re.compile(x, re.I) for x in (
    rf"\b{_WHAT}\b[^.!?]{{0,40}}?(?:\b(?:is|are|was|reads|says)\b|[=:])\s*[\"'“]?(?!{_NOT})[^\s\"']",
    rf"\b{_WHAT}\b[^.!?]{{0,40}}?(?:\d[ -]?){{3,}}",
    rf"\b(?:{_WHAT}|codes?)\b[^.!?]{{0,40}}?\b(?:{_NUM}[ ,-]+){{2,}}{_NUM}\b",
    r"(?<!zip )(?<!area )(?<!postal )(?<!error )(?<!status )(?<!exit )(?<!country )(?<!response )\bcodes?\b[^.!?]{0,25}?(?:\d[ -]?){3,}",
    rf"(?:\d[ -]?){{3,}}[^.!?]{{0,15}}\b(?:is|was)\b[^.!?]{{0,25}}\b{_WHAT}\b",
    rf"^\W*(?:\w+ ){{0,3}}{_WHAT}\s*:\s*\S",
    r"\b(?:use|enter|type|punch|key|press)\s+(?:in\s+)?(?:\d[ -]?){4,8}\b[^.!?]{0,30}\b(?:door|gate|lock|key ?pad|alarm|safe)\b",
    r"^\W*(?:it'?s|it is|that'?s)\s+[a-z]{4,}\d{2,}\W*$",
    r"\b(?:sk-|ghp_|gho_|github_pat_|xox[abp]-|AKIA|eyJ|AGE-SECRET-KEY-)[\w-]{8,}")]
_RANDOM = re.compile(r"(?<![\w/.-])(?=[\w+=-]*[a-z])(?=[\w+=-]*[A-Z])(?=[\w+=-]*\d)[\w+=-]{16,}(?![\w/.-])")


# Said by our speakers, these start someone else's assistant, which has no gate at all.
_WAKE = re.compile(r"\b(?:hey|hi|hello|hallo|ok|okay|okey)(?:[\W_]+there)?[\W_]*(?:google|nabu|siri|jarvis|mycroft|cortana|bixby|copilot|gemini)\b|\balexa\b|\bsiri\b", re.I)
# Our own speakers listen for "Hey Bob", and the model also takes these for it: every "hey ..." that woke it in 10 % of the test clips or
# more, clean or noisy. "Bob" alone, "tell Bob" or "my boss" don't, so they stay. A speaker must not wake itself, or the one in the next room.
_OURS = re.compile(r"(?<![a-z0-9])(?:(?:hey+|ey|ay)[\W_]*)+(?=(?:bob[a-z]*|(?:ball|baba|bog|bomb|bach|bop|bub|bottle|box|boss|bar|barb|barbara|bot|bro|bud|dog|cob|mob|mom|pop|rob)(?:e?s)?)(?![a-z0-9]))"
                   r"|(?<![a-z0-9])hay[\W_]*(?=bob(?:b?y|bie)?(?![a-z0-9]))", re.I)
WAKES = "NOT SPOKEN: it contains a wake phrase, or something that sounds like one, and a speaker would act on it. Say it without the phrase, for example without the \"hey\"."
# speech made from text by Home Assistant or Google, played as if it were music
_TTS_MEDIA = re.compile(r"media-source:/*tts\b|/api/tts_|translate_tts", re.I)
AS_MEDIA = "NOT SPOKEN: speech is not played as media. Use the speak tool."


def wakes(text: str) -> bool:
    t = unicodedata.normalize("NFKC", text or "")
    return bool(_WAKE.search(t) or _OURS.search(t))


# Where "hey Bob" is what he is to say, or the wake word's name, leaving out the "hey" is wrong, and "say Bob" wakes the speaker as well. "Hey plus
# Bob" did so in 0 of 19 clips of the voice of 2026-12-25, clean and in three simulated rooms, at cutoffs 0.85 and 0.5; "Say Bob." in nearly all.
# A small test with simulated rooms, not a promise.
_NAMED = re.compile(r"(\b(?:say(?:ing|s)?|said|heard|hear|try(?:ing)?|use|using|shout|(?:words?|phrase|command)(?: (?:is|was))?|wake[ -]?(?:word|phrase)s?(?: (?:is|was|are|now|to|called|on|for|as|still))*)[\s:,]*[\"'\u201c\u2018*_]*)"
                    r"hey[\W_]*bob(?![a-z0-9])(?!['\u2019]s\b)", re.I)
_SAY_BOB = re.compile(r"(?<![a-z0-9'\u2019-])(say)([\s\"'\u201c\u2018*_]+)(?=bob(?![a-z0-9]|['\u2019]s\b))(?=bob(?P<next>(?:[\"'\u201d\u2019*_]* [a-z][a-z'\u2019-]*)*))", re.I)
_NO_VERB = set("and or to if when again twice once out instead first then for with in on at before after but aloud loudly please now from as so because while three four five".split())


_VERB = re.compile(r"(?:is|was|has|had|will|would|can|could|should|did|does|may|might|must|isn't|wasn't|won't|can't|didn't|doesn't|never|always|just|already|really|also|likes?|loves?|wants?|needs?|knows?|thinks?|says|goes|comes|gets|makes|takes|works|lives|plays|wins|looks"
                   r"|sent|did|won|left|came|went|got|made|took|told|knew|said|thought|gave|found|lost|bought|wrote|broke|ran|saw|\w+ed)", re.I)


def _say_bob(m: re.Match) -> str:
    """"They say Bob is nice" -> "They say that Bob is nice"; "Just say Bob" -> "Just say the name Bob"."""
    ws = re.sub(r"[^A-Za-z' ]", "", m["next"]).split()
    while ws and ws[0][0].isupper():  # "Bob Marley" is a name as well
        ws.pop(0)
    if not ws or ws[0].lower() in _NO_VERB:
        return f"{m[1]} the name{m[2]}"
    return f"{m[1]} that{m[2]}" if _VERB.fullmatch(ws[0]) else m[0]  # "say Bob Dylan songs": neither fits


def _own_voice(t: str) -> str:
    """The few phrases without a "hey Bob" that wake a speaker when Bob's own voice says them, in words that don't. "Pay Bob", "may Bob" and
    "kabob" stay: nothing that means the same is both natural and quiet ("kebab" woke it in half the takes)."""
    return _SAY_BOB.sub(_say_bob, t)


def _without_hey(t: str) -> str:
    """"Hey boss, all done." -> "Boss, all done."; "say hey Bob" -> "say Bob"."""
    out, at = "", 0
    for m in _OURS.finditer(t):
        out += t[at:m.start()]
        at = m.end()
        if m.group()[0].isupper():
            out, at = out + t[at].upper(), at + 1
    return out + t[at:]


def reword(text: str) -> str:
    """An answer without a wake phrase, ours or anyone else's; the rest is said as it was. "Hey Google" -> "Google", "Hey Bob" -> "Bob",
    "Alexa" -> "the Amazon assistant", "say Bob" -> "say the name Bob"."""
    if not wakes(text):
        return _own_voice(text or "")
    t = unicodedata.normalize("NFKC", text)
    while (n := _WAKE.sub(lambda m: {"alexa": "the Amazon assistant", "siri": "the Apple assistant"}.get(
            w := re.findall(r"[a-z]+", m.group().lower())[-1], w.capitalize()), _own_voice(_without_hey(_NAMED.sub(r"\1hey plus Bob", t))))) != t:
        t = n
    return t


def tts_media(text: str) -> bool:
    return bool(_TTS_MEDIA.search(unquote(text or "")))


def secret(text: str) -> bool:
    if os.environ.get("OMI_SPEAK_SECRETS") == "1":
        return False
    return bool(_RANDOM.search(text or "") or any(r.search(text or "") for r in _RULES))
