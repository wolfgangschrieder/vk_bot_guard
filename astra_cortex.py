"""Bounded, deterministic retrieval helpers. No network calls or profile inference."""
import re

_STOP = set("что кто как где когда почему зачем какой какая какие это этот эта эти про для или был была были мне меня тебе тебя его ее они она мы вы наш ваш чат чате астра расскажи вспомни пожалуйста думаешь скажешь".split())

def terms(text):
    words = re.findall(r"[^\W\d_]+", str(text or "").casefold().replace("ё", "е"))
    return list(dict.fromkeys(w for w in words if len(w) >= 3 and w not in _STOP))

def search_variants(query):
    """Exact query first, then bounded individual keywords for recall."""
    return list(dict.fromkeys([str(query).strip(), *terms(query)[:5]])) if str(query or "").strip() else []

def select_evidence(hits, neighbors, limit):
    """Never let newer neighbors displace the actual search hits."""
    limit = max(1, min(200, int(limit)))
    key = lambda row: (int(row["created_at"]), int(row["id"]))
    selected = {int(r["id"]): r for r in sorted(hits, key=key, reverse=True)[:limit]}
    for row in sorted(neighbors, key=key, reverse=True):
        if len(selected) >= limit:
            break
        selected.setdefault(int(row["id"]), row)
    return sorted(selected.values(), key=key)

def archive_limit(query, has_search, author_id):
    if re.search(r"подробн|анализ|весь архив|за месяц|за неделю|хронологи", str(query).casefold()):
        return 160
    return 80 if has_search or author_id else 60

def rank_notes(rows, query):
    wanted = set(terms(query))
    if not wanted:
        return []
    scored = [(len(wanted.intersection(terms(r["topic"]+" "+r["note"]))), r) for r in rows]
    return [r for score,r in sorted(scored,key=lambda x:(x[0],x[1]["updated_at"]),reverse=True) if score]
