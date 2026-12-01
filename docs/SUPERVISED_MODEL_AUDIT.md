# FIDE-AI Supervised Fraud Model — Audit & Remediation Notes

## Status
- Advisory fraud intelligence **only**. The model **never** automatically rejects a
  claim, approves a payout, declares a customer guilty, suspends a policyholder,
  or makes a final investigation decision. All high-risk claims follow the
  existing human review / investigation workflow. Authentication, role-based
  access control, audit trails, and claims management are unchanged. No database
  schema changes. No frontend changes.
- Artifact: `backend/app/ml/models/fraud_classifier.joblib` (`{pipeline, metadata}`).
- Missing model / disabled model / invalid artifact ⇒ supervised score is `None`
  and the rule + isolation engine continues unchanged.

## Target leakage — removed (not supervised features)
`duplicate_claim_flag` (generated `dup_base = 0.05 + 0.25*fraud_label`),
`year` (constant 2024), `fraud_probability` (`fraud_label ~ Bernoulli(fraud_probability)`),
`fraud_scheme_type` (`'none'` iff non-fraud), `detection_method` (`'none'` iff non-fraud),
`recovery_amount_usd` (`>0` iff fraud; post-decision), `record_id` (identifier),
`fraud_label` (target), `synthetic_indicators`. **Duplicate-claim detection is
preserved in the rule engine (`DUPLICATE_CLAIM_DETECTED`)**; legitimate
rule-engine indicators are not supervised features.
Separate rule benchmark `ml/train.py` no longer derives `recent_beneficiary_change`
from the label source `synthetic_indicators` (was indirect leakage).

## Features retained (10, identical order train/inference)
`country`, `claim_amount_usd`, `policy_duration_months`, `previous_claims_count`,
`reporting_delay_days`, `document_completeness_score`, `claimant_age`,
`claim_type`, `seasonality_flag`, `amount_deviation_zscore`.
Numeric `SimpleImputer(median)+StandardScaler`; categorical
`SimpleImputer('unknown')+OneHotEncoder(handle_unknown='ignore')`. Preprocessing
is fitted **only on training folds**; unknown categories ignored, never errors.

## Feature definitions & training/inference consistency
- `claim_amount_usd`: numeric; missing/invalid → NaN → trained-median imputation (flagged).
- `policy_duration_months`: synthetic int 1..120; live `(incident_date−effective_date)/30.4375`, `max(0)`; missing → `not_yet_calculable`/imputed.
- `previous_claims_count`: synthetic Poisson(1.8); live provided value or `len(history)`, `max(0)`; **partial history undercounts**; no fabricated history (`inference.py` fixed); `derived`/`not_yet_calculable`.
- `reporting_delay_days`: synthetic Exp(14)≥0; live `submission−incident` `max(0)`/provided; missing dates → `not_yet_calculable`/imputed.
- `document_completeness_score`: synthetic Beta(6,2); **UNAVAILABLE in live app** → NaN → training-median imputation, `unavailable_in_live_app`, **documented** (not silent).
- `claimant_age`: synthetic N(38,12) clip 18–85; live provided or `date_of_birth→(incident−dob)/365.2425`, `max(0)`; `Customer.date_of_birth` wired; missing → imputed.
- `claim_type`: synthetic motor/health/property/life/travel/crop; **live Zimbabwean life-assurance types** (e.g. Death Benefit/Funeral Cash Plan/Accident/Critical Illness); normalized lower; unknown→ignore; missing→`unknown` (not `other`); domain mismatch documented.
- `seasonality_flag`: synthetic random month `isin(11,12,1)`; live `incident.month∈(11,12,1)` or provided; missing→`not_yet_calculable`→imputed.
- `country`: synthetic 12 African (lowercased); **no live `country` field; app is Zimbabwe (not in training)**; missing→`unknown`; amount reference → **global** fallback; one-hot ignore; documented, not silently filled.
- `amount_deviation_zscore`: **one canonical definition everywhere** `(claim_amount_usd − mean[country])/std[country]`, population std **ddof=0**, per-country reference with **global fallback**, fitted **training-only**, recomputed inside `AmountDeviationZscoreTransformer`, stored as `metadata['amount_reference']`, recomputed identically at live inference; missing amount→NaN→imputed. (Original synthetic per-group sample-std + `claim_mean/std` mismatch was the key inconsistency.)

## Missing-feature handling
`feature_status` per feature: `provided`, `derived`, `missing_imputed`,
`not_yet_calculable`, `unavailable_in_live_app`, `invalid_imputed`,
`unknown_category`, `recomputed_by_pipeline`, `provided_out_of_range_clamped`.
Distinguishes genuinely missing vs not-yet-calculable vs unavailable-in-live-app.
Numeric imputation uses **training medians inside the saved pipeline** —
reported, never silent. `validate_feature_row` returns problems; probability is
clamped `[0,1]`; non-finite→`None`; scoring never raises. **No silent dataset-median
substitution for live claim info**; `metadata['defaults']` is saved for reference
only and not applied at inference.

## Training (retained architecture; improved)
`ml/train_supervised.py`. Stratified train/test + **stratified K-fold CV**
(default 5), preprocessing fitted per fold. Evaluate **Logistic Regression** AND
**Random Forest**. Metrics: accuracy, precision, recall, F1, ROC-AUC, PR-AUC,
confusion matrix `[[tn,fp],[fn,tp]]`, FPR, FNR, prevalence. **Model selection
NOT on accuracy**: highest CV PR-AUC, tie-break F1 then precision. **Threshold
sweep** `0.30,0.35,0.40,0.45,0.50,0.55,0.60,0.65,0.70`; report precision/recall/F1
(+FPR/FNR) at each; **not accuracy**; objective `f1` (tie-break precision→recall→FPR)
or `precision_at_recall`; operator `--threshold`; configurable; saved
`decision_threshold` + `threshold_objective` + `threshold_table`; out-of-fold +
fixed stratified holdout; **fairness** per country + claimant-age bins.

## Artifact management (PHASE 4→5→6)
Train candidate separately (`fraud_classifier.candidate.joblib`, not production);
evaluate; **old-vs-new** comparison vs existing artifact + leakage flag; then
`ml/promote_model.py` / `--promote`: **timestamped backup** (`models/backups/`),
validate candidate (loads, `predict_proba`, feature order, **no `duplicate_claim_flag`/`year`**),
then replace production. Original preserved. Backend `load_model` validates;
`_load_artifact_file`. `ml/promote_model.py`.
Artifact metadata: `pipeline`, `feature_columns`, `numeric_columns`,
`categorical_columns`, `categories`, `version`, `model_version`, `model_kind`,
`trained_at`, `training_rows`, `fraud_rows`, `legitimate_rows`, `sources`/
`training_data_sources`, `decision_threshold`, `threshold_objective`,
`threshold_table`, `evaluation_metrics` (roc_auc/pr_auc/precision/recall/f1/
accuracy/confusion/FPR/FNR/holdout/cv + source), `amount_reference`,
`amount_deviation_zscore_definition`, `known_limitations`,
`training_data_limitations`, `synthetic_data_limitation`, `excluded_leakage_columns`,
`fairness`, `cv_comparison`, `old_vs_new`, `advisory_only`, `never_auto_decision`.
**Nothing invented.**

## Monitoring (`supervised.describe_model` → `GET /model-performance/supervised-model`, admin)
installed, enabled, status (`INSTALLED/DISABLED/NOT_INSTALLED/LOAD_ERROR`),
`version`/`model_version`, `last_training_date`, `training_rows`, `fraud_rows`,
`legitimate_rows`, `roc_auc`, `pr_auc`, `precision`, `recall`, `f1`, `f1_score`,
`decision_threshold`, `threshold_objective`, `training_data_sources`,
`training_data_limitations`, `known_limitations`, `feature_columns`,
`evaluation_metrics`, `model_path`, `advisory_only`. Null when unavailable.

## Dataset limitations (NOT real-world validation)
Three **synthetic** datasets (`baseline.csv`, `enhanced_detection.csv`,
`fraud_wave.csv`; **120,000 each; ~360,000 combined**; ~13.7% fraud;
`datasets/generate_dataset.py`). **Not independently verified historical
insurance fraud.** No claim of real-world accuracy; **not production-validated**;
**not proof of commercial effectiveness.** Per-country fraud rates reflect
synthetic generator parameters, **not real-world fraud**. Domain mismatch with
live Zimbabwean life assurance. Several features unavailable in live app
(`document_completeness_score`, `country`, `claimant_age`, history completeness)
→ imputation reduces accuracy. Re-tune on verified production labels; real
protected-attribute fairness audit required.

## Fairness
Per-country (12 synthetic) n, fraud prevalence, precision, recall, FPR, FNR,
accuracy, F1, `sufficient_data`; claimant-age bins + `unknown_age`. On
out-of-fold synthetic predictions at selected threshold. `claimant_age` is itself
a model input. Synthetic differences are not unjustified real-world disparity;
not proof of fairness. See `ml/training_report.json` `fairness`. NOTE: observed
synthetic disparities (e.g. higher FPR in some synthetic countries; higher recall
where synthetic prevalence is higher) reflect generator parameters; **no real
population conclusion.** Recommend verified-label per-country + protected
attribute audit before operational reliance; keep human review.

## Security / business rules
Unchanged auth, RBAC, audit, claims management. Advisory only. Bounded
supervised contribution (`SUPERVISED_MODEL_ALERT` weight ≤ 25) added to the
explainable rule score; human review/investigation preserved; never auto-reject/
approve/guilt/suspend/final-decide. Model never breaks rule engine. No secrets.

## Files
- `backend/app/ml/supervised.py`, `ml/train_supervised.py`, `ml/train.py`,
  `backend/app/ml/fraud_engine.py`, `backend/app/ml/inference.py`,
  `backend/app/api/claims.py`, `backend/app/api/model_performance.py`,
  `ml/promote_model.py`, `ml/training_report.json`, artifact + `models/backups/`,
  `tests/test_supervised_model.py`, `tests/test_supervised_ml_audit.py`, this doc.

## Update — implementation verified in-repo
- `supervised.LEAKAGE_COLUMNS` also lists `synthetic_indicators`.
- `supervised._validate_artefact` rejects any artefact whose `feature_columns`
  contain a `LEAKAGE_COLUMNS` entry or do not equal the ordered 10
  `FEATURE_COLUMNS`; `load_model` returns `None` (rule + isolation engine
  continues) and `describe_model` reports `LOAD_ERROR`/`NOT_INSTALLED`. This
  matches `ml/train_supervised.promote_candidate` validation. (Pre-audit
  committed artifact with `year`+`duplicate_claim_flag` would now be rejected;
  it is replaced by the clean artefact.)
- `supervised._parse_date` normalises tz-aware `datetime` to naive, accepts
  ISO-8601 `T` or space separators (optional UTC offset dropped), and returns
  `None` for unparseable input; mixed naive/aware subtraction can no longer
  silently disable supervised scoring.
- `policy_duration_months`: NaN is checked **before** clamping; an invalid
  `days_since_inception` yields NaN + `invalid_imputed` (never silently 0.0 +
  `provided`); negatives clamp to 0.
- Dead `_default` helper removed; `metadata['defaults']` remains
  reference-only.
