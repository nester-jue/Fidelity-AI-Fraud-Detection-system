"""SEPARATE rule-engine benchmark (NOT model training; NOT live claims processing).

Reads an approved/synthetic labelled CSV training set and evaluates the EXISTING
rule + statistical-isolation engine against it. **`fraud_engine.evaluate_claim`
also applies supervised advisory scoring when a valid clean artifact is present,
so this measures the hybrid, NOT the pure rule engine, NOT the supervised model,
and NOT `ml/train_supervised.py`.** It is a synthetic experiment, NOT validated
Fidelity operational performance. Source CSVs are training inputs, not operational
claims. See `ml/train_supervised.py` for actual supervised model training.

PHASE 5: **does NOT mutate the operational database.** No `init_db`, no
`SessionLocal`, no `ModelPerformance`, no insert/update/delete, no audit side
effects, no synthetic claims in the production DB. Synthetic data generation
(`data.generate_synthetic_data`) writes only to `data/raw`, separate from any
operational DB. Metrics are calculated from actual predictions + ground truth;
uncomputable metrics are `None`, never `1.0`/`0.0` substitutes. No model
promotion; no artifact written here.
"""
import os
import csv
from backend.app.ml.fraud_engine import fraud_engine

# Ground truth + target-leakage fields in the synthetic CSV. `synthetic_indicators`
# is the label SOURCE; it is read for evaluation only and NEVER fed to the engine.
LABEL_FIELD = "synthetic_indicators"
LEAKAGE_FIELDS = (
    "synthetic_indicators", "fraud_label", "fraud_probability", "fraud_scheme_type",
    "detection_method", "recovery_amount_usd", "record_id", "duplicate_claim_flag", "year",
)

DATASET_SOURCE = "synthetic"
DATASET_LIMITATION = (
    "Synthetic experimental data (not approved operational Fidelity data; not "
    "adjudicated fraud outcomes; not production-validated; not proof of commercial effectiveness)."
)


def _metrics(tp, fp, tn, fn, total, scores=None, labels=None):
    """Genuine metrics; uncomputable -> None (never silently 0 or perfect)."""
    precision = tp / (tp + fp) if (tp + fp) > 0 else None
    recall = tp / (tp + fn) if (tp + fn) > 0 else None
    f1 = (2 * precision * recall / (precision + recall)) if (precision is not None and recall is not None and (precision + recall) > 0) else None
    accuracy = (tp + tn) / total if total > 0 else None
    fpr = fp / (fp + tn) if (fp + tn) > 0 else None
    fnr = fn / (fn + tp) if (fn + tp) > 0 else None
    roc_auc = None
    pr_auc = None
    if scores is not None and labels is not None and len(labels) > 1 and len(set(labels)) > 1:
        try:
            from sklearn.metrics import roc_auc_score, average_precision_score
            roc_auc = float(roc_auc_score(labels, scores))
            pr_auc = float(average_precision_score(labels, scores))
        except Exception:
            roc_auc = None
            pr_auc = None
    return {
        "precision": precision, "recall": recall, "f1": f1, "accuracy": accuracy,
        "false_positive_rate": fpr, "false_negative_rate": fnr,
        "roc_auc": roc_auc, "pr_auc": pr_auc,
        "confusion_matrix": {"tn": tn, "fp": fp, "fn": fn, "tp": tp},
    }


def train_and_evaluate_model():
    """Evaluate the existing hybrid engine on a labelled CSV; no DB, no promotion."""
    print("=" * 65)
    print("FIDELITY LIFE ASSURANCE - AI FRAUD BENCHMARK (SYNTHETIC; NOT TRAINING)")
    print("=" * 65)
    print("NOTE:", DATASET_LIMITATION)
    print("NOTE: no operational database is read or modified; no model artifact written.")

    raw_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data", "raw"))
    claims_csv = os.path.join(raw_dir, "claims.csv")
    policies_csv = os.path.join(raw_dir, "policies.csv")
    customers_csv = os.path.join(raw_dir, "customers.csv")

    if not os.path.exists(claims_csv):
        # Synthetic data preparation is separate; writes only to data/raw, never operational DB.
        print(f"Generating synthetic training dataset at {raw_dir}...")
        from data.generate_synthetic_data import main as gen_data
        gen_data()

    policies_map = {}
    if os.path.exists(policies_csv):
        with open(policies_csv, "r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                policies_map[row["policy_number"]] = row

    customers_map = {}
    if os.path.exists(customers_csv):
        with open(customers_csv, "r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                customers_map[row["customer_id"]] = row

    claims_rows = []
    with open(claims_csv, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            claims_rows.append(row)

    print(f"Loaded {len(claims_rows)} labelled training claims.")

    tp = fp = tn = fn = 0
    history_cache = []
    labels = []
    scores = []

    for row in claims_rows:
        synth_indicators = str(row.get(LABEL_FIELD, "")).strip()
        is_actual_fraud = bool(synth_indicators)  # ground truth for eval only

        # Honesty: never fabricate coverage, effective date, national id, or policy.
        policy_info = policies_map.get(row["policy_number"], {"policy_number": row["policy_number"]})
        customer_info = customers_map.get(row["customer_id"], {"customer_id": row["customer_id"]})

        claim_dict = {
            "claim_id": row["claim_id"],
            "policy_number": row["policy_number"],
            "amount": float(row["amount"]),
            "incident_date": row["incident_date"],
            "submission_date": row["submission_date"],
            "claim_type": row["claim_type"],
        }
        # strip any leakage field defensively; never feed label source to engine
        claim_dict = {k: v for k, v in claim_dict.items() if k not in LEAKAGE_FIELDS}

        # TARGET-LEAKAGE GUARD: never derive `recent_beneficiary_change` from label source.
        recent_change = False

        assessment = fraud_engine.evaluate_claim(
            claim_data=claim_dict,
            policy_data=policy_info,
            customer_data=customer_info,
            historical_claims=history_cache[-15:],
            recent_beneficiary_change=recent_change,
        )
        history_cache.append(claim_dict)

        predicted_fraud = assessment["risk_category"] in ["High", "Critical"]
        labels.append(1 if is_actual_fraud else 0)
        scores.append(float(assessment.get("risk_score") or 0.0))  # numeric score for ranking only

        if is_actual_fraud and predicted_fraud:
            tp += 1
        elif not is_actual_fraud and predicted_fraud:
            fp += 1
        elif not is_actual_fraud and not predicted_fraud:
            tn += 1
        elif is_actual_fraud and not predicted_fraud:
            fn += 1

    total = len(claims_rows)
    m = _metrics(tp, fp, tn, fn, total, scores, labels)

    def fmt(v):
        return "n/a" if v is None else f"{v:.4f}"

    print("-" * 65)
    print("Hybrid benchmark (synthetic; NOT real Fidelity performance; NOT model training):")
    print(f"  - Total Evaluated Claims:  {total}")
    print(f"  - TP {tp}  FP {fp}  TN {tn}  FN {fn}")
    print(f"  - Precision: {fmt(m['precision'])}   Recall: {fmt(m['recall'])}   F1: {fmt(m['f1'])}   Accuracy: {fmt(m['accuracy'])}")
    print(f"  - ROC-AUC: {fmt(m['roc_auc'])}   PR-AUC: {fmt(m['pr_auc'])}   FPR: {fmt(m['false_positive_rate'])}   FNR: {fmt(m['false_negative_rate'])}")
    print(f"  - Confusion matrix [tn fp; fn tp]: {m['confusion_matrix']}")
    print(f"  - Dataset source: {DATASET_SOURCE}")
    print(f"  - Ground truth: '{LABEL_FIELD}' (synthetic label source; NOT independently adjudicated Fidelity fraud)")
    print(f"  - Limitation: {DATASET_LIMITATION}")
    print("  - `duplicate_claim_flag` not used; no target leakage fed to engine; model NOT modified.")
    print("-" * 65)
    print("No database mutation. No model promotion. No artifact written.")

    return {"metrics": m, "counts": {"tp": tp, "fp": fp, "tn": tn, "fn": fn, "total": total},
            "dataset_source": DATASET_SOURCE, "synthetic": True, "not_operationally_validated": True}


if __name__ == "__main__":
    train_and_evaluate_model()
