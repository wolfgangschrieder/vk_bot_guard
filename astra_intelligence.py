"""Small deterministic ASTRA 11.0 context policies, not a second language model."""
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
                or (known_name and re.search(r"дай комментарий (?:по|о|об|про) |\b(?:оцени|хорош\w*|плох\w*|странн\w*|адекватн\w*|токсичн\w*|остроумн\w*)\b", q)))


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
_DEEP = re.compile(r"\b(?:(?:по)?подробн\w*|проанализируй|анализ\w*|сравни|хронологи\w*|"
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
                and not _PERIOD.search(q)
                and not (q.startswith(("скажи ", "а скажи ", "ну скажи ")) and re.search(r"\b(?:какой|какая|каков|какова|кто|что с)\b",q)))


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
    "live": (24, 84, 12500), "addressed": (24, 12, 2800),
    "reply": (18, 32, 5500), "followup": (24, 52, 8500),
    "profile": (20, 48, 9500), "analytical": (30, 88, 16000),
    "deep": (30, 140, 28000),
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
        "live": "Сделай вывод о текущем разговоре, объясни его причину по уместным ранним эпизодам и отличи их от текущих событий. Не перечисляй имена и реплики.",
        "addressed": "Обратись к указанному собеседнику напрямую. Выполни просьбу, а не описывай его биографию. Не приписывай ему чужие слова и не говори от имени всего чата.",
        "reply": "Отреагируй непосредственно на цитируемую реплику. Не подменяй её архивным сюжетом.",
        "profile": "Дай конкретную, в том числе острую или нелестную субъективную оценку манеры общения по разным примерам. Обоснуй её; можно сравнивать и шутить. Не делай медицинских выводов и не выдумывай скрытые желания.",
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

# ASTRA 11.0 task semantics: temporal scope and answer depth are independent.
def overview_kind(query):
    q = normalized(query)
    if re.search(r"\b(?:новост\w* (?:чата|в чате)|последние события|итоги\w* (?:дня|ночи|суток|недели)|"
                 r"что (?:было|происходило|обсуждали) (?:сегодня|вчера|ночью|за|в течение|в чате)|"
                 r"обзор\w* (?:дня|чата|переписки)|хронологи\w*|как прош[её]л день)\b", q):
        return "timeline"
    if re.search(r"\b(?:раздай|распредели|придумай)\b.{0,65}\b(?:кличк\w*|рол[ьи]|прозвищ\w*)\b",q) or re.search(
            r"\b(?:дай|посоветуй)\b.{0,70}\b(?:всем|участникам|из чата|самым активным)\b",q):
        return "community"
    # Subjective community rankings are a comparison task, not a count query.
    # An explicit scope is necessary so generic questions are not misrouted.
    if re.search(r"\b(?:в чате|из чата|в беседе|из участников|среди участников|участник\w*)\b",q) and re.search(
            r"\b(?:кто (?:самый|самая|лучше|хуже)|кто .*самый|кто .*самая|кого (?:считаешь|выберешь|уважаешь)|"
            r"с кем (?:интереснее|дружить|приятнее)|рейтинг|оцени всех)\b",q):
        return "community"
    if re.search(r"\b(?:положняк|обстановк\w*|атмосфер\w*|разборки|о чем вообще тут|о чем (?:идет|идёт) диалог)\b",q) or live_request(q):
        return "live"
    return ""


def self_profile_request(query):
    return bool(re.fullmatch(r"(?:(?:скажи|расскажи|ну) )?(?:кто я(?: так(?:ой|ая))?|"
        r"что ты (?:знаешь|помнишь|думаешь) обо мне|(?:опиши|охарактеризуй) меня)(?: в чате)?",normalized(query)))


def participant_question(query, directory):
    q=normalized(query)
    if not directory or re.search(r"\b(?:marvel|марвел|персонаж\w*|фильм\w*|комикс\w*)\b",q):
        return False
    return (profile_request(q,True) or bool(re.match(r"^(?:а )?(?:кто|какой|какая)\s+",q))
            or bool(re.search(r"\b(?:как подкатить|что с ним|что с ней|что с |почему .*ведет|"
                              r"как .*общается|кого люб\w*|кто нрав\w*)",q)))


def game_continuation(query):
    return bool(re.fullmatch(r"[а-яa-z0-9 ]{2,65}\s+за\s+\d{2,4}(?: очк\w*)?",normalized(query))
                or re.fullmatch(r"(?:следующий вопрос|еще вопрос|другой вопрос|правильный ответ|ответ на вопрос)",normalized(query)))


def conversational_reference(query):
    q=normalized(query)
    return bool(game_continuation(q) or re.search(r"^(?:(?:а|ну|и) )?(?:"
        r"а? ?ты (?:не |же |так |это |сама |сам |говорила|сказала|ответила)|"
        r"это ты|ты же|почему ты|ты не|зачем ты|что ты имела|"
        r"кто прав|а если|а что насчет|а как же|почему|подробнее|продолжи|"
        r"давай поспокойнее|не будем ругаться|зачем так|не надо так|а [а-я]{3,30}$)",q))


def choose_history(query, history):
    """Keep actual same-author dialogue on elliptical turns and corrections."""
    if not history:return []
    q=normalized(query)
    if conversational_reference(query):
        return history[-6:]
    if astra_cortex.match_score(q,history[-2]["content"]):
        return history[-4:]
    return []


def expanded_query(query, history):
    if not history:return query
    q=followup_query(query,history)
    if q!=query:return q
    if conversational_reference(query) and not game_continuation(query):
        previous=history[-2]["content"]
        if previous and normalized(previous)!=normalized(query):
            return query+" "+previous[:300]
    return query


def public_dialogue_memory(raw, query, now=None):
    """Public conversation state, not personal memory or an instruction.
    A game continuation across users requires a confirmed nearby game turn.
    A correction can refer to an actual earlier ASTRA reply, even with no shared words.
    """
    try: records=json.loads(raw)
    except (ValueError,TypeError):return ""
    if not isinstance(records,list):return ""
    records=[r for r in records if isinstance(r,dict) and (now is None or
        (type(r.get("published_at")) is int and now-1800<=r["published_at"]<=now))]
    if not records:return ""
    if game_continuation(query):
        game=[r for r in records if re.search(r"сво[яе] игр|вопрос .*тема|вопрос .*очков|вопрос для",normalized(str(r.get("question",""))+" "+str(r.get("astra_reply",""))))]
        return json.dumps(game[-2:],ensure_ascii=False) if game else ""
    if conversational_reference(query):
        return json.dumps(records[-3:],ensure_ascii=False)
    return ""


def context_quality_flags(answer, query, history, coverage, overview):
    flags=[]
    occupied=sum(w.get("messages",0)>0 for w in coverage)
    represented=sum(w.get("sampled",0)>0 for w in coverage)
    if occupied>=4 and represented<max(2,occupied//2):
        flags.append("narrow_evidence_coverage")
    if overview=="timeline" and represented>=4 and len(answer.strip())<120:
        flags.append("scope_too_short")
    if conversational_reference(query) and history and re.search(r"\bя не (?:говорила|сказала|писала)\b",normalized(answer)):
        prior=history[-1]["content"]
        if astra_cortex.match_score(query,prior)>=2:
            flags.append("possible_self_contradiction")
    return flags
