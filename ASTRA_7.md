# ASTRA 7.1

Includes 7.0 bounded retrieval. FTS text candidates use SQLite rank (ascending); transcript matches are appended and deduplicated. Read-only aggregate operational report: `python astra_evaluation.py --db moderator.db`. Metrics are not semantic quality scores. No new API calls or schema changes. Run full regression tests before deployment. Episodic consolidation, social intelligence and semantic evaluation are not implemented.
