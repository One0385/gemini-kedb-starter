from pathlib import Path

from gemini_kedb.eval_runner import run_eval
from gemini_kedb.store import InMemoryKnownErrorStore
from gemini_kedb.triage import OfflineBM25TriageEngine, TriageService

_ROOT = Path(__file__).resolve().parents[1]
_FIXTURE = _ROOT / "data" / "sample_incidents.json"
_GOLDEN = _ROOT / "evals" / "golden_cases.json"


def test_golden_eval_suite_meets_accuracy_and_zero_leak_thresholds() -> None:
    store = InMemoryKnownErrorStore.from_json_file(_FIXTURE)
    triage = TriageService(store=store, engine=OfflineBM25TriageEngine())

    report = run_eval(_GOLDEN, triage)

    assert report.total_cases == 12
    assert report.top1_accuracy >= 0.85
    assert report.recall_at_3 == 1.0
    assert report.unapproved_leak_rate == 0.0
    assert report.false_positive_rate == 0.0
    assert report.citation_fidelity == 1.0
    assert report.p95_latency_ms >= 0.0
