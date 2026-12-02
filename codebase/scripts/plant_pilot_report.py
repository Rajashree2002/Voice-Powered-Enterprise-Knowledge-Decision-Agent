"""Aggregate Voice Copilot JSON exports. Annotate each case with relevant_sources to score retrieval."""
import argparse
from collections import Counter
import json
from math import ceil
from pathlib import Path
from statistics import mean


def percentiles(values):
    ordered = sorted(value for value in values if value is not None)
    return {f"p{rank}": ordered[ceil(len(ordered) * rank / 100) - 1] if ordered else None
            for rank in (50, 95)}


def score(session):
    expected = set(session.get("relevant_sources") or [])
    if not expected:
        return None
    ranked = list(dict.fromkeys(row.get("ticket_id") or row.get("source")
                                for row in (session.get("citations") or [])))[:5]
    matches = [index for index, source in enumerate(ranked, start=1) if source in expected]
    return (len(matches) / 5, len(matches) / len(expected), 1 / matches[0] if matches else 0)


def summarize(sessions, cost_usd=None):
    scores = [result for session in sessions if (result := score(session)) is not None]
    turns = [turn for session in sessions for turn in session.get("turns", [])]
    outcomes = Counter(session.get("outcome") or "unrecorded" for session in sessions)
    resolved = outcomes["fault-resolved"] + outcomes["work-order-raised"]
    return {
        "sessions": len(sessions),
        "language_coverage": dict(Counter(session.get("language") or "unrecorded" for session in sessions)),
        "outcomes": dict(outcomes),
        "task_completion_rate": resolved / len(sessions) if sessions else None,
        "first_audio_ms": percentiles(turn.get("first_audio_ms") for turn in turns),
        "voice_turn_ms": percentiles(turn.get("end_to_end_ms") for turn in turns),
        "time_to_outcome_ms": percentiles(session.get("time_to_outcome_ms") for session in sessions),
        "precision_at_5": mean(row[0] for row in scores) if scores else None,
        "recall_at_5": mean(row[1] for row in scores) if scores else None,
        "mrr": mean(row[2] for row in scores) if scores else None,
        "scored_cases": len(scores),
        "cost_per_resolved_query_usd": cost_usd / resolved if cost_usd is not None and resolved else None,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--cost-usd", type=float, help="Total measured cost for the included sessions")
    arguments = parser.parse_args()
    if arguments.cost_usd is not None and arguments.cost_usd < 0:
        parser.error("--cost-usd must be nonnegative")
    reports = [json.loads(path.read_text(encoding="utf-8")) for path in arguments.reports]
    print(json.dumps(summarize(reports, arguments.cost_usd), indent=2))
