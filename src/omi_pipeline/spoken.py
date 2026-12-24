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
WAKES = "NOT SPOKEN: it contains another assistant's wake phrase, and that assistant would act on it. Say it without the phrase."
# speech made from text by Home Assistant or Google, played as if it were music
_TTS_MEDIA = re.compile(r"media-source:/*tts\b|/api/tts_|translate_tts", re.I)
AS_MEDIA = "NOT SPOKEN: speech is not played as media. Use the speak tool."


def wakes(text: str) -> bool:
    return bool(_WAKE.search(unicodedata.normalize("NFKC", text or "")))


def reword(text: str) -> str:
    """An answer without anyone else's wake phrase; the rest is said as it was. "Hey Google" -> "Google", "Alexa" -> "the Amazon assistant"."""
    if not wakes(text):
        return text
    t = unicodedata.normalize("NFKC", text)
    while (n := _WAKE.sub(lambda m: {"alexa": "the Amazon assistant", "siri": "the Apple assistant"}.get(
            w := re.findall(r"[a-z]+", m.group().lower())[-1], w.capitalize()), t)) != t:
        t = n
    return t


def tts_media(text: str) -> bool:
    return bool(_TTS_MEDIA.search(unquote(text or "")))


def secret(text: str) -> bool:
    if os.environ.get("OMI_SPEAK_SECRETS") == "1":
        return False
    return bool(_RANDOM.search(text or "") or any(r.search(text or "") for r in _RULES))
