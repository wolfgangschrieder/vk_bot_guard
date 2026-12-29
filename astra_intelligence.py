"""Small deterministic ASTRA 10.0 context policies, not a second language model."""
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
                or (known_name and re.search(r"дай комментарий (?:по|о|об|про) |\b(?:хорош\w*|плох\w*|странн\w*|адекватн\w*)\b", q)))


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
    if not re.match(r"^(?:(?:а|ну|и)\s+)?(?:почему|зачем|и что|что еще|кто еще|"
                    r"дальше|подробнее|продолжи|объясни|он|она|они|это|а как же|"
                    r"ты уверена|серьезно|а если|а что насчет)\b", q):
        return query
    # Longer fresh topics are not elliptical; pronouns alone are not proof.
    if len(q.split()) > 4 and len(astra_cortex.terms(q)) >= 2:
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


# ASTRA 10.0: local high-confidence intent policy. Ambiguous requests still go
# through the model router. No user names, private data or API keys in the rules.
_PERIOD = re.compile(r"\b(?:вчера|сегодня|ночью|позавчера|сутки|недел\w*|месяц\w*|"
                     r"за (?:весь|всю|последн\w*|\d+|час|день)|раньше|архив\w*)\b")
_DEEP = re.compile(r"\b(?:подробн\w*|проанализируй|анализ\w*|сравни|хронологи\w*|"
                   r"развернут\w*|разбери по|обоснуй|за всю историю)\b")


def live_request(query):
    q = normalized(query)
    if _PERIOD.search(q):
        return False
    return bool(re.fullmatch(
        r"(?:(?:скажи|расскажи|ну|а)\s+)?(?:"
        r"(?:что|че|чо) (?:тут |здесь |в чате )?(?:происходит|творится|случилось|обсуждают)"
        r"(?: (?:тут|здесь|сейчас|в чате|они))?"
        r"|что они обсуждают|о чем (?:они говорят|разговор|беседуют)"
        r"|доложи обстанов\w*|комментарий обстановк\w*|дай комментарий по обстановк\w*"
        r"|что за суета(?: в чате)?|что (?:я )?пропустил[аи]?|каков[ао] обстановка"
        r"|как (?:там )?обстановка|что новенького(?: в чате)?)", q))


def addressed_request(query, known_name=False):
    """Distinguish a request to speak to a person from a question about them."""
    if not known_name:
        return False
    q = normalized(query)
    return bool(re.match(r"^(?:(?:а|ну) )?(?:ответь|передай|уговори|попроси|обратись|скажи)\b", q)
                and not re.match(r"^(?:а |ну )?скажи (?:кто|кого|кому|что (?:он|она|они|такое|значит)|"
                                 r"как|почему|зачем|когда|где|про|о|об|что ты|есть ли|любит ли|а )\b", q)
                and not _PERIOD.search(q))


def recall_request(query):
    q = normalized(query)
    return bool(re.search(r"\b(?:вспомни|помнишь|напомни|ранее|когда мы|"
                          r"что было|что происходило|что обсуждали|в прошл\w* раз)\b", q))


def mode_for(query, source="general", known_name=False, reply=False, followup=False):
    q = normalized(query)
    if reply and not _DEEP.search(q) and not _PERIOD.search(q):
        return "reply"
    if live_request(q):
        return "live"
    if addressed_request(q, known_name):
        return "addressed"
    if _DEEP.search(q) or (source != "general" and re.search(r"за неделю|за месяц|весь архив", q)):
        return "deep"
    if profile_request(q, known_name):
        return "profile"
    if recall_request(q) or source in {"archive", "both"}:
        return "analytical"
    if followup:
        return "followup"
    return "casual" if len(q.split()) <= 5 else "general"


# Character budgets for evidence only, not estimated/billed tokens. Prompt and
# other memory blocks have their own bounded budgets. Long tasks remain allowed.
CONTEXT_LIMITS = {
    "casual": (12, 0, 0), "general": (24, 0, 0),
    "live": (24, 48, 6500), "addressed": (24, 12, 2800),
    "reply": (18, 24, 4500), "followup": (18, 36, 6000),
    "profile": (20, 32, 6500), "analytical": (30, 52, 10000),
    "deep": (30, 100, 22000),
}


def context_limits(mode):
    return CONTEXT_LIMITS.get(mode, CONTEXT_LIMITS["analytical"])


def local_route(query, directory, has_reply=False):
    """Only deterministic routes for well-defined live tasks and clear addressees."""
    if live_request(query) and not has_reply:
        return {"source":"archive", "period":3600, "search_query":"",
                "target_name":"", "reason":"local_live"}
    if addressed_request(query, bool(directory)) and len(directory) == 1 and not has_reply:
        return {"source":"archive", "period":3600, "search_query":"",
                "target_name":directory[0]["name"], "reason":"local_addressed"}
    return None


def contextual_subject(directory, target_name, recent, requested_at, query, previous_query=""):
    """Resolve ambiguity only for short conversational reference with unique
    sustained recent participation or an explicit prior full name. Never infer
    identity from sensitive traits, arbitrary popularity, or a single mention.
    """
    if re.search(r"\b(?:ориентаци\w*|гей|болен|диагноз\w*|беремен\w*|адрес|телефон)\b", normalized(query)):
        return None, ""
    matches = [d for d in directory if d["name"] == normalized(target_name)]
    if not matches and len(directory) == 1:
        matches = directory
    users = {u["id"]:u for entry in matches for u in entry["users"]}
    if len(users) < 2:
        return None, ""
    previous = normalized(previous_query)
    named = [uid for uid,u in users.items() if len(normalized(u["display_name"]).split()) >= 2
             and f" {normalized(u['display_name'])} " in f" {previous} "]
    if len(named) == 1 and len(normalized(query).split()) <= 8:
        return named[0], "previous_full_name"
    counts = {uid:0 for uid in users}
    for row in recent:
        if row.get("author_id") in counts and requested_at-900 <= row["created_at"] <= requested_at:
            if str(row.get("text") or row.get("transcripts") or "").strip():
                counts[row["author_id"]] += 1
    active = [uid for uid,count in counts.items() if count]
    if len(active) == 1 and counts[active[0]] >= 2 and len(normalized(query).split()) <= 8:
        return active[0], "unique_recent_author"
    return None, ""


def related_public_memory(raw, query, limit=3):
    """Prompt memory is topic-matched; the broader raw sample is for dedup only."""
    try:
        records = json.loads(raw)
    except (ValueError, TypeError):
        return ""
    if not isinstance(records, list):
        return ""
    ranked = [(astra_cortex.match_score(query, str(r.get("question","")) + " " +
                                       str(r.get("astra_reply",""))), r)
              for r in records if isinstance(r,dict)]
    eligible = [(score,r) for score,r in ranked if score]
    eligible.sort(key=lambda pair:(pair[0],pair[1].get("published_at") or 0),reverse=True)
    return json.dumps([r for _,r in eligible[:limit]],ensure_ascii=False) if eligible else ""


def response_style(mode):
    return {
        "live": "Кратко выдели главное событие сейчас и его смысл. Не перечисляй все имена и реплики; не переноси старые сюжеты в текущий разговор.",
        "addressed": "Обратись к указанному собеседнику напрямую. Выполни просьбу, а не описывай его биографию. Не приписывай ему чужие слова и не говори от имени всего чата.",
        "reply": "Отреагируй непосредственно на цитируемую реплику. Не подменяй её архивным сюжетом.",
        "profile": "Дай конкретное впечатление о поведении по нескольким разным примерам. Объясни, что в этом примечательно, вместо списка цитат. Не выноси вердикт о личности или скрытых желаниях.",
        "deep": "Разбери задачу содержательно: вывод, основания, существенные альтернативы или противоречия. Не заполняй объём пересказом.",
        "analytical": "Ответь конкретным выводом, подкрепи ключевым наблюдением; не пересказывай всю выборку.",
        "followup": "Продолжи непосредственно предыдущую тему. Не повторяй ответ целиком.",
    }.get(mode, "Отвечай естественно и прямо; не притягивай темы чата к общим вопросам.")


def quality_flags(answer, query, public_memory, mode):
    """Deterministic, conservative quality diagnostics; not a model score."""
    flags = []
    if repetitive_answer(answer, query, public_memory):
        flags.append("near_copy")
    q = normalized(query)
    a = normalized(answer)
    if mode in {"live","addressed","casual","reply"} and len(answer) > 650 and not _DEEP.search(q):
        flags.append("too_long_for_turn")
    if mode in {"profile","analytical","live"} and re.match(
            r"^(?:по (?:репликам|переданным записям|архиву)|судя по (?:репликам|чату))\b", a):
        # Flag for audit, not an automatic extra call for honest uncertainty.
        flags.append("formulaic_opening")
    if re.match(r"^(?:записала|добавила в ежедневник|выполнила|отправила|забанила)\b", a) and re.search(
            r"\b(?:запиши|забань|ежедневник|отправь)\b", q):
        flags.append("unsupported_action")
    return flags
