"""Small deterministic ASTRA 9.0 context policies, not a second language model."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from difflib import SequenceMatcher

import astra_cortex

_WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")


def normalized(text):
    return " ".join(re.findall(r"[^\W_]+", str(text or "").casefold().replace("ё", "е")))


def profile_request(query, known_name=False):
    """Recognize requests about public communication, not every name mention."""
    q = normalized(query)
    if re.search(r"\b(?:марвел|marvel|персонаж\w*|комикс\w*|фильм\w*)\b", q) and not re.search(
            r"\b(?:из чата|участник\w*)\b", q):
        return False
    return bool(re.search(r"характеристик|охарактериз|кто так(?:ой|ая)|"
                          r"что (?:думаешь|скажешь) (?:о\b|об\b|про\b)|"
                          r"как (?:тебе|относишься к)|\bмнение (?:о|об|про)\b|"
                          r"\bопиш(?:и|ите) (?:участник|его|ее)", q)
                or (known_name and re.search(r"\b(?:хорош\w*|плох\w*|странн\w*|адекватн\w*)\b", q)))


def quote_request(query):
    q = normalized(query)
    # "Что думаешь о цитате дня?" is a comment, not a request for a new quote.
    if re.search(r"\b(?:о|об|про) цитат\w+ дня\b|\b(?:смысл|объясни|разбери|почему)\b|\bиз (?:газеты|выпуска)\b", q):
        return False
    return bool(re.search(r"\bцитат[ауые]\s+дня\b", q) or
                re.search(r"\b(?:выбери|найди|назови|дай)\s+(?:лучшую|интересную|смешную)\s+(?:реальную\s+)?цитату\b", q))


def followup_query(query, history):
    """Use the immediate preceding question for a genuine elliptical follow-up.
    Never import another participant's topic or expand an unrelated fresh question.
    """
    q = normalized(query)
    if not q or len(q.split()) > 8:
        return query
    if not re.match(r"^(?:(?:а|ну)\s+)?(?:почему|зачем|и что|что еще|а дальше|"
                    r"подробнее|продолжи|объясни|а он|а она|а они|а это|это так|"
                    r"а как же|ты уверена|а кто еще|серьезно)\b", q):
        return query
    # "почему дети пишут в чате" is a fresh question, not elliptical.
    if len(q.split()) > 4 and not re.search(r"\b(?:так|это|этот|эта|тот|тогда|его|ее|их)\b", q):
        return query
    if len(q.split()) > 4 and len(astra_cortex.terms(q)) > 2:
        return query
    previous = next((str(item.get("content") or "") for item in reversed(history or [])
                     if item.get("role") == "user"), "")
    if not previous or normalized(previous) == q:
        return query
    return query + " " + previous[:300]


def clock_context(now, tz, start=None, end=None):
    local = datetime.fromtimestamp(now, tz)
    data = {"now_local": local.isoformat(timespec="seconds"),
            "timezone": str(tz), "weekday": _WEEKDAYS[local.weekday()]}
    if start is not None and end is not None:
        data["period_start_inclusive"] = (datetime.fromtimestamp(start, tz).isoformat()
                                          if start else "начало сохраненного архива")
        data["period_end_exclusive"] = datetime.fromtimestamp(end, tz).isoformat()
    return json.dumps(data, ensure_ascii=False)


def night_bounds(now, tz):
    """Most recent (possibly ongoing) chat night, from 22:00 to 06:00 local."""
    local = datetime.fromtimestamp(now, tz)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    start = midnight.replace(hour=22) if local.hour >= 22 else midnight - timedelta(hours=2)
    end = min(start + timedelta(hours=8), local + timedelta(seconds=1))
    return int(start.timestamp()), int(end.timestamp())


def repetitive_answer(answer, query, public_memory):
    """Only detect near-copies of substantial recent replies to different queries.
    Common greetings, direct facts, repeated requests and quotations are exempt.
    """
    candidate = normalized(answer)
    if len(candidate) < 100 or re.search(r"\b(?:повтори|процитируй|напомни дословно)\b", normalized(query)):
        return False
    try:
        records = json.loads(public_memory)
    except (TypeError, ValueError):
        return False
    if not isinstance(records, list):
        return False
    question = normalized(query)
    for record in records[-8:]:
        if not isinstance(record, dict):
            continue
        prev_query = normalized(record.get("question"))
        prev = normalized(record.get("astra_reply"))
        if not prev_query or len(prev) < 100:
            continue
        if SequenceMatcher(None, question, prev_query, autojunk=False).ratio() >= .65:
            continue
        if SequenceMatcher(None, candidate, prev, autojunk=False).ratio() >= .88:
            return True
    return False
