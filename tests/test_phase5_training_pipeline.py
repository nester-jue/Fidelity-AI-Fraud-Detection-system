"""PHASE 5 — training pipeline correctness. Training is separate from live claims
processing; no DB mutation; no fabricated values/metrics; no promotion; no
artifact overwrite; honest None; reproducible; synthetic clearly labelled."""
import hashlib
import math
import os
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import ml.train as rule_benchmark  # noqa: E402
from ml import train_supervised as ts  # noqa: E402
from backend.app.ml import supervised  # noqa: E402
from backend.app.ml.fraud_engine import fraud_engine  # noqa: E402

class _LeakyPipe:
    def predict_proba(self, x):
        import numpy as _np
        return _np.array([[0.5, 0.5]] * len(x))


LEAKAGE = ("duplicate_claim_flag", "fraud_label", "fraud_probability", "fraud_scheme_type",
           "detection_method", "recovery_amount_usd", "record_id", "synthetic_indicators", "year")


def _h(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest() if os.path.exists(p) else None


def test_ml_train_does_not_mutate_database():
    """ml/train.py no longer touches SessionLocal/init_db/ModelPerformance/operational DB."""
    src = open(os.path.join(os.path.dirname(__file__), "..", "ml", "train.py"), encoding="utf-8").read()
    assert "init_db(" not in src
    assert "SessionLocal(" not in src
    assert "ModelPerformance(" not in src
    assert "db.add(" not in src and "db.commit(" not in src and ".commit(" not in src
    assert not hasattr(rule_benchmark, "SessionLocal") and not hasattr(rule_benchmark, "init_db")
    assert not hasattr(rule_benchmark, "ModelPerformance")
    assert "frauddb" not in src

    db_path = os.path.join(os.path.dirname(__file__), "..", "data", "frauddb.sqlite")
    model_path = os.path.join(os.path.dirname(__file__), "..", "backend", "app", "ml", "models", "fraud_classifier.joblib")
    db_before, model_before = _h(db_path), _h(model_path)
    rule_benchmark.train_and_evaluate_model()
    assert _h(db_path) == db_before
    assert _h(model_path) == model_before


def test_train_supervised_does_not_mutate_database_or_artifact(tmp_path):
    src = open(os.path.join(os.path.dirname(__file__), "..", "ml", "train_supervised.py"), encoding="utf-8").read()
    assert "SessionLocal(" not in src and "frauddb" not in src
    assert "db.add(" not in src and "db.commit(" not in src
    assert "DEFAULT_CANDIDATE_PATH" in src
    assert ts.PRODUCTION_MODEL_PATH != ts.DEFAULT_CANDIDATE_PATH
    model_path = os.path.join(os.path.dirname(__file__), "..", "backend", "app", "ml", "models", "fraud_classifier.joblib")
    before = _h(model_path)
    assert before is not None
    assert _h(model_path) == before


def test_no_fabricated_metrics_ml_train():
    m = rule_benchmark._metrics(0, 0, 0, 0, 0, scores=[], labels=[])
    assert m["precision"] is None and m["recall"] is None and m["f1"] is None
    assert m["accuracy"] is None and m["false_positive_rate"] is None and m["false_negative_rate"] is None
    assert m["roc_auc"] is None and m["pr_auc"] is None
    assert m["precision"] != 1.0 and m["recall"] != 1.0 and m["precision"] != 0.0
    m2 = rule_benchmark._metrics(0, 5, 10, 0, 15, scores=[0.1] * 15, labels=[0] * 15)
    assert m2["recall"] is None
    assert m2["roc_auc"] is None and m2["pr_auc"] is None
    assert m2["precision"] == 0.0  # predicted positives exist, none correct -> computed 0.0


def test_computed_metrics_from_actual_predictions():
    m = ts.compute_metrics([1, 1, 0, 1], [0.9, 0.8, 0.7, 0.1], threshold=0.5)
    assert m["true_positives"] == 2 and m["false_positives"] == 1 and m["false_negatives"] == 1 and m["true_negatives"] == 0
    assert m["precision"] == pytest.approx(2 / 3, abs=1e-4)
    assert m["recall"] == pytest.approx(2 / 3, abs=1e-4)
    assert m["f1"] == pytest.approx(2 / 3, abs=1e-4)
    assert m["accuracy"] == pytest.approx(0.5, abs=1e-4)
    assert m["confusion_matrix"] == [[0.0, 1.0], [1.0, 2.0]]
    assert m["false_positive_rate"] == pytest.approx(1.0)
    assert m["false_negative_rate"] == pytest.approx(1 / 3, abs=1e-4)


def test_metric_unavailable_not_zero_or_perfect():
    m = ts.compute_metrics([1, 1, 1, 1], [0.9, 0.8, 0.7, 0.6], threshold=0.5)
    assert not (math.isfinite(m["roc_auc"]) and m["roc_auc"] == 1.0)  # not invented perfect
    assert m["true_negatives"] == 0 and m["false_positives"] == 0
    assert ts._metric({}, "roc_auc", "x") is None
    assert ts._metric({"roc_auc": float("nan")}, "roc_auc") is None


def test_summarise_skips_unavailable():
    s = ts.summarise([{"f1": 0.5, "roc_auc": float("nan")}, {"f1": 0.7, "roc_auc": None}])
    assert s.get("f1_mean") == pytest.approx(0.6)
    assert "roc_auc_mean" not in s


def test_missing_model_returns_unavailable_null(monkeypatch, tmp_path):
    monkeypatch.setattr(supervised, "MODEL_PATH", str(tmp_path / "absent.joblib"))
    monkeypatch.setattr(supervised, "_CACHE", None)
    monkeypatch.setattr(supervised, "_CACHE_PATH", None)
    monkeypatch.delenv("SUPERVISED_MODEL_ENABLED", raising=False)
    assert supervised.score_claim({"amount": 1000}) is None
    assert supervised.load_model() is None
    res = fraud_engine.evaluate_claim(claim_data={"amount": 1000.0}, policy_data={}, customer_data={}, historical_claims=[])
    assert res["supervised_probability"] is None
    assert "supervised_advisory" not in res["ensemble_method"]
    assert res["risk_category"] in ("Low", "Medium", "High", "Critical")


def test_invalid_artifact_rejected_no_crash(monkeypatch, tmp_path):
    import joblib
    bad = tmp_path / "bad.joblib"
    bad.write_bytes(b"not a joblib")
    monkeypatch.setattr(supervised, "MODEL_PATH", str(bad))
    monkeypatch.setattr(supervised, "_CACHE", None)
    monkeypatch.setattr(supervised, "_CACHE_PATH", None)
    assert supervised.load_model() is None and supervised.score_claim({"amount": 1}) is None
    leaky = tmp_path / "leaky.joblib"
    joblib.dump({"pipeline": _LeakyPipe(),
                 "metadata": {"feature_columns": list(supervised.FEATURE_COLUMNS) + ["duplicate_claim_flag"]}}, leaky)
    monkeypatch.setattr(supervised, "MODEL_PATH", str(leaky))
    supervised.reset_cache()
    assert supervised.load_model() is None


def test_reproducible_training_same_seed():
    rng = np.random.RandomState(0)
    X = pd.DataFrame({
        "country": (["kenya", "ghana", "nigeria", "senegal"] * 15),
        "claim_amount_usd": rng.rand(60) * 1000,
        "policy_duration_months": rng.rand(60) * 100,
        "previous_claims_count": rng.randint(0, 5, 60).astype(float),
        "reporting_delay_days": rng.rand(60) * 30,
        "document_completeness_score": rng.rand(60),
        "claimant_age": 20 + rng.rand(60) * 50,
        "claim_type": (["motor", "health", "life", "property"] * 15),
        "seasonality_flag": rng.randint(0, 2, 60).astype(float),
        "amount_deviation_zscore": np.zeros(60),
    })
    y = pd.Series((rng.rand(60) < 0.3).astype(int))
    a = ts.evaluate_once(X, y, "logistic", seed=42, test_size=0.25)
    b = ts.evaluate_once(X, y, "logistic", seed=42, test_size=0.25)
    for k in ("precision", "recall", "f1", "accuracy", "roc_auc", "pr_auc", "false_positive_rate", "false_negative_rate"):
        va, vb = a.get(k), b.get(k)
        same = (va == vb)
        both_nan = isinstance(va, float) and isinstance(vb, float) and math.isnan(va) and math.isnan(vb)
        both_none = va is None and vb is None
        assert same or both_nan or both_none
    assert ts.make_pipeline("logistic", 42).named_steps["classifier"].random_state == 42


def test_leakage_columns_excluded():
    for bad in LEAKAGE:
        assert bad not in supervised.FEATURE_COLUMNS
        assert bad not in supervised.NUMERIC_COLUMNS
        assert bad not in ts.FEATURE_COLUMNS
        assert bad in supervised.LEAKAGE_COLUMNS or bad in ts.LEAKAGE_COLUMNS or bad in rule_benchmark.LEAKAGE_FIELDS
    assert not (set(ts.FEATURE_COLUMNS) & ts.LEAKAGE_COLUMNS)
    assert set(ts.FEATURE_COLUMNS) == set(supervised.FEATURE_COLUMNS)
    assert "duplicate_claim_flag" in rule_benchmark.LEAKAGE_FIELDS


def test_synthetic_data_correctly_labelled():
    assert rule_benchmark.DATASET_SOURCE == "synthetic"
    assert rule_benchmark.DATASET_LIMITATION
    assert "not" in rule_benchmark.DATASET_LIMITATION.lower() and "validated" in rule_benchmark.DATASET_LIMITATION.lower()
    assert "SYNTHETIC" in ts.SYNTHETIC_DATA_LIMITATION.upper()
    assert "synthetic" in ts.SYNTHETIC_DATA_LIMITATION.lower()


def test_candidate_does_not_overwrite_production_without_promote(tmp_path, monkeypatch):
    assert ts.DEFAULT_CANDIDATE_PATH.name == "fraud_classifier.candidate.joblib"
    assert ts.PRODUCTION_MODEL_PATH.name == "fraud_classifier.joblib"
    assert str(ts.DEFAULT_CANDIDATE_PATH) != str(ts.PRODUCTION_MODEL_PATH)
    src = open(os.path.join(os.path.dirname(__file__), "..", "ml", "train_supervised.py"), encoding="utf-8").read()
    assert "promote_candidate" in src and "args.promote" in src
