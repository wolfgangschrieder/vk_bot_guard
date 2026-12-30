"""Read-only operational evaluation. No chat content, user IDs or secrets exported."""
import argparse
import json
import math
import sqlite3
from pathlib import Path


def report(conn):
    rows = conn.execute("""
        SELECT prompt_version, COUNT(*),
        SUM(CASE WHEN status='done' THEN 1 ELSE 0 END),
        SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END),
        AVG(CASE WHEN completed_at>=created_at THEN completed_at-created_at END),
        AVG(CASE WHEN status='done' THEN length(response_text) END)
        FROM astra_ai_runs GROUP BY prompt_version ORDER BY prompt_version
    """)
    keys = ("version","runs","done","failed","mean_duration_seconds","mean_answer_chars")
    return [dict(zip(keys,row)) for row in rows]


def _percentile(values, p):
    values = sorted(values)
    return values[max(0, math.ceil(len(values)*p)-1)] if values else None


def detailed_report(conn):
    """Aggregate metrics, compatible with databases from older ASTRA versions."""
    result = report(conn)
    tables = {x[0] for x in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    columns = {x[1] for x in conn.execute("PRAGMA table_info(astra_ai_runs)")}
    for item in result:
        version = item["version"]
        durations = [x[0] for x in conn.execute("""
            SELECT completed_at-created_at FROM astra_ai_runs WHERE prompt_version=?
            AND status='done' AND completed_at>=created_at
        """, (version,))]
        item["p50_done_seconds"] = _percentile(durations, .50)
        item["p95_done_seconds"] = _percentile(durations, .95)
        item["done_over_75_seconds"] = sum(n>75 for n in durations)
        item["short_answers_250_or_less"] = conn.execute("""
            SELECT COUNT(*) FROM astra_ai_runs WHERE prompt_version=? AND status='done'
            AND length(response_text) BETWEEN 1 AND 250
        """, (version,)).fetchone()[0]
        item["feedback_positive"] = item["feedback_negative"] = None
        if "astra_reply_feedback" in tables and "id" in columns:
            item["feedback_positive"], item["feedback_negative"] = conn.execute("""
                SELECT COALESCE(SUM(f.rating=1),0),COALESCE(SUM(f.rating=-1),0)
                FROM astra_reply_feedback f JOIN astra_ai_runs r ON r.id=f.run_id AND r.peer_id=f.peer_id
                WHERE r.prompt_version=?
            """, (version,)).fetchone()
        item["confirmed_delivered_runs"] = None
        if "astra_public_replies" in tables and "id" in columns:
            item["confirmed_delivered_runs"] = conn.execute("""
                SELECT COUNT(DISTINCT p.run_id) FROM astra_public_replies p
                JOIN astra_ai_runs r ON r.id=p.run_id AND r.peer_id=p.peer_id
                WHERE r.prompt_version=?
            """, (version,)).fetchone()[0]
        if "request_json" in columns:
            calls = tokens = runs_with_usage = episode_runs = thread_runs = 0
            memory_runs = followup_runs = quote_runs = repeat_remaining = 0
            archive_sizes = {}
            stage_times = {}
            timings_present = 0
            style_retries = 0
            intent_modes, quality_flags = {}, {}
            public_memory_runs = local_route_runs = 0
            input_sizes, answer_prompt_tokens = [], []
            timeline_runs = synthesis_runs = public_dialogue_runs = 0
            coverage_ratios, spans = [], []
            for (raw,) in conn.execute("SELECT request_json FROM astra_ai_runs WHERE prompt_version=?", (version,)):
                try:
                    data = json.loads(raw)
                    if not isinstance(data, dict):
                        continue
                except (TypeError, ValueError):
                    continue
                context = data.get("context_selection") or {}
                if isinstance(context, dict):
                    public_memory_runs += bool(context.get("public_memory_present"))
                    local_route_runs += context.get("route_reason") in {"local_live", "local_addressed","local_timeline","local_self","local_community","local_game"}
                    timeline_runs += bool(context.get("timeline_memory_present"))
                    synthesis_runs += bool(context.get("evidence_synthesis"))
                    public_dialogue_runs += bool(context.get("public_dialogue_present"))
                    windows = context.get("time_windows")
                    if isinstance(windows,list) and windows:
                        occupied=[w for w in windows if isinstance(w,dict) and w.get("messages",0)>0]
                        if occupied:
                            coverage_ratios.append(round(100*sum(w.get("sampled",0)>0 for w in occupied)/len(occupied),1))
                    span=context.get("archive_span_seconds")
                    if type(span) is int and span>=0 and context.get("archive_count"):
                        spans.append(span)
                    mode = context.get("intent_mode")
                    if mode in {"casual","general","live","addressed","reply","followup","profile","analytical","deep"}:
                        intent_modes[mode] = intent_modes.get(mode, 0) + 1
                    for flag in context.get("quality_flags") or []:
                        if flag in {"near_copy","too_long_for_turn","unsupported_action","formulaic_opening","scope_too_short","possible_self_contradiction","narrow_evidence_coverage"}:
                            quality_flags[flag] = quality_flags.get(flag, 0) + 1
                    chars = context.get("answer_input_chars")
                    if type(chars) is int and chars > 0:
                        input_sizes.append(chars)
                    episode_runs += bool(context.get("episode_memory_present"))
                    thread_runs += bool(context.get("thread_count"))
                    memory_runs += bool(context.get("memory_present"))
                    followup_runs += bool(context.get("followup_context"))
                    quote_runs += bool(context.get("quote_source_id"))
                    repeat_remaining += bool(context.get("repeat_detected_remaining"))
                    size = context.get("archive_selected_count")
                    if type(size) is int and size >= 0:
                        key = str(size)
                        archive_sizes[key] = archive_sizes.get(key, 0) + 1
                stages = data.get("stage_ms")
                if isinstance(stages, dict) and stages:
                    timings_present += 1
                    for stage, ms in stages.items():
                        if type(ms) is int and ms >= 0:
                            stage_times.setdefault(stage, []).append(ms)
                api_calls = data.get("api_calls")
                if not isinstance(api_calls, list):
                    continue
                measured = False
                for call in api_calls:
                    if not isinstance(call, dict):
                        continue
                    calls += 1
                    style_retries += call.get("stage") == "style_retry"
                    usage = call.get("usage")
                    if isinstance(usage, dict):
                        if call.get("stage") == "answer" and type(usage.get("prompt_tokens")) is int:
                            answer_prompt_tokens.append(usage["prompt_tokens"])
                        n = usage.get("total_tokens")
                        if type(n) is not int:
                            a,b = usage.get("prompt_tokens"),usage.get("completion_tokens")
                            n = a+b if type(a) is int and type(b) is int else None
                        if type(n) is int and n >= 0:
                            tokens += n
                            measured = True
                runs_with_usage += measured
            item.update(recorded_api_calls=calls, recorded_tokens=tokens,
                        runs_with_token_usage=runs_with_usage, episode_context_runs=episode_runs,
                        thread_context_runs=thread_runs, memory_context_runs=memory_runs,
                        followup_context_runs=followup_runs, confirmed_quote_runs=quote_runs,
                        style_retry_calls=style_retries, repeat_remaining_runs=repeat_remaining,
                        public_memory_context_runs=public_memory_runs, local_route_runs=local_route_runs,
                        intent_modes=intent_modes, quality_flags=quality_flags,
                        timeline_runs=timeline_runs, evidence_synthesis_runs=synthesis_runs,
                        public_dialogue_runs=public_dialogue_runs,
                        median_temporal_coverage_pct=_percentile(coverage_ratios,.50),
                        median_archive_span_seconds=_percentile(spans,.50),
                        p50_answer_input_chars=_percentile(input_sizes,.50),
                        p95_answer_input_chars=_percentile(input_sizes,.95),
                        p50_answer_prompt_tokens=_percentile(answer_prompt_tokens,.50),
                        p95_answer_prompt_tokens=_percentile(answer_prompt_tokens,.95),
                        archive_selection_sizes=archive_sizes, runs_with_stage_timings=timings_present,
                        stage_latency_ms={name: {"count": len(values),
                            "p50": _percentile(values, .50), "p95": _percentile(values, .95)}
                            for name, values in sorted(stage_times.items())})
    return result


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--db",default="moderator.db")
    parser.add_argument("--basic",action="store_true")
    args=parser.parse_args()
    with sqlite3.connect(Path(args.db).resolve().as_uri()+"?mode=ro",uri=True) as conn:
        print(json.dumps(report(conn) if args.basic else detailed_report(conn),ensure_ascii=False,indent=2))
