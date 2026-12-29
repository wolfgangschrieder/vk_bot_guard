"""Bounded, deterministic retrieval helpers. No network calls or profile inference."""
import re

_STOP = set("что кто как где когда почему зачем какой какая какие это этот эта эти про для или был была были мне меня тебе тебя его ее они она мы вы наш ваш чат чате астра расскажи вспомни пожалуйста думаешь скажешь скажи ответь дай комментарий сейчас сегодня вчера обстановка обстановку последнее пожалуйста".split())

def terms(text):
    words = re.findall(r"[^\W\d_]+", str(text or "").casefold().replace("ё", "е"))
    return list(dict.fromkeys(w for w in words if len(w) >= 3 and w not in _STOP))

def word_root(word):
    # Small lexical fallback, not a full morphological analyzer.
    word = str(word).casefold().replace("ё", "е")
    for ending in ("ами", "ями", "ого", "ему", "ому", "ах", "ях", "ов", "ев",
                   "ом", "ем", "ой", "ей", "ам", "ям", "а", "я", "ы", "и", "у", "ю", "е", "о"):
        if word.endswith(ending) and len(word)-len(ending) >= 5 and re.fullmatch(r"[а-я]+", word):
            return word[:-len(ending)]
    return word


def match_score(query, text):
    """Lexical relevance, with conservative Russian inflection matching."""
    wanted = set(terms(query))
    actual = {word_root(word) for word in terms(text)}
    return sum(word_root(word) in actual for word in wanted)


def search_variants(query):
    """Exact query first, then bounded individual keywords for recall."""
    return list(dict.fromkeys([str(query).strip(), *terms(query)[:5]])) if str(query or "").strip() else []

def select_evidence(hits, neighbors, limit):
    """Never let newer neighbors displace the actual search hits."""
    limit = max(1, min(200, int(limit)))
    key = lambda row: (int(row["created_at"]), int(row["id"]))
    selected = {}
    for row in hits:
        selected.setdefault(int(row["id"]), row)
        if len(selected) >= limit:
            break
    for row in sorted(neighbors, key=lambda r: (int(r.get("evidence_distance", 999)), -key(r)[0], -key(r)[1])):
        if len(selected) >= limit:
            break
        selected.setdefault(int(row["id"]), row)
    return sorted(selected.values(), key=key)

def archive_limit(query, has_search, author_id):
    if re.search(r"подробн|анализ|весь архив|за месяц|за неделю|хронологи", str(query).casefold()):
        return 160
    return 80 if has_search or author_id else 60

def overview_request(query):
    """Explicit requests for a broad chat overview, not every vague question."""
    normalized = str(query or "").casefold().replace("ё", "е")
    return bool(re.search(r"что обсуждали(?: в чате)?(?: за | сегодня| вчера|$)|"
                          r"(?:обзор|итоги|сводка|хронология) (?:чата|переписки|дня|недели)|"
                          r"(?:что происходило|что было) (?:в чате|ночью|сегодня|вчера)|"
                          r"(?:доложи|оцени|прокомментируй|дай комментарий) (?:обстановк|атмосфер)|"
                          r"(?:итоги|обзор) (?:ноч[ьи]|суток|дня)|"
                          r"что (?:тут|здесь) происходило", normalized.rstrip("?!. ")))


def rank_notes(rows, query):
    wanted = set(terms(query))
    if not wanted:
        return []
    scored = [(match_score(query, r["topic"]+" "+r["note"]), r) for r in rows]
    return [r for score,r in sorted(scored,key=lambda x:(x[0],x[1]["updated_at"]),reverse=True) if score]
