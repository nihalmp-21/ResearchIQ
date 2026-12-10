import pytest

from evaluation.answer_evaluation import Question, Source, score, summarize
from generation.assistant import AnswerResult, CheckedClaim
from retrieval.types import EvidenceRecord


def test_benchmark_scores_distinct_pages_and_records_abstention():
    question = Question(
        id="q1", question="What score was reported?", expected_phrases=["90%"],
        expected_sources=[Source(paper_id="P001", page_number=3)],
    )
    evidence = [
        EvidenceRecord(source_id=str(i), paper_id="P001", page_number=page, element_type="text", content="")
        for i, page in enumerate((2, 2, 3))
    ]
    evidence[-1].element_type = "figure"
    evidence[-1].derived_from_vlm = True
    evidence.append(evidence[-1].model_copy(update={"source_id": "2:VQA", "retrieval": {"how": "visual_qa"}}))
    answer = AnswerResult(
        "answered", "The paper reported 90%.",
        claims=[CheckedClaim("The paper reported 90%.", ["2"], "finding", "supported")],
        citations=[{"paper_id": "P001", "page_number": 3}], evidence=evidence,
    )
    case = score(question, answer, k=2)
    assert case["passed"]
    assert case["retrieved_ids"] == ["0", "1", "2"]
    assert case["retrieval"] == pytest.approx(
        {"recall@k": 1.0, "precision@k": 0.5, "mrr": 0.5, "ndcg@k": 0.6309297536}
    )

    missing = Question(id="q2", question="What GPU was used?", expect_abstention=True)
    abstention = score(missing, AnswerResult("abstained", "Insufficient evidence."), k=2)
    assert abstention["passed"]
    summary = summarize([dict(case, latency_s=2.0), dict(abstention, latency_s=4.0)], {})
    assert summary["answer"] == {"correctness": 1.0, "groundedness": 1.0}
    assert summary["citation_accuracy"] == 1.0
    assert summary["latency"]["p95_s"] == 4.0
