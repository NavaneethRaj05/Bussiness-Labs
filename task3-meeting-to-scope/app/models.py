"""Typed contracts for requirements, feasibility, scope, estimates, diffs, and approvals."""

from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field


FeasibilityType = Literal[
    "existing_configuration",
    "existing_feature_with_limitation",
    "potential_custom_development",
    "needs_clarification",
]


class RequirementItem(BaseModel):
    req_id: str
    title: str
    description: str
    source_meeting: str
    source_quote: str
    speaker: str
    timestamp: str = ""
    origin: Literal["explicit_client_request", "inferred_need"] = "explicit_client_request"
    status: Literal["confirmed", "unclear", "disputed"] = "unclear"
    priority: Literal["must_have", "should_have", "optional"] = "should_have"
    acceptance_criteria: str = ""
    dependencies: list[str] = Field(default_factory=list)
    feasibility: FeasibilityType = "needs_clarification"
    feasibility_notes: str = ""
    kb_citations: list[str] = Field(default_factory=list)
    estimate_status: Literal["not_estimated", "estimated", "needs_review"] = "not_estimated"


class TranscriptExtraction(BaseModel):
    project_objective: str
    current_problem: str
    target_deadline: str | None = None
    requirements: list[RequirementItem]
    decisions: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    client_commitments: list[str] = Field(default_factory=list)


class DeliverableItem(BaseModel):
    deliverable_id: str
    req_id: str
    name: str
    approach: Literal["configure_existing", "custom_build", "investigate_first"]
    acceptance_criteria: str
    owner: str = "Engineering"


class ScopeOfWork(BaseModel):
    project_objective: str
    current_problem: str
    agreed_requirements: list[RequirementItem]
    proposed_solution: str
    deliverables: list[DeliverableItem]
    explicit_exclusions: list[str]
    assumptions_and_dependencies: list[str]
    client_responsibilities: list[str]
    open_questions_and_risks: list[str]


class TaskEstimate(BaseModel):
    task_id: str
    req_id: str
    task_name: str
    category: str
    low_hours: float = Field(..., ge=0.0)
    likely_hours: float = Field(..., ge=0.0)
    high_hours: float = Field(..., ge=0.0)
    reasoning: str
    assumptions: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    uncertainty_note: str = ""


class EstimateSummary(BaseModel):
    tasks: list[TaskEstimate]
    total_low_hours: float
    total_likely_hours: float
    total_high_hours: float
    hourly_rate: float
    currency: str
    tax_rate: float
    estimated_subtotal_likely: float
    estimated_total_likely: float
    pricing_disclaimer: str


class ClientProposal(BaseModel):
    executive_summary: str
    problem_and_solution: str
    scope_and_deliverables: str
    timeline_and_milestones: str
    effort_and_pricing_assumptions: str
    client_responsibilities: list[str]
    exclusions_and_dependencies: list[str]
    risks_and_open_questions: list[str]
    approval_and_next_steps: str
    consistency_warnings: list[str] = Field(default_factory=list)


class ScopeChangeItem(BaseModel):
    change_type: Literal["added", "modified", "removed", "out_of_scope"]
    req_id: str
    title: str
    detail: str
    hours_delta_likely: float = 0.0
    requires_extra_quote: bool = False


class ChangeReport(BaseModel):
    baseline_version: int
    new_version: int
    summary: str
    deadline_change: str | None = None
    changes: list[ScopeChangeItem]
    net_likely_hours_delta: float
    unresolved_conflicts: list[str] = Field(default_factory=list)


class ProjectCreateRequest(BaseModel):
    name: str = Field(..., min_length=3, max_length=200)
    client_name: str = Field(..., min_length=2, max_length=120)
    transcript_text: str = Field(..., min_length=30)
    meeting_label: str = Field(default="Meeting A", max_length=80)
    meeting_date: str = Field(default="2026-10-10", max_length=40)
    model: str | None = None


class FollowUpRequest(BaseModel):
    transcript_text: str = Field(..., min_length=30)
    meeting_label: str = Field(default="Meeting C (Follow-up)", max_length=80)
    meeting_date: str = Field(default="2026-10-14", max_length=40)
    model: str | None = None


class ApprovalRequest(BaseModel):
    reviewer_name: str = Field(..., min_length=2, max_length=120)
    decision: Literal["approved", "rejected"]
    notes: str = Field(default="", max_length=1000)
