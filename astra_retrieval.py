"""ASTRA 11: source-grounded, time-diverse memory without an external index.

All evidence comes from the same chat and requested period. A timeline is a
bounded sample, not a reconstruction of every event. No extra storage of
private profiles, no automatic bulk upload to an API.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter

import astra_cortex
import astra_memory


def _body(row):
    return (str(row.get("text") or "") + " " + str(row.get("transcripts") or "")).strip()


def _eligible(row):
    body = _body(row)
    return bool(body and not body.lstrip().startswith("/"))


def _key(row):
    return int(row["created_at"]), int(row["id"])


def timeline(conn, peer, start, end, limit=120, author=None, query="", windows=12):
    """Cover active time slices with multiple contiguous conversation samples.

    Counts are exact for the stored archive; contents are representative samples.
    Split the actually available time range, not a possibly empty multiyear range.
    Rank in round-robin order so subsequent character caps cannot erase older bins.
    """
    limit = max(1, min(160, int(limit)))
    where = "peer_id=? AND created_at>=? AND created_at<?"
    args = [int(peer), int(start), int(end)]
    if author is not None:
        where += " AND author_id=?"
        args.append(int(author))
    first, last = conn.execute(f"SELECT MIN(created_at), MAX(created_at) FROM astra_messages WHERE {where}", args).fetchone()
    if first is None:
        return [], []
    actual_end = last + 1
    span = actual_end - first
    # Short conversations need not be artificially fragmented.
    count = max(1, min(windows, limit//4 or 1, math.ceil(span/600)))
    width = max(1, math.ceil(span/count))
    counts = conn.execute(f"""
        SELECT (created_at-?)/? AS slot, COUNT(*) AS n
        FROM astra_messages WHERE {where} GROUP BY slot ORDER BY slot
    """, (first, width, *args)).fetchall()
    active = [(first + int(slot)*width, min(actual_end,first+(int(slot)+1)*width), int(n))
              for slot,n in counts]
    per = max(1, min(20, math.ceil(limit/max(1,len(active)))))
    buckets = []
    for lo,hi,n in active:
        # Split each active window into three subintervals. Each fetch is a
        # bounded indexed tail of that subinterval, not a tail of the whole day.
        chunks = max(1,min(4,math.ceil(per/4),hi-lo))
        edges = [lo+(hi-lo)*i//chunks for i in range(chunks+1)]
        streams=[]; seen=set(); examined=0
        for a,b in zip(edges,edges[1:]):
            if b<=a: continue
            candidates=astra_memory.get_recent_context(conn,peer,limit=min(200,max(32,per*14)),
                start_at=a,end_at=b,author_id=author)
            # Prefer real speech, substantive anchors and lexical relevance.
            # Preserve nearby short reactions as well as long messages.
            examined+=len(candidates)
            candidates=[r for r in candidates if _eligible(r)]
            if not candidates: continue
            # Locally scan a wider slice for substantive recurring themes,
            # then pass a tiny contiguous block around a representative anchor.
            terms=[set(astra_cortex.word_root(w) for w in astra_cortex.terms(_body(row))[:40])
                   for row in candidates]
            frequencies=Counter(w for words in terms for w in words)
            anchor=max(range(len(candidates)),key=lambda i:(
                astra_cortex.match_score(query,_body(candidates[i])) if query else 0,
                min(12,sum(1 for w in terms[i] if frequencies[w]>=2)),
                min(120,len(_body(candidates[i]))), i))
            ordered=sorted(range(len(candidates)), key=lambda i:(abs(i-anchor),i))
            streams.append(iter([candidates[i] for i in ordered]))
        selected=[]
        while streams and len(selected)<per:
            remaining=[]
            for stream in streams:
                for row in stream:
                    if row["id"] in seen: continue
                    seen.add(row["id"]);selected.append(row);remaining.append(stream);break
                if len(selected)>=per: break
            streams=remaining
        buckets.append((lo,hi,n,selected,examined))
    output=[];rank=0
    # Reserve one record per interval before deeper samples from any interval.
    for i in range(max((len(b[3]) for b in buckets),default=0)):
        for lo,hi,n,rows,examined in buckets:
            if i>=len(rows) or len(output)>=limit: continue
            output.append(dict(rows[i], evidence_match=True,evidence_rank=rank))
            rank+=1
    return sorted(output,key=_key), [{"from":a,"to":b,"messages":n,"examined":examined} for a,b,n,_,examined in buckets]


def diversified_search(conn, peer, query, start, end, limit, author=None):
    """Recall lexical evidence across the whole period, then actual neighbours.

    Query variants are searched independently in chronological strata. This avoids
    a recent keyword flood hiding an older relevant discussion. No unrelated
    archive tail on zero hits. The result is a ranked union of real sources.
    """
    limit=max(1,min(140,int(limit)))
    where="peer_id=? AND created_at>=? AND created_at<?"
    params=[peer,start,end]
    if author is not None:
        where+=" AND author_id=?";params.append(author)
    first,last=conn.execute(f"SELECT MIN(created_at),MAX(created_at) FROM astra_messages WHERE {where}",params).fetchone()
    if first is None:return []
    span=last-first+1
    bins=max(1,min(6,math.ceil(span/3600),limit//6 or 1))
    edges=[first+span*i//bins for i in range(bins+1)]
    variants=astra_cortex.search_variants(query)[:4]
    per=max(2,min(22,math.ceil(limit/max(1,bins))))
    streams=[]
    for a,b in zip(edges,edges[1:]):
        found={}
        for variant in variants:
            for row in astra_memory.search_messages(conn,peer,variant,limit=per,start_at=a,end_at=b,author_id=author):
                if _eligible(row):found.setdefault(row["id"],row)
        scored=sorted(found.values(),key=lambda r:(astra_cortex.match_score(query,_body(r)),min(400,len(_body(r))),*_key(r)),reverse=True)
        if scored:streams.append(iter(scored[:per]))
    hits=[];seen=set()
    # Reserve roughly half of space for conversational context.
    while streams and len(hits)<max(1,limit//2):
        remaining=[]
        for stream in streams:
            for row in stream:
                if row["id"] in seen:continue
                seen.add(row["id"]);hits.append(row);remaining.append(stream);break
            if len(hits)>=max(1,limit//2):break
        streams=remaining
    result=[dict(r,evidence_match=True,evidence_rank=i) for i,r in enumerate(hits)]
    neighbors=[]
    for hit in hits:
        stamp,mid=_key(hit)
        for op,direction in (("<","DESC"),(">","ASC")):
            rows=conn.execute(f"""
                SELECT * FROM astra_messages WHERE peer_id=? AND created_at>=? AND created_at<?
                AND (created_at,id) {op} (?,?) ORDER BY created_at {direction},id {direction} LIMIT 2
            """,(peer,max(start,stamp-180),min(end,stamp+181),stamp,mid)).fetchall()
            neighbors.extend(dict(row) for row in rows if row["id"] not in seen)
    for row in astra_memory._attach_transcripts(conn,neighbors):
        if len(result)>=limit:break
        if row["id"] not in seen and _eligible(row):
            seen.add(row["id"]);result.append(dict(row,evidence_match=False,evidence_rank=len(result)))
    return sorted(result,key=_key)


def coverage(windows, rows):
    """Report actual retained evidence, not the pre-render selection."""
    entries=[]
    for window in windows:
        n=sum(window["from"] <= row["created_at"] < window["to"] for row in rows)
        entries.append(dict(window,sampled=n))
    return entries


def evidence_synthesis(raw, rows):
    """Validate a model-generated brief's references against the supplied rows.
    References make the intermediate reasoning auditable, not necessarily true.
    """
    allowed={r["id"] for r in rows}
    try:
        if not isinstance(raw,str):return ""
        match=re.search(r"\{.*\}",raw,re.S)
        data=json.loads(match.group(0) if match else raw)
        observations=data.get("observations",[])
        if not isinstance(observations,list):return ""
    except (ValueError,TypeError,AttributeError):return ""
    result=[]
    for item in observations[:12]:
        if not isinstance(item,dict):continue
        ids=item.get("sources")
        text=item.get("observation")
        if not isinstance(ids,list) or not ids or not all(type(i) is int and i in allowed for i in ids):continue
        if not isinstance(text,str) or not text.strip():continue
        result.append({"observation":text.strip()[:500],"sources":list(dict.fromkeys(ids))[:8]})
    return json.dumps(result,ensure_ascii=False) if result else ""
