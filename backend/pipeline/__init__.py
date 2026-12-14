"""PostgreSQL-coordinated one-shot ingestion and deterministic intelligence pipeline."""

from backend.pipeline.alerts import (
    AlertMatchingSummary,
    event_matches_rule,
    match_and_persist_alert_deliveries,
    run_subscriber_alert_matching_stage,
)
from backend.pipeline.locks import (
    PIPELINE_ADVISORY_LOCK_KEY,
    acquire_pipeline_lock,
    recover_stale_running_runs,
)
from backend.pipeline.metrics import (
    METRICS_SNAPSHOT_INTERVAL,
    MetricsStageSummary,
    is_snapshot_due,
    run_v2_5_metrics_stage,
)
from backend.pipeline.orchestrator import (
    DEFAULT_PIPELINE_NAME,
    PipelineExecutionResult,
    compute_pipeline_status,
    evaluate_detection_prerequisites,
    run_pipeline_once,
)
from backend.pipeline.reporting import (
    REPORT_CLAIM_LOCK_KEY,
    AutomatedReportingSummary,
    ClaimDecision,
    ReportAutomationPolicy,
    ReportTriggerCandidate,
    V2HierarchicalReportingPolicy,
    build_critical_event_triggers,
    build_scheduled_triggers,
    build_v2_event_triggers,
    build_v2_scheduled_triggers,
    claim_report_trigger,
    evaluate_evidence_for_automation,
    finalize_report_claim,
    run_automated_report_stage,
    run_v2_hierarchical_report_stage,
)
from backend.pipeline.schedule import (
    DEFAULT_PIPELINE_SCHEDULE,
    JobScheduleRule,
    ScheduleEvaluation,
    evaluate_due_jobs,
    get_last_successful_ingestion_times,
)

__all__ = [
    "AlertMatchingSummary",
    "DEFAULT_PIPELINE_NAME",
    "DEFAULT_PIPELINE_SCHEDULE",
    "JobScheduleRule",
    "METRICS_SNAPSHOT_INTERVAL",
    "MetricsStageSummary",
    "PIPELINE_ADVISORY_LOCK_KEY",
    "event_matches_rule",
    "is_snapshot_due",
    "match_and_persist_alert_deliveries",
    "run_subscriber_alert_matching_stage",
    "run_v2_5_metrics_stage",
    "PipelineExecutionResult",
    "REPORT_CLAIM_LOCK_KEY",
    "AutomatedReportingSummary",
    "ClaimDecision",
    "ReportAutomationPolicy",
    "ReportTriggerCandidate",
    "V2HierarchicalReportingPolicy",
    "build_critical_event_triggers",
    "build_scheduled_triggers",
    "build_v2_event_triggers",
    "build_v2_scheduled_triggers",
    "claim_report_trigger",
    "evaluate_evidence_for_automation",
    "finalize_report_claim",
    "run_automated_report_stage",
    "run_v2_hierarchical_report_stage",
    "ScheduleEvaluation",
    "acquire_pipeline_lock",
    "compute_pipeline_status",
    "evaluate_detection_prerequisites",
    "evaluate_due_jobs",
    "get_last_successful_ingestion_times",
    "recover_stale_running_runs",
    "run_pipeline_once",
]
