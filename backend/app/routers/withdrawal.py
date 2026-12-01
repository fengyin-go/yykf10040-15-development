"""批次撤件 HTTP 接口：批量撤件回执、补件、排班、竣工受理、纸件复验、核证与接续。

路由前缀 ``/api/withdrawal``；必须先于通用资源路由注册，避免
``/api/{module}/{entry_id}`` 的整数路径匹配抢先。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.withdrawal import WorkflowError, workflow

router = APIRouter(prefix="/api/withdrawal", tags=["批次撤件"])


class BatchSubmitPayload(BaseModel):
    report_ids: list[int] = Field(default_factory=list)
    report_numbers: list[str] = Field(default_factory=list)
    reports: list[dict[str, Any]] = Field(default_factory=list)
    operator: str = "质检员·林检"
    role: str | None = "质检员"
    note: str | None = None


class SupplementPayload(BaseModel):
    materials: list[str] = Field(default_factory=list)
    operator: str = "甲分区资料员"
    note: str | None = None


class SchedulePayload(BaseModel):
    batch: str | int | None = None
    receipt_no: str | None = None
    slot_id: str | None = None
    operator: str = "档案员·档小案"
    note: str | None = None


class CompletionApplyPayload(BaseModel):
    batch: str | int | None = None
    receipt_no: str | None = None
    operator: str = "竣工移交岗·沈移交"
    note: str | None = None


class PaperReviewPayload(BaseModel):
    conclusion: str
    reviewer: str = "复核员·高复核"
    note: str | None = None


class VerifyPayload(BaseModel):
    result: str = "通过"
    reviewer: str = "现场核证岗·核证员"
    note: str | None = None


class AdvancePayload(BaseModel):
    slot_id: str | None = None
    operator: str = "档案员·排班岗"


def _call(fn, *args, **kwargs) -> dict[str, Any]:
    try:
        return fn(*args, **kwargs)
    except WorkflowError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


@router.get("/state")
def flow_state() -> dict[str, Any]:
    """批次、回执、时段/安排/暂留、补证任务、事件与场景数据的完整快照。"""
    return workflow.state_view()


@router.get("/batches")
def list_batches() -> dict[str, Any]:
    return {"ok": True, "items": workflow.list_batches()}


@router.get("/batches/{ref}")
def get_batch(ref: str) -> dict[str, Any]:
    return {"ok": True, "batch": workflow.batch_view(workflow._find_batch(ref))}  # noqa: SLF001


@router.get("/receipts/{ref}")
def get_receipt(ref: str) -> dict[str, Any]:
    """竣工移交持有的检测撤件处置回执（可按回执编号或批次号查询）。"""
    return _call(workflow.get_receipt, ref)


@router.post("/batches")
def submit_batch(payload: BatchSubmitPayload) -> dict[str, Any]:
    """多选报告一次提交批次撤件，返回检测撤件处置回执与逐项处置。"""
    return _call(
        workflow.submit_batch,
        report_ids=payload.report_ids,
        report_numbers=payload.report_numbers,
        reports=payload.reports,
        operator=payload.operator,
        role=payload.role,
        note=payload.note,
    )


@router.post("/supplements/{report_number}/submit")
def submit_supplement(report_number: str, payload: SupplementPayload) -> dict[str, Any]:
    """登记某撤件报告所在分区交齐的替代原件（给 T81 补件）。"""
    return _call(
        workflow.submit_supplement,
        report_number,
        materials=payload.materials,
        operator=payload.operator,
        note=payload.note,
    )


@router.post("/schedules")
def submit_schedule(payload: SchedulePayload) -> dict[str, Any]:
    """档案员提交一次本批复审排班（单时段；提交时不指定时段归属）。"""
    return _call(
        workflow.submit_schedule,
        batch_ref=payload.batch,
        receipt_no=payload.receipt_no,
        slot_id=payload.slot_id,
        operator=payload.operator,
        note=payload.note,
    )


@router.post("/completion/applications")
def completion_apply(payload: CompletionApplyPayload) -> dict[str, Any]:
    """竣工移交凭处置回执受理补证复审、确认时段，并同步实际派定分区。"""
    return _call(
        workflow.completion_apply,
        batch_ref=payload.batch,
        receipt_no=payload.receipt_no,
        operator=payload.operator,
        note=payload.note,
    )


@router.post("/reports/{report_number}/paper-review")
def paper_review(report_number: str, payload: PaperReviewPayload) -> dict[str, Any]:
    """复核员凭取回的原纸件签发撤件复核结论：应撤 / 不应撤。"""
    return _call(
        workflow.paper_review,
        report_number,
        payload.conclusion,
        reviewer=payload.reviewer,
        note=payload.note,
    )


@router.post("/arrangements/{arrangement_id}/verify")
def verify_arrangement(arrangement_id: str, payload: VerifyPayload) -> dict[str, Any]:
    """登记某份可执行复审安排的现场核证结果（通过/不通过）。"""
    return _call(
        workflow.verify_arrangement,
        arrangement_id,
        result=payload.result,
        reviewer=payload.reviewer,
        note=payload.note,
    )


@router.post("/slots/{slot_id}/advance")
def advance_slot(slot_id: str, payload: AdvancePayload | None = None) -> dict[str, Any]:
    """前序安排核证完成后，把待接续暂留串行提升为该时段的可执行安排。"""
    body = payload or AdvancePayload()
    return _call(workflow.advance_slot, slot_id=slot_id, operator=body.operator)


@router.post("/slots/advance")
def advance_slot_default(payload: AdvancePayload) -> dict[str, Any]:
    """不带时段编号的接续入口（使用本班唯一时段）。"""
    return _call(workflow.advance_slot, slot_id=payload.slot_id, operator=payload.operator)
