# ASTRA 8.0 — cognitive architecture

This branch builds on 6.2 reliability and 7.1 ranked retrieval. No new
external service, embeddings, agent execution, or additional DeepSeek call
per request. Existing moderation, premium access and quota policies remain.

## Request path

1. Identify the current requester and direct VK reply. Reconstruct up to four
   confirmed reply links in the same chat, including transcribed audio and
   delivered ASTRA answers. A link is a reply, not evidence of friendship.
2. Read the bounded recent conversation and the user's own dialogue. Admin
   history is durable, limited to six delivered exchanges from the last 30
   minutes. Public ASTRA memory uses confirmed outgoing messages.
3. Route the request. Simple greetings skip the router and use six recent
   messages. Exact count questions still use SQL directly.
4. Archive search ranks FTS hits with a conservative lexical inflection
   fallback, balances text and transcript matches, and selects nearby context.
   Actual hits get priority during the 36,000-character archive limit;
   selected evidence is then rendered chronologically. This is not semantic
   vector search.
5. Retrieve topic-relevant notes and, for group archive queries, recent
   source-linked event summaries. Broad overview requests can use community
   notes without a specific keyword. No other participants' personal notes.
6. Compose one answer with role-appropriate length; preserve the existing
   deadline, 16-worker bound, single refund and anchored outbox delivery.

## Memory consolidation

The existing hourly memory job can emit a shared `event` in addition to
observations/opinions. Events are stored separately with validated source
message IDs and their actual discussion timestamps. Repeat topics can retain
separate occurrences; a replay with identical source IDs is idempotent.
Only events in the current peer with surviving sources are recalled. The
retention window is 90 days and maintenance caps events to 500 per chat.
The timestamp describes the source discussion, not proof the event took
place. No historical backfill or extra background API call is triggered.
The existing estimated monthly memory budget remains unchanged; it is not a
guarantee of total API spend.

## Feedback and evaluation

Reply directly to an ASTRA message with `/астра_оценка +` or
`/астра_оценка -`. The original requester or an admin can rate it. A later
rating replaces that person's previous rating for the same run; no quota is
charged and no AI request is made. A relevant previously disliked reply is
marked as such in public memory; feedback does not automatically rewrite
the system prompt or establish truth.

```sh
.venv/bin/python astra_evaluation.py --db moderator.db
```

The report reads SQLite in read-only mode. Per-version metrics include
delivered runs, actual feedback, duration percentiles, answer length,
recorded token usage, and episode/thread retrieval. No message text or user
IDs are exported. This is operational evaluation, not a semantic quality
score; actual live answers need human review.

## Deploy and verify

Use a backup and a clean test checkout before fast-forward deployment.
Schema 5 adds only tables and indexes. Existing archive and quota rows
are not rewritten or removed. Old interrupted 6.2/7.0/7.1 runs are recovered.
Run `python -m unittest discover -s tests -q` under the project's dependencies.
Test with synthetic credentials, never the live VK token. Confirm the service
and runtime prompt after restarting. The tests mock external APIs; actual
DeepSeek/VK delivery and semantic quality must be verified in the live chat.
