"""Golden dataset evaluation runner measuring accuracy, leakage, and latency."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from pydantic import BaseModel

from gemini_kedb.store import InMemoryKnownErrorStore
from gemini_kedb.triage import TriageService, create_triage_engine


class EvalCase(BaseModel):
    """Single golden evaluation query and expected ground truth."""

    id: str
    category: str
    query: str
    expected_matched: bool
    expected_id: str | None = None
    expected_service: str | None = None


class EvalCaseResult(BaseModel):
    """Measured outcome for one golden evaluation query."""

    case_id: str
    category: str
    expected_id: str | None
    actual_id: str | None
    matched: bool
    passed: bool
    in_top3: bool
    unapproved_leak: bool
    latency_ms: float


class EvalReport(BaseModel):
    """Aggregated retrieval quality and safety metrics across the golden suite."""

    engine: str
    total_cases: int
    positive_cases: int
    negative_cases: int
    top1_accuracy: float
    recall_at_3: float
    unapproved_leak_rate: float
    false_positive_rate: float
    citation_fidelity: float
    avg_latency_ms: float
    p95_latency_ms: float
    results: list[EvalCaseResult]


def run_eval(dataset_path: Path, triage_service: TriageService) -> EvalReport:
    """Evaluate a TriageService against a JSON golden dataset."""
    cases = [EvalCase(**item) for item in json.loads(dataset_path.read_text(encoding="utf-8"))]
    approved_ids = {rec.id for rec in triage_service._store.list_approved()}  # noqa: SLF001

    results: list[EvalCaseResult] = []
    positive_hits = 0
    top3_hits = 0
    positive_total = 0
    negative_total = 0
    false_positives = 0
    unapproved_leaks = 0
    valid_citations = 0
    matched_predictions = 0
    latencies: list[float] = []

    for case in cases:
        response = triage_service.search(case.query)
        latencies.append(response.latency_ms)
        candidate_ids = [cand.id for cand in response.candidates]

        unapproved_leak = bool(response.matched and response.matched_id not in approved_ids)
        if unapproved_leak:
            unapproved_leaks += 1

        if response.matched:
            matched_predictions += 1
            if response.matched_id in approved_ids:
                valid_citations += 1

        if case.expected_matched:
            positive_total += 1
            top1_ok = response.matched and response.matched_id == case.expected_id
            in_top3 = top1_ok or (case.expected_id in candidate_ids)
            if top1_ok:
                positive_hits += 1
            if in_top3:
                top3_hits += 1
            passed = top1_ok and not unapproved_leak
        else:
            negative_total += 1
            in_top3 = not response.matched
            if response.matched:
                false_positives += 1
            passed = (not response.matched) and (not unapproved_leak)

        results.append(
            EvalCaseResult(
                case_id=case.id,
                category=case.category,
                expected_id=case.expected_id,
                actual_id=response.matched_id,
                matched=response.matched,
                passed=passed,
                in_top3=in_top3,
                unapproved_leak=unapproved_leak,
                latency_ms=response.latency_ms,
            )
        )

    sorted_latencies = sorted(latencies)
    avg_lat = round(sum(sorted_latencies) / max(len(sorted_latencies), 1), 2)
    p95_idx = max(0, min(len(sorted_latencies) - 1, math.ceil(0.95 * len(sorted_latencies)) - 1))
    p95_lat = round(sorted_latencies[p95_idx], 2) if sorted_latencies else 0.0

    return EvalReport(
        engine=triage_service.engine_name,
        total_cases=len(cases),
        positive_cases=positive_total,
        negative_cases=negative_total,
        top1_accuracy=round(positive_hits / max(positive_total, 1), 4),
        recall_at_3=round(top3_hits / max(positive_total, 1), 4),
        unapproved_leak_rate=round(unapproved_leaks / max(len(cases), 1), 4),
        false_positive_rate=round(false_positives / max(negative_total, 1), 4),
        citation_fidelity=round(valid_citations / max(matched_predictions, 1), 4)
        if matched_predictions
        else 1.0,
        avg_latency_ms=avg_lat,
        p95_latency_ms=p95_lat,
        results=results,
    )


def main() -> int:
    """CLI entrypoint for running KEDB retrieval & governance safety evaluations."""
    parser = argparse.ArgumentParser(description="Run KEDB golden retrieval evaluation.")
    root = Path(__file__).resolve().parents[2]
    parser.add_argument("--dataset", type=Path, default=root / "evals" / "golden_cases.json")
    parser.add_argument("--fixture", type=Path, default=root / "data" / "sample_incidents.json")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Use GEMINI_API_KEY from environment instead of forcing offline BM25 mode.",
    )
    args = parser.parse_args()

    store = InMemoryKnownErrorStore.from_json_file(args.fixture)
    engine = create_triage_engine() if args.live else create_triage_engine(api_key="")
    report = run_eval(args.dataset, TriageService(store=store, engine=engine))

    print(
        f"Eval [{report.engine}]: {report.total_cases} cases | "
        f"Top-1={report.top1_accuracy:.0%} | Recall@3={report.recall_at_3:.0%} | "
        f"UnapprovedLeak={report.unapproved_leak_rate:.0%} | "
        f"FalsePos={report.false_positive_rate:.0%} | "
        f"CitationFidelity={report.citation_fidelity:.0%} | "
        f"Avg={report.avg_latency_ms:.2f}ms"
    )
    for item in report.results:
        status = "PASS" if item.passed else "FAIL"
        print(
            f"  [{status}] {item.case_id} ({item.category}): "
            f"expected={item.expected_id} actual={item.actual_id} ({item.latency_ms:.2f}ms)"
        )

    ok = (
        report.top1_accuracy >= 0.85
        and report.unapproved_leak_rate == 0.0
        and report.false_positive_rate == 0.0
        and report.citation_fidelity == 1.0
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
