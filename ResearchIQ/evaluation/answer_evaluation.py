"""Run an annotated benchmark against the configured ResearchIQ index."""
from __future__ import annotations

import argparse
import json
import math
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, median
from uuid import uuid4

from pydantic import BaseModel, Field

from config import settings, setup_logging
from generation.assistant import AnswerResult
from ui.services import build_services

EVAL_DIR = Path(__file__).resolve().parent


class Source(BaseModel, frozen=True):
    paper_id: str = Field(min_length=1)
    page_number: int = Field(ge=1)


class Question(BaseModel):
    id: str = Field(min_length=1)
    question: str = Field(min_length=1)
    type: str = "factual"
    expected_sources: list[Source] = Field(default_factory=list)
    expected_phrases: list[str] = Field(default_factory=list)
    expect_abstention: bool = False
    paper_ids: list[str] | None = None


def score(question: Question, result: AnswerResult, k: int) -> dict:
    expected = set(question.expected_sources)
    # Rank distinct paper pages in the order in which they reach generation.
    retrieved = [e for e in result.evidence if e.retrieval.get("how") != "visual_qa"]
    pages = list(dict.fromkeys(Source(paper_id=e.paper_id, page_number=e.page_number)
                               for e in retrieved if e.page_number))
    hits = [i for i, page in enumerate(pages[:k], 1) if page in expected]
    retrieval = None
    if expected:
        ideal_dcg = sum(1 / math.log2(i + 1) for i in range(1, min(k, len(expected)) + 1))
        retrieval = {
            "recall@k": len(hits) / len(expected),
            "precision@k": len(hits) / k,
            "mrr": 1 / hits[0] if hits else 0.0,
            "ndcg@k": sum(1 / math.log2(i + 1) for i in hits) / ideal_dcg,
        }

    citations = {(c["paper_id"], c["page_number"]) for c in result.citations}
    target_pages = {(s.paper_id, s.page_number) for s in expected}
    answer = " ".join(result.answer.casefold().split())
    missing = [p for p in question.expected_phrases if " ".join(p.casefold().split()) not in answer]
    answered = result.status in ("answered", "partial")
    correct = result.status == "abstained" if question.expect_abstention else answered and not missing
    grounded = 0.0
    if answered and result.claims:
        grounded = sum(c.status == "supported" for c in result.claims) / len(result.claims)
    citation_accuracy = len(citations & target_pages) / len(citations) if citations else 0.0
    failures = []
    if not correct:
        failures.append(f"Status {result.status}; missing phrases: {missing}")
    if not question.expect_abstention and not target_pages.issubset(citations):
        failures.append("One or more expected pages were not cited.")
    if not question.expect_abstention and grounded != 1:
        failures.append("One or more claims lacked full support.")
    return {
        "id": question.id, "type": question.type, "question": question.question,
        "status": result.status, "answer": result.answer, "passed": not failures,
        "failure_reason": " ".join(failures),
        "expected_sources": [s.model_dump() for s in question.expected_sources],
        "retrieved_ids": [e.source_id for e in retrieved],
        "retrieval": retrieval, "correctness": float(correct),
        "groundedness": None if question.expect_abstention else grounded,
        "citation_accuracy": None if question.expect_abstention else citation_accuracy,
    }


def summarize(cases: list[dict], stages: dict[str, list[float]]) -> dict:
    retrieval = [c["retrieval"] for c in cases if c["retrieval"] is not None]
    durations = sorted(c["latency_s"] for c in cases)

    def average(key: str) -> float | None:
        values = [c[key] for c in cases if c[key] is not None]
        return mean(values) if values else None

    return {
        "n_questions": len(cases),
        "retrieval": {key: mean(r[key] for r in retrieval) for key in retrieval[0]} if retrieval else {},
        "answer": {"correctness": average("correctness"), "groundedness": average("groundedness")},
        "citation_accuracy": average("citation_accuracy"),
        "latency": {
            "mean_s": mean(durations), "p50_s": median(durations),
            "p95_s": durations[math.ceil(0.95 * len(durations)) - 1], "max_s": durations[-1],
            "stages": {name: mean(values) for name, values in stages.items()},
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--questions", type=Path, default=EVAL_DIR / "questions.json")
    parser.add_argument("--output", type=Path, default=EVAL_DIR / "results" / "eval_results.json")
    parser.add_argument("-k", type=int, default=5)
    args = parser.parse_args(argv)
    if args.k < 1:
        parser.error("K must be positive")
    try:
        rows = json.loads(args.questions.read_text(encoding="utf-8"))
        if not isinstance(rows, list) or not rows:
            raise ValueError("expected a non-empty JSON array")
        questions = [Question.model_validate(row) for row in rows]
    except (OSError, ValueError) as exc:
        parser.error(f"could not load benchmark questions: {exc}")
    if len({q.id for q in questions}) != len(questions):
        parser.error("question IDs must be unique")
    for q in questions:
        if not q.expect_abstention and (not q.expected_sources or not q.expected_phrases
                                        or any(not p.strip() for p in q.expected_phrases)):
            parser.error(f"{q.id}: provide expected source pages and non-blank answer phrases")
    if not settings.gemini_api_key:
        parser.error("configure GEMINI_API_KEY before running a live benchmark")

    setup_logging()
    services = build_services()
    cases = []
    stages: dict[str, list[float]] = defaultdict(list)
    try:
        indexed = {p["paper_id"] for p in services.store.list_papers(status="indexed")}
        required = {s.paper_id for q in questions for s in q.expected_sources}
        required.update(p for q in questions for p in (q.paper_ids or []))
        if not indexed or required - indexed:
            parser.error(f"index the benchmark corpus first; missing paper IDs: {sorted(required - indexed)}")
        for q in questions:
            start = time.perf_counter()
            result = services.assistant.ask(q.question, session_key=uuid4().hex, paper_ids=q.paper_ids)
            elapsed = time.perf_counter() - start
            case = score(q, result, args.k)
            case["latency_s"] = elapsed
            cases.append(case)
            for name, seconds in result.timings.items():
                stages[name].append(seconds)
            print(f"{q.id}: {result.status} ({elapsed:.2f}s)", flush=True)
    finally:
        services.qdrant.close()

    report = {"run_at": datetime.now(timezone.utc).isoformat(), "k": args.k,
              "summary": summarize(cases, stages), "cases": cases}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temp = args.output.with_name(f".{args.output.name}.{uuid4().hex}.tmp")
    temp.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    temp.replace(args.output)
    print(f"Results: {args.output}")
    return int(any(c["status"] == "error" for c in cases))


if __name__ == "__main__":
    raise SystemExit(main())
