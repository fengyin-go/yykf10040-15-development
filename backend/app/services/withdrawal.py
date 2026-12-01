"""批次撤件领域服务。

把“同批存在问题的检测报告”作为一个撤件批次办理：

* 质检员/质检负责人在检测报告列表多选多条报告，一次提交，生成一份
  「检测撤件处置回执」，逐项给出处置状态；
* 错页已核定的 T81 类报告撤件当场生效；需要原纸件复核的 T82 类报告
  在复核员签发结论前保持“待纸件复核”，报告本身不提前撤回；
* 档案员对本批提交一次复审排班：已齐件且已生效的分区先用唯一的
  现场核证时段（生成“可执行复审安排”，经竣工移交确认），在途纸件
  分区只做“时段暂留”——暂留不是可执行安排、没有核证结果；
* 同一个时段任何时候最多一份可执行安排：纸件结论为“应撤”时，
  前一分区核证完成后时段串行“接续”给暂留分区；结论为“不应撤”时，
  暂留必须释放给能办的分区；
* 竣工移交凭回执受理补证复审，只对“实际撤件且引用过该版报告”的
  分区派补证，并把实际派定分区同步到本批办理列表；重复提交原批只
  回查逐项处置，不重发补证责任；已办移交的原材料、审核轮次和后来
  撤件理由全程留痕、不被覆盖。

流程聚合状态保存在 ``withdrawal_flow`` 集合的单个状态文档里；
检测报告与竣工移交分区案卷是同步视图，写回各自模块集合。
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from app.store import store

FLOW_MODULE = "withdrawal_flow"
SLOT_ID = "HD-SLOT-01"
SHIFT_DATE = "2026-12-01"

# 逐项处置状态
DISP_EFFECTIVE = "撤件生效"
DISP_PAPER_PENDING = "待纸件复核"
DISP_REJECTED = "撤件不成立"

# 时段安排状态
ARR_PENDING_CONFIRM = "待确认"      # 排班已落位，等待竣工移交确认，尚不可执行
ARR_EXECUTABLE = "可执行"
ARR_IN_PROGRESS = "核证中"
ARR_DONE = "已完成"
ARR_FAILED = "核证不通过"
EXECUTABLE_STATES = {ARR_EXECUTABLE, ARR_IN_PROGRESS}

# 暂留状态
HOLD_RESERVED = "暂留中"
HOLD_READY = "待接续"
HOLD_TAKEN = "已接续"
HOLD_RELEASED = "已释放"

ZONE_TAGS = {"甲分区": "JIA", "乙分区": "YI", "丙分区": "BING"}


class WorkflowError(Exception):
    """业务/资源错误；status 决定路由层返回的 HTTP 状态。"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def normalize_conclusion(raw: str) -> str:
    # 注意顺序：「不应撤」包含子串「应撤」，必须先判驳回/不应撤。
    text = str(raw or "").strip()
    low = text.casefold()
    rejected_exact = {"不应撤", "不撤", "撤件不成立", "驳回", "rejected", "no", "false"}
    upheld_exact = {"应撤", "撤件成立", "成立", "upheld", "withdraw", "yes", "true"}
    if "不应撤" in text or "撤件不成立" in text or "驳回" in text or low in rejected_exact:
        return "不应撤"
    if "应撤" in text or low in upheld_exact:
        return "应撤"
    raise WorkflowError(f"纸件复验结论无法识别：{raw!r}（只接受「应撤」或「不应撤」）")


class WithdrawalWorkflow:
    """批次撤件 + 时段排班 + 竣工补证派证的全部领域规则。"""

    # ------------------------------------------------------------------ #
    # 状态读取与视图
    # ------------------------------------------------------------------ #
    def _state(self) -> dict[str, Any]:
        rows = store.rows(FLOW_MODULE)
        if not rows:
            raise WorkflowError("批次撤件流程状态未初始化", 500)
        return rows[0]

    def _persist_state(self, state: dict[str, Any]) -> None:
        """把读取后在内存中修改的流程状态文档整体写回集合。"""
        with store.edit(FLOW_MODULE):
            rows = store.rows(FLOW_MODULE)
            rows.clear()
            rows.append(state)

    def _slot(self, state: dict[str, Any]) -> dict[str, Any]:
        return state["slot"]

    @staticmethod
    def _executable_arrangements(slot: dict[str, Any]) -> list[dict[str, Any]]:
        return [a for a in slot.get("arrangements", []) if a.get("状态") in EXECUTABLE_STATES]

    def slot_view(self, slot: dict[str, Any]) -> dict[str, Any]:
        view = dict(slot)
        executable = self._executable_arrangements(slot)
        view["可执行安排数"] = len(executable)
        view["时段不变量"] = "同一时段至多一份可执行复审安排"
        view["不变量满足"] = len(executable) <= 1
        return view

    def batch_view(self, batch: dict[str, Any]) -> dict[str, Any]:
        view = dict(batch)
        view["回执"] = self.receipt_view(batch)
        return view

    @staticmethod
    def receipt_view(batch: dict[str, Any]) -> dict[str, Any]:
        return {
            "回执编号": batch["回执编号"],
            "批次编号": batch["批次编号"],
            "标题": "检测撤件处置回执",
            "出具时间": batch["提交时间"],
            "提交人": batch.get("提交人"),
            "提交角色": batch.get("提交角色"),
            "逐项处置": [
                {
                    "报告编号": item["报告编号"],
                    "分区": item["分区"],
                    "报告版本": item["报告版本"],
                    "处置状态": item["处置状态"],
                    "生效方式": item.get("生效方式"),
                    "撤件事由": item.get("撤件事由"),
                    "复核结论": item.get("复核结论"),
                    "补件状态": item.get("补件状态"),
                }
                for item in batch["items"]
            ],
            "未勾选报告": batch.get("未勾选报告", []),
            "可继续处理": True,
            "受理说明": "竣工移交凭本回执受理补证复审；仅对实际撤件且引用过该版报告的分区派补证",
        }

    def state_view(self) -> dict[str, Any]:
        state = self._state()
        slot = self._slot(state)
        # 只取题面 T81/T82/T83 这类 T+数字 报告，避免把 TEST-xxxx 样例纳入。
        t_pattern = re.compile(r"^T\d+$")
        reports = [
            r for r in store.rows("test_report")
            if t_pattern.fullmatch(str(r.get("报告编号", ""))) is not None
        ]
        dossiers = [
            r for r in store.rows("completion")
            if r.get("分区") in ZONE_TAGS
        ]
        executable = self._executable_arrangements(slot)
        return {
            "ok": True,
            "scenario": state.get("scenario"),
            "shift_date": state.get("shift_date"),
            "slot": self.slot_view(slot),
            "batches": [self.batch_view(b) for b in state["batches"]],
            "tasks": list(state["tasks"]),
            "events": list(state["events"][-80:]),
            "reports_t": reports,
            "completion_dossiers": dossiers,
            "invariants": {
                "slot_executable_arrangements": len(executable),
                "slot_max_executable": 1,
                "satisfied": len(executable) <= 1,
            },
        }

    def list_batches(self) -> list[dict[str, Any]]:
        return [self.batch_view(b) for b in self._state()["batches"]]

    def get_receipt(self, ref: str | int | None) -> dict[str, Any]:
        """按批次号/回执号/批次序号取「检测撤件处置回执」及关联办理状态。"""
        batch = self._find_batch(ref)
        return {
            "ok": True,
            "receipt": self.receipt_view(batch),
            "batch": self.batch_view(batch),
            "slot": self.slot_view(self._state()["slot"]),
            "tasks": [t for t in self._state()["tasks"] if t["批次编号"] == batch["批次编号"]],
        }

    def _find_batch(self, ref: str | int | None) -> dict[str, Any]:
        state = self._state()
        if ref is None or ref == "":
            if not state["batches"]:
                raise WorkflowError("还没有提交过撤件批次", 404)
            return state["batches"][-1]
        text = str(ref)
        for batch in state["batches"]:
            if text in {
                str(batch.get("batch_id")),
                batch.get("批次编号"),
                batch.get("回执编号"),
            }:
                return batch
        # 也允许按序号（1、2…）
        if text.isdigit():
            idx = int(text) - 1
            if 0 <= idx < len(state["batches"]):
                return state["batches"][idx]
        raise WorkflowError(f"找不到撤件批次/回执：{ref}", 404)

    def _find_item(self, number: str) -> tuple[dict[str, Any], dict[str, Any]]:
        """按报告编号定位 (batch, item)，要求报告属于某个批次。"""
        state = self._state()
        for batch in state["batches"]:
            for item in batch["items"]:
                if item["报告编号"] == str(number).strip():
                    return batch, item
        raise WorkflowError(f"报告 {number} 不在任何撤件批次中", 404)

    def _find_report_row(self, number: str) -> dict[str, Any]:
        for row in store.rows("test_report"):
            if str(row.get("报告编号", "")).strip() == str(number).strip():
                return row
        raise WorkflowError(f"检测报告不存在：{number}", 404)

    def _dossier_for_report(self, zone: str, number: str, version: str) -> dict[str, Any] | None:
        for row in store.rows("completion"):
            if row.get("分区") != zone:
                continue
            for ref in row.get("引用报告") or []:
                if (
                    isinstance(ref, dict)
                    and str(ref.get("报告编号")) == str(number)
                    and str(ref.get("版本", "V1")) == str(version)
                ):
                    return row
        return None

    # ------------------------------------------------------------------ #
    # 事件与编号
    # ------------------------------------------------------------------ #
    def _event(self, state: dict[str, Any], actor: str, action: str, detail: str) -> None:
        c = state["counters"]
        c["event"] += 1
        state["events"].append({
            "seq": c["event"], "time": now_text(), "actor": actor,
            "action": action, "detail": detail,
        })

    @staticmethod
    def _zone_tag(zone: str) -> str:
        return ZONE_TAGS.get(zone, f"Z{abs(hash(zone)) % 1000:03d}")

    def _sync_report(self, report_id: int, changes: dict[str, Any]) -> None:
        with store.edit("test_report"):
            rows = store.rows("test_report")
            row = next((r for r in rows if r.get("id") == report_id), None)
            if row is not None:
                row.update(changes)

    def _sync_dossier(self, dossier_id: int, changes: dict[str, Any]) -> None:
        with store.edit("completion"):
            rows = store.rows("completion")
            row = next((r for r in rows if r.get("id") == dossier_id), None)
            if row is not None:
                row.update(changes)

    def _append_dossier_round(self, dossier_id: int, round_entry: dict[str, Any]) -> None:
        with store.edit("completion"):
            rows = store.rows("completion")
            row = next((r for r in rows if r.get("id") == dossier_id), None)
            if row is None:
                return
            rounds = list(row.get("审核轮次") or [])
            if not any(r.get("轮次") == round_entry["轮次"] and r.get("类型") == round_entry["类型"]
                       for r in rounds):
                rounds.append(round_entry)
            row["审核轮次"] = rounds

    def _append_dossier_review_log(self, dossier_id: int, entry: dict[str, Any]) -> None:
        with store.edit("completion"):
            rows = store.rows("completion")
            row = next((r for r in rows if r.get("id") == dossier_id), None)
            if row is None:
                return
            logs = list(row.get("撤件复核记录") or [])
            logs.append(entry)
            row["撤件复核记录"] = logs

    # ------------------------------------------------------------------ #
    # 1) 批量提交撤件（T81 + T82，T83 不选）
    # ------------------------------------------------------------------ #
    def submit_batch(
        self,
        *,
        report_ids: list[int] | None = None,
        report_numbers: list[str] | None = None,
        reports: list[dict[str, Any]] | None = None,
        operator: str = "质检员",
        role: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        selections: list[dict[str, Any]] = []
        seen: set[int] = set()

        def add_row(row: dict[str, Any]) -> None:
            if row.get("id") in seen:
                return
            seen.add(row["id"])
            selections.append(row)

        all_reports = store.rows("test_report")
        for rid in report_ids or []:
            row = next((r for r in all_reports if r.get("id") == int(rid)), None)
            if row is None:
                raise WorkflowError(f"检测报告 id={rid} 不存在", 404)
            add_row(row)
        for number in report_numbers or []:
            row = self._find_report_row(number)
            add_row(row)
        for ref in reports or []:
            if not isinstance(ref, dict):
                continue
            if ref.get("id") is not None:
                row = next((r for r in all_reports if r.get("id") == int(ref["id"])), None)
                if row is None:
                    raise WorkflowError(f"检测报告 id={ref['id']} 不存在", 404)
                add_row(row)
            elif ref.get("报告编号"):
                add_row(self._find_report_row(str(ref["报告编号"])))

        if not selections:
            raise WorkflowError("请至少勾选一条需要撤件的检测报告", 400)

        numbers = [str(r.get("报告编号")) for r in selections]
        canonical_key = "|".join(sorted(numbers))
        date_compact = SHIFT_DATE.replace("-", "")

        # 幂等：同一批报告的重复提交只回查已有逐项处置。
        state = self._state()
        existing = next((b for b in state["batches"] if b.get("canonical_key") == canonical_key), None)
        if existing is not None:
            updated_view: dict[str, Any] | None = None
            with store.edit(FLOW_MODULE):
                st = self._state()
                batch = next(b for b in st["batches"] if b["batch_id"] == existing["batch_id"])
                batch["重复回查次数"] = int(batch.get("重复回查次数", 0)) + 1
                self._event(
                    st, operator, "原批重复提交·回查",
                    f"重复提交 {batch['批次编号']}（{canonical_key}），仅回查逐项处置；"
                    f"不重发旧分区补证责任，T83 等未勾报告不受影响。",
                )
                updated_view = self.batch_view(batch)
            fresh = self._state()
            return {
                "ok": True,
                "replayed": True,
                "message": f"原批 {existing['批次编号']} 已提交，回查已有逐项处置；未重发任何分区的补证责任。",
                "batch": updated_view,
                "receipt": self.receipt_view(updated_view or existing),
                "slot": self.slot_view(fresh["slot"]),
                "tasks": [t for t in fresh["tasks"] if t["批次编号"] == existing["批次编号"]],
            }

        sync_report_changes: list[tuple[int, dict[str, Any]]] = []
        result: dict[str, Any] = {}
        with store.edit(FLOW_MODULE):
            st = self._state()
            c = st["counters"]
            c["batch"] += 1
            batch_seq = c["batch"]
            batch_code = f"B{date_compact}-{batch_seq:03d}"
            receipt_no = f"CJHC-{date_compact}-{batch_seq:03d}"
            now = now_text()

            items: list[dict[str, Any]] = []
            for row in selections:
                c["item"] += 1
                number = str(row.get("报告编号"))
                zone = str(row.get("分区") or "未分区")
                version = str(row.get("报告版本") or "V1")
                immediate = bool(row.get("撤件当场生效")) or "已核定" in str(row.get("撤件核定状态", ""))
                item = {
                    "item_id": f"IT-{c['item']:004d}",
                    "report_id": row["id"],
                    "报告编号": number,
                    "分区": zone,
                    "报告版本": version,
                    "撤件事由": row.get("撤件事由") or row.get("附注") or "同批存在问题报告",
                    "核定情况": row.get("撤件核定状态", ""),
                    "处置状态": DISP_EFFECTIVE if immediate else DISP_PAPER_PENDING,
                    "生效方式": "错页已核定，撤件当场生效" if immediate else None,
                    "生效时间": now if immediate else None,
                    "纸件状态": row.get("纸件状态"),
                    "补件状态": "替代原件已交齐（登记前）" if immediate and row.get("补证件齐") else "未登记",
                    "补件材料": [],
                    "复核结论": None,
                    "复核员": None,
                    "复核时间": None,
                    "办理说明": (
                        "撤件已生效，可凭回执申请补证复审"
                        if immediate
                        else "原纸件在途，复核员取得纸件签发结论前不得提前撤件"
                    ),
                }
                items.append(item)
                sync_report_changes.append((row["id"], {
                    "撤件批次": batch_code,
                    "撤件状态": "已撤件（批次当场生效）" if immediate else "批次已受理·待纸件复核（报告仍有效）",
                    **(
                        {"status": "已撤回", "pending": False, "abnormal": True,
                         "撤件时间": now}
                        if immediate else {}
                    ),
                }))

            selected_set = set(numbers)
            t_rows = [r for r in store.rows("test_report")
                      if str(r.get("报告编号", "")).startswith("T")]
            not_selected = [
                {"报告编号": str(r.get("报告编号")), "分区": r.get("分区"),
                 "状态": r.get("status"), "说明": "未勾选，照常使用"}
                for r in t_rows if str(r.get("报告编号")) not in selected_set
            ]

            all_effective = all(i["处置状态"] == DISP_EFFECTIVE for i in items)
            batch = {
                "batch_id": f"BATCH-{batch_seq:03d}",
                "批次编号": batch_code,
                "回执编号": receipt_no,
                "canonical_key": canonical_key,
                "标题": "同批问题检测报告批量撤件",
                "提交人": operator,
                "提交角色": role or operator,
                "提交时间": now,
                "备注": note or "质检负责人在检测报告列表多选同批报告，一次提交批次撤件",
                "状态": "本批全部撤件生效" if all_effective else "部分撤件生效·T82 待原纸件复核",
                "items": items,
                "未勾选报告": not_selected,
                "schedule_id": None,
                "acceptance": None,
                "办理列表": [],
                "重复回查次数": 0,
            }
            st["batches"].append(batch)
            self._event(
                st, operator, "批量提交撤件",
                f"批次 {batch_code}（回执 {receipt_no}）一次提交 {len(items)} 项："
                + "；".join(
                    f"{i['报告编号']}→{i['处置状态']}" for i in items
                )
                + f"；未勾选 {[n['报告编号'] for n in not_selected]} 不受影响。",
            )
            result = {
                "ok": True,
                "replayed": False,
                "message": (
                    f"批次撤件已提交，处置回执 {receipt_no} 已生成："
                    + "；".join(f"{i['报告编号']} {i['处置状态']}" for i in items)
                    + "。竣工移交可凭回执继续办理补证复审。"
                ),
                "batch": self.batch_view(batch),
                "receipt": self.receipt_view(batch),
                "slot": self.slot_view(st["slot"]),
                "tasks": [],
            }

        # 流程事务提交后再同步通用模块视图（避免跨集合嵌套写事务）。
        for report_id, changes in sync_report_changes:
            self._sync_report(report_id, changes)
        return result

    # ------------------------------------------------------------------ #
    # 2) T81 补件登记
    # ------------------------------------------------------------------ #
    def submit_supplement(
        self,
        number: str,
        *,
        materials: list[str] | None = None,
        operator: str = "分区资料员",
        note: str | None = None,
    ) -> dict[str, Any]:
        batch, item = self._find_item(number)
        material_list = [m for m in (materials or []) if str(m).strip()] or [
            f"{number} 替代原件（补件登记）"
        ]
        dossier_changes: dict[str, Any] = {}
        with store.edit(FLOW_MODULE):
            st = self._state()
            b = next(x for x in st["batches"] if x["batch_id"] == batch["batch_id"])
            it = next(i for i in b["items"] if i["item_id"] == item["item_id"])
            existing = list(it.get("补件材料") or [])
            for m in material_list:
                if m not in existing:
                    existing.append(m)
            it["补件材料"] = existing
            it["补件状态"] = "替代原件已交齐"
            self._event(
                st, operator, f"{number} 补件登记",
                f"{it['分区']} 交齐 {len(material_list)} 项替代原件：{'、'.join(material_list)}。"
                + (f" 备注：{note}" if note else ""),
            )
            dossier = self._dossier_for_report(it["分区"], it["报告编号"], it["报告版本"])
            if dossier is not None:
                merged = list(dossier.get("补证材料") or [])
                for m in material_list:
                    if m not in merged:
                        merged.append(m)
                dossier_changes = {"补证件齐": True, "补证材料": merged, "最近补件时间": now_text()}
            out = {
                "ok": True,
                "message": f"{number}（{it['分区']}）替代原件补件已登记，分区具备复审条件。",
                "item": dict(it),
                "dossier_id": dossier.get("id") if dossier else None,
            }
        if dossier_changes and out.get("dossier_id"):
            self._sync_dossier(out["dossier_id"], dossier_changes)
        return out

    # ------------------------------------------------------------------ #
    # 3) 档案员提交本批复审排班（单时段；不指定时段归属）
    # ------------------------------------------------------------------ #
    def submit_schedule(
        self,
        *,
        batch_ref: str | int | None = None,
        receipt_no: str | None = None,
        slot_id: str | None = None,
        operator: str = "档案员·档案岗",
        note: str | None = None,
    ) -> dict[str, Any]:
        ref = batch_ref if batch_ref is not None else receipt_no
        batch = self._find_batch(ref)

        if batch.get("schedule"):
            st = self._state()
            return {
                "ok": True,
                "replayed": True,
                "message": f"批次 {batch['批次编号']} 的本批复审排班已提交过，回查原排班与时段落位。",
                "schedule": batch["schedule"],
                "batch": self.batch_view(batch),
                "slot": self.slot_view(st["slot"]),
            }

        with store.edit(FLOW_MODULE):
            st = self._state()
            b = next(x for x in st["batches"] if x["batch_id"] == batch["batch_id"])
            slot = st["slot"]
            if slot_id and slot_id != slot["slot_id"]:
                raise WorkflowError(f"本班只有一个现场核证时段 {slot['slot_id']}，没有 {slot_id}", 404)
            if b.get("schedule"):
                return {
                    "ok": True, "replayed": True,
                    "message": "本批排班已存在，回查原排班。",
                    "schedule": b["schedule"], "slot": self.slot_view(slot),
                }

            c = st["counters"]
            plan_rows: list[dict[str, Any]] = []
            primary_arr: dict[str, Any] | None = None

            # 规则一：已实际撤件且替代原件齐件的分区先用时段（避免齐件分区空等）。
            for item in b["items"]:
                zone = item["分区"]
                tag = self._zone_tag(zone)
                ready = (
                    item["处置状态"] == DISP_EFFECTIVE
                    and "交齐" in str(item.get("补件状态", ""))
                )
                if ready and primary_arr is None:
                    c["arr"] += 1
                    arr = {
                        "arrangement_id": f"ARR-{tag}-{c['arr']:02d}",
                        "分区": zone,
                        "报告编号": item["报告编号"],
                        "报告版本": item["报告版本"],
                        "item_id": item["item_id"],
                        "序号": 1,
                        "状态": ARR_PENDING_CONFIRM,
                        "落位依据": "撤件已生效且替代原件已交齐，先让 T81 用时段，避免齐件分区空等",
                        "确认方": None,
                        "确认时间": None,
                        "核证结果": None,
                        "核证人": None,
                        "核证时间": None,
                        "接续自": None,
                    }
                    slot["arrangements"].append(arr)
                    primary_arr = arr
                    plan_rows.append({
                        "序号": 1, "分区": zone, "报告编号": item["报告编号"],
                        "落位": "可执行复审安排（待竣工移交申请确认）",
                        "安排编号": arr["arrangement_id"],
                        "条件": "补件齐件、撤件当场生效",
                    })
                elif item["处置状态"] == DISP_PAPER_PENDING:
                    # 规则二：纸件在途、本班交接 deadline 紧的分区只做时段暂留。
                    c["hold"] += 1
                    hold = {
                        "hold_id": f"HOLD-{tag}-{c['hold']:02d}",
                        "分区": zone,
                        "报告编号": item["报告编号"],
                        "报告版本": item["报告版本"],
                        "item_id": item["item_id"],
                        "序号": 2,
                        "状态": HOLD_RESERVED,
                        "性质": "时段暂留：不是可执行复审安排，没有核证结果，也不提前撤掉 T82",
                        "暂留原因": (
                            f"{item['报告编号']} 原纸件从工地送回途中，预计时段开始前到；"
                            f"{zone} 本班交接、下次复审赶不上，暂留时段使结论出来后仍有机会赶上本班"
                        ),
                        "转为安排编号": None,
                        "释放原因": None,
                        "创建时间": now_text(),
                    }
                    slot["holds"].append(hold)
                    plan_rows.append({
                        "序号": 2, "分区": zone, "报告编号": item["报告编号"],
                        "落位": "时段暂留（非可执行安排，待纸件结论）",
                        "暂留编号": hold["hold_id"],
                        "条件": "纸件复验应撤→前序核证后串行接续；不应撤→立即释放给能办分区",
                    })
                else:
                    plan_rows.append({
                        "序号": len(plan_rows) + 1, "分区": zone,
                        "报告编号": item["报告编号"],
                        "落位": f"无时段落位（处置状态：{item['处置状态']}）",
                        "条件": "—",
                    })

            schedule = {
                "schedule_id": f"PB-{SHIFT_DATE.replace('-', '')}-{b['批次编号'][-3:]}",
                "批次编号": b["批次编号"],
                "回执编号": b["回执编号"],
                "slot_id": slot["slot_id"],
                "档案员": operator,
                "提交时间": now_text(),
                "提交备注": note,
                "提交时是否指定时段归属": False,
                "排班说明": (
                    "档案员就本批提交一次复审排班；提交时没有把剩下的时段指定给谁，"
                    "由排班规则按“齐件先办、在途紧急分区暂留接续”落位"
                ),
                "排班规则": [
                    "已齐件且撤件已生效的 T81/甲分区先使用唯一时段，生成待竣工确认的复审安排",
                    "T82/乙分区纸件未到、撤件未定，仅登记时段暂留；暂留不产生可执行安排",
                    "纸件结论为应撤：T81 核证完成后时段串行接续给 T82；",
                    "纸件结论为不应撤：T82 暂留立即释放给能办的分区；",
                    "任何时候同一时段不得存在两份可执行复审安排",
                ],
                "候选落位": plan_rows,
                "状态": "已提交·待竣工移交确认时段",
            }
            b["schedule_id"] = schedule["schedule_id"]
            b["schedule"] = schedule
            slot["状态"] = "已排班·待竣工确认"
            self._event(
                st, operator, "提交本批复审排班",
                f"就批次 {b['批次编号']} 提交排班 {schedule['schedule_id']}，"
                f"时段 {slot['slot_id']}：{'; '.join(p['报告编号'] + '→' + p['落位'] for p in plan_rows)}。",
            )
            return {
                "ok": True,
                "replayed": False,
                "message": "本批复审排班已提交：T81（甲分区）先落位为待确认复审安排，T82（乙分区）仅作时段暂留。",
                "schedule": schedule,
                "batch": self.batch_view(b),
                "slot": self.slot_view(slot),
            }

    # ------------------------------------------------------------------ #
    # 4) 竣工移交凭回执受理补证复审、确认时段、派定分区
    # ------------------------------------------------------------------ #
    def completion_apply(
        self,
        *,
        batch_ref: str | int | None = None,
        receipt_no: str | None = None,
        operator: str = "竣工移交岗·沈移交",
        note: str | None = None,
    ) -> dict[str, Any]:
        ref = batch_ref if batch_ref is not None else receipt_no
        batch = self._find_batch(ref)

        if batch.get("acceptance"):
            st = self._state()
            return {
                "ok": True,
                "replayed": True,
                "message": "竣工移交已凭该回执受理补证复审，回查实际派定分区与时段确认结果（不重复派证）。",
                "acceptance": batch["acceptance"],
                "办理列表": batch["办理列表"],
                "batch": self.batch_view(batch),
                "slot": self.slot_view(st["slot"]),
                "tasks": [t for t in st["tasks"] if t["批次编号"] == batch["批次编号"]],
            }

        dossier_syncs: list[tuple[int, dict[str, Any]]] = []
        with store.edit(FLOW_MODULE):
            st = self._state()
            b = next(x for x in st["batches"] if x["batch_id"] == batch["batch_id"])
            slot = st["slot"]
            c = st["counters"]
            c["acceptance"] += 1
            now = now_text()
            acceptance = {
                "受理编号": f"SL-{SHIFT_DATE.replace('-', '')}-{c['acceptance']:03d}",
                "回执编号": b["回执编号"],
                "批次编号": b["批次编号"],
                "受理岗": operator,
                "受理时间": now,
                "受理依据": "检测撤件处置回执",
                "受理动作": "受理补证复审并确认本批复审时段",
                "备注": note,
                "状态": "已受理",
            }
            b["acceptance"] = acceptance

            dispatched: list[dict[str, Any]] = []
            pending_notes: list[dict[str, Any]] = []

            for item in b["items"]:
                zone, number, version = item["分区"], item["报告编号"], item["报告版本"]
                if item["处置状态"] != DISP_EFFECTIVE:
                    hold = next((h for h in slot["holds"] if h["item_id"] == item["item_id"]), None)
                    pending_notes.append({
                        "报告编号": number, "分区": zone,
                        "原因": f"处置状态为「{item['处置状态']}」，尚未实际撤件，不派补证",
                        "时段暂留编号": hold["hold_id"] if hold else None,
                    })
                    continue

                dossier = self._dossier_for_report(zone, number, version)
                if dossier is None:
                    pending_notes.append({
                        "报告编号": number, "分区": zone,
                        "原因": f"竣工移交案卷未引用 {number}@{version}，不派补证",
                    })
                    continue

                round_no = len(dossier.get("审核轮次") or []) + 1
                task_id = f"SUP-{self._zone_tag(zone)}-R{round_no}"
                existing_task = next((t for t in st["tasks"] if t["task_id"] == task_id), None)
                if existing_task is None:
                    task = {
                        "task_id": task_id,
                        "分区": zone,
                        "报告编号": number,
                        "报告版本": version,
                        "批次编号": b["批次编号"],
                        "回执编号": b["回执编号"],
                        "来源回执": b["回执编号"],
                        "类型": "补证复审",
                        "审核轮次": round_no,
                        "材料清单": list(dossier.get("补证材料") or item.get("补件材料") or []),
                        "状态": "已派·待核证",
                        "安排编号": None,
                        "复审结果": None,
                        "派证时间": now,
                        "核证时间": None,
                    }
                    st["tasks"].append(task)
                else:
                    task = existing_task

                arr = next(
                    (a for a in slot["arrangements"]
                     if a["item_id"] == item["item_id"] and a["状态"] == ARR_PENDING_CONFIRM),
                    None,
                )
                if arr is not None:
                    arr["状态"] = ARR_EXECUTABLE
                    arr["确认方"] = operator
                    arr["确认时间"] = now
                    task["安排编号"] = arr["arrangement_id"]

                row_entry = {
                    "分区": zone,
                    "报告编号": number,
                    "报告版本": version,
                    "task_id": task["task_id"],
                    "审核轮次": round_no,
                    "安排编号": task.get("安排编号"),
                    "派证时间": now,
                    "状态": "已派补证·时段已确认" if task.get("安排编号") else "已派补证·待时段接续",
                }
                b["办理列表"] = [
                    x for x in b["办理列表"] if x["报告编号"] != number
                ] + [row_entry]
                dispatched.append(row_entry)

                reason = (
                    f"依据 {b['回执编号']}：{number}（{version}）{item.get('撤件事由')}，"
                    f"撤件已生效（{item.get('生效方式') or item.get('复核结论')}），"
                    f"受理补证复审第 {round_no} 轮"
                )
                dossier_syncs.append((dossier["id"], {
                    "后来撤件理由": reason,
                    "补证复审任务": task_id,
                    "移交状态": "补证复审中·原材料与首轮审核留存",
                }))

            b["未派证说明"] = pending_notes
            slot["状态"] = "已确认·核证待办"
            executable = self._executable_arrangements(slot)
            if len(executable) > 1:
                raise WorkflowError(
                    f"时段 {slot['slot_id']} 出现 {len(executable)} 份可执行安排，违反单时段不变量",
                    409,
                )
            self._event(
                st, operator, "竣工移交受理回执·确认时段·派补证",
                f"受理 {b['回执编号']}，实际派定分区："
                f"{[d['分区'] + '(' + d['报告编号'] + ')' for d in dispatched]}；"
                f"未派证：{[p['分区'] for p in pending_notes]}；"
                f"时段 {slot['slot_id']} 可执行安排数={len(executable)}。",
            )
            out = {
                "ok": True,
                "replayed": False,
                "message": (
                    f"竣工移交已受理回执 {b['回执编号']} 并确认时段 {slot['slot_id']}："
                    f"已向 {[d['分区'] for d in dispatched]} 派补证复审；"
                    f"未实际撤件/未引用该版的分区不派证。"
                ),
                "acceptance": acceptance,
                "办理列表": b["办理列表"],
                "未派证说明": pending_notes,
                "batch": self.batch_view(b),
                "slot": self.slot_view(slot),
                "tasks": [t for t in st["tasks"] if t["批次编号"] == b["批次编号"]],
            }

        for dossier_id, changes in dossier_syncs:
            self._sync_dossier(dossier_id, changes)
        return out

    # ------------------------------------------------------------------ #
    # 5) T82 原纸件复验：应撤 / 不应撤 两种结论
    # ------------------------------------------------------------------ #
    def paper_review(
        self,
        number: str,
        conclusion: str,
        *,
        reviewer: str = "复核员·高复核",
        note: str | None = None,
    ) -> dict[str, Any]:
        verdict = normalize_conclusion(conclusion)
        batch_ref, item_ref = self._find_item(number)
        report_row = self._find_report_row(number)

        report_changes: dict[str, Any] = {}
        dossier_id: int | None = None
        dossier_update: dict[str, Any] = {}
        review_log_entry: dict[str, Any] | None = None
        with store.edit(FLOW_MODULE):
            st = self._state()
            b = next(x for x in st["batches"] if x["batch_id"] == batch_ref["batch_id"])
            item = next(i for i in b["items"] if i["item_id"] == item_ref["item_id"])
            slot = st["slot"]
            now = now_text()

            if item["处置状态"] != DISP_PAPER_PENDING:
                return {
                    "ok": False,
                    "message": f"{number} 的纸件复核结论已签发（{item['处置状态']}），不能重复复验或改判。",
                    "batch": self.batch_view(b),
                    "slot": self.slot_view(slot),
                }

            item["复核结论"] = f"{verdict}（纸件复验）"
            item["复核员"] = reviewer
            item["复核时间"] = now
            item["纸件状态"] = "T82 原纸件已取回并核验"
            dossier = self._dossier_for_report(item["分区"], item["报告编号"], item["报告版本"])
            if dossier is not None:
                dossier_id = dossier["id"]
            review_log_entry = {
                "时间": now, "复核员": reviewer, "报告编号": number,
                "批次编号": b["批次编号"], "回执编号": b["回执编号"],
                "纸件": "工地送回的原纸件", "结论": verdict, "备注": note,
            }

            if verdict == "应撤":
                item["处置状态"] = DISP_EFFECTIVE
                item["生效方式"] = f"原纸件复核结论「应撤」，撤件生效（{reviewer}）"
                item["生效时间"] = now
                item["办理说明"] = "纸件复核应撤，撤件生效；已备齐替代件须补证复审以赶上本班交接"
                report_changes = {
                    "status": "已撤回", "pending": False, "abnormal": True,
                    "撤件状态": "已撤件（T82 原纸件复核应撤）", "撤件时间": now,
                }

                # 现在才满足“实际撤件 + 引用该版报告”，给乙分区派补证。
                round_no = len((dossier or {}).get("审核轮次") or []) + 1
                task_id = f"SUP-{self._zone_tag(item['分区'])}-R{round_no}"
                task = next((t for t in st["tasks"] if t["task_id"] == task_id), None)
                if task is None:
                    task = {
                        "task_id": task_id,
                        "分区": item["分区"],
                        "报告编号": number,
                        "报告版本": item["报告版本"],
                        "批次编号": b["批次编号"],
                        "回执编号": b["回执编号"],
                        "来源回执": b["回执编号"],
                        "类型": "补证复审",
                        "审核轮次": round_no,
                        "材料清单": list((dossier or {}).get("补证材料") or item.get("补件材料") or []),
                        "状态": "已派·待时段接续核证",
                        "安排编号": None,
                        "复审结果": None,
                        "派证时间": now,
                        "核证时间": None,
                    }
                    st["tasks"].append(task)
                if not any(x["报告编号"] == number for x in b["办理列表"]):
                    b["办理列表"].append({
                        "分区": item["分区"], "报告编号": number,
                        "报告版本": item["报告版本"], "task_id": task_id,
                        "审核轮次": round_no, "安排编号": None,
                        "派证时间": now, "状态": "已派补证·待时段接续",
                    })
                b["未派证说明"] = [
                    p for p in b.get("未派证说明", []) if p["报告编号"] != number
                ]

                hold = next((h for h in slot["holds"] if h["item_id"] == item["item_id"]), None)
                if hold is not None:
                    hold["状态"] = HOLD_READY
                    hold["待接续时间"] = now
                    hold["接续条件"] = "甲分区 ARR-JIA 核证完成后，时段串行接续为本分区可执行安排"

                if all(i["处置状态"] == DISP_EFFECTIVE for i in b["items"]):
                    b["状态"] = "本批报告全部撤件生效（T81 当场生效；T82 纸件复核应撤）"
                self._event(
                    st, reviewer, f"{number} 纸件复验·应撤",
                    f"复核员 {reviewer} 核验工地送回原纸件，签发「应撤」：{number} 撤件生效；"
                    f"{item['分区']} 补证任务 {task_id} 已派，暂留 {hold['hold_id'] if hold else '-'} "
                    f"转为待接续；时段仍只有甲分区一份可执行安排。",
                )
                out = {
                    "ok": True,
                    "branch": "withdraw_upheld",
                    "message": f"T82 纸件复验结论为「应撤」，T82 撤件生效；乙分区补证责任已派，时段待 T81 核证后接续。",
                    "verdict": verdict,
                    "item": dict(item),
                    "batch": self.batch_view(b),
                    "slot": self.slot_view(slot),
                    "tasks": [t for t in st["tasks"] if t["批次编号"] == b["批次编号"]],
                    "next_action": "先登记 T81/甲分区核证结果，再调用时段接续（advance）把暂留转为 T82 可执行安排",
                }
                dossier_reason = (
                    f"依据 {b['回执编号']} 及复核员 {reviewer} 原纸件复验结论「应撤」："
                    f"T82 {item.get('撤件事由')}，撤件生效；已备齐替代件进入第 {round_no} 轮补证复审"
                )
                dossier_update = {
                    "后来撤件理由": dossier_reason,
                    "补证复审任务": task_id,
                    "移交状态": "补证复审中·现有首轮材料与轮次留存",
                }
            else:
                item["处置状态"] = DISP_REJECTED
                item["办理说明"] = "纸件复验不应撤，撤件不成立；T82 报告与乙分区现有送审继续有效"
                report_changes = {
                    "撤件状态": "批次撤件经原纸件复核不应撤，报告继续有效",
                    # 关键：不修改 status，T82 仍为已确认、abnormal 保持 False
                }
                hold = next((h for h in slot["holds"] if h["item_id"] == item["item_id"]), None)
                released_to = "甲分区"
                if hold is not None:
                    hold["状态"] = HOLD_RELEASED
                    hold["释放时间"] = now
                    hold["释放原因"] = (
                        "T82 原纸件复验结论为不应撤，撤件不成立；"
                        "按规则必须释放为 T82 暂留的时段"
                    )
                    slot["最近释放"] = {
                        "hold_id": hold["hold_id"], "报告编号": number,
                        "释放时间": now, "释放承接分区": released_to,
                        "说明": (
                            "释放的时段容量回流排班池；甲分区替代原件已交齐、"
                            "持有本时段唯一可执行安排，是当前能办的分区"
                        ),
                    }
                b["状态"] = "已办结：T81 撤件生效；T82 纸件复验不应撤（撤件驳回，原报告照常有效）"
                self._event(
                    st, reviewer, f"{number} 纸件复验·不应撤",
                    f"复核员 {reviewer} 核验原纸件，签发「不应撤」：T82 不撤件、保持有效；"
                    f"乙分区不派补证；暂留 {hold['hold_id'] if hold else '-'} 已释放给能办的 {released_to}。",
                )
                out = {
                    "ok": True,
                    "branch": "withdraw_rejected",
                    "message": "T82 纸件复验结论为「不应撤」：T82 不予撤件、现有送审继续有效；暂留时段已释放给能办的甲分区，未派发乙分区补证。",
                    "verdict": verdict,
                    "item": dict(item),
                    "batch": self.batch_view(b),
                    "slot": self.slot_view(slot),
                    "tasks": [t for t in st["tasks"] if t["批次编号"] == b["批次编号"]],
                    "next_action": "登记 T81/甲分区核证结果完成本时段复审；T82 无需接续安排",
                }
                dossier_update = {
                    "后来撤件结论": "不应撤（原纸件复核），撤件申请不成立，现有送审继续有效",
                    "移交状态": "现有送审有效·照常本班交接",
                }

        # 流程事务提交后再同步竣工移交案卷与检测报告视图，避免跨集合写事务嵌套。
        if dossier_id is not None and review_log_entry is not None:
            self._append_dossier_review_log(dossier_id, review_log_entry)
            if dossier_update:
                self._sync_dossier(dossier_id, dossier_update)
        if report_changes:
            self._sync_report(report_row["id"], report_changes)
        return out

    # ------------------------------------------------------------------ #
    # 6) 现场核证结果登记 + 时段接续
    # ------------------------------------------------------------------ #
    def verify_arrangement(
        self,
        arrangement_id: str,
        *,
        result: str = "通过",
        reviewer: str = "现场核证岗·核证员",
        note: str | None = None,
    ) -> dict[str, Any]:
        result_cn = "通过" if str(result).strip() in {"通过", "合格", "pass", "ok"} else "不通过"
        st = self._state()
        slot = st["slot"]
        arr = next((a for a in slot["arrangements"] if a["arrangement_id"] == arrangement_id), None)
        if arr is None:
            raise WorkflowError(f"复审安排不存在：{arrangement_id}", 404)
        if arr["状态"] not in {ARR_EXECUTABLE, ARR_IN_PROGRESS}:
            return {
                "ok": False,
                "message": f"安排 {arrangement_id} 当前状态为「{arr['状态']}」，不能登记核证结果。",
                "slot": self.slot_view(slot),
            }

        now = now_text()
        arr["状态"] = ARR_DONE if result_cn == "通过" else ARR_FAILED
        arr["核证结果"] = result_cn
        arr["核证人"] = reviewer
        arr["核证时间"] = now
        arr["核证备注"] = note

        task = next((t for t in st["tasks"] if t.get("安排编号") == arrangement_id), None)
        if task is not None:
            task["复审结果"] = result_cn
            task["核证时间"] = now
            task["状态"] = "复审通过·已完成" if result_cn == "通过" else "复审不通过"

        self._event(
            st, reviewer, "现场核证登记",
            f"时段 {slot['slot_id']} 安排 {arrangement_id}（{arr['分区']}/{arr['报告编号']}）"
            f"现场核证结果：{result_cn}。"
            + (f" 备注：{note}" if note else ""),
        )

        # 汇总时段级状态：没有在办安排且没有待处理暂留 → 时段办结；
        # 前序完成但仍有待接续暂留 → 等待接续。
        if not self._executable_arrangements(slot):
            if any(h["状态"] == HOLD_READY for h in slot["holds"]):
                slot["状态"] = "待接续"
            elif not any(h["状态"] in {HOLD_RESERVED, HOLD_READY} for h in slot["holds"]):
                slot["状态"] = "已完成"
        self._persist_state(st)

        dossier = self._dossier_for_report(arr["分区"], arr["报告编号"], arr.get("报告版本", "V1"))
        if dossier is not None and task is not None:
            self._append_dossier_round(dossier["id"], {
                "轮次": task["审核轮次"],
                "类型": f"补证复审（第{task['审核轮次']}轮）",
                "结论": result_cn,
                "核证时段": slot["slot_id"],
                "安排编号": arrangement_id,
                "核证人": reviewer,
                "时间": now,
                "备注": note or "替代原件现场核证",
            })
            self._sync_dossier(dossier["id"], {
                "补证复审结论": result_cn,
                "移交状态": "补证复审通过·可进入本班交接" if result_cn == "通过" else "补证复审不通过",
            })

        continuation = [h for h in slot["holds"] if h["状态"] == HOLD_READY]
        return {
            "ok": True,
            "message": f"{arr['分区']}（{arr['报告编号']}）补证复审核证{result_cn}。"
                       + ("存在待接续暂留，可调用时段接续。" if continuation else ""),
            "arrangement": dict(arr),
            "task": dict(task) if task else None,
            "slot": self.slot_view(slot),
            "continuation_available": bool(continuation),
            "pending_holds": [dict(h) for h in continuation],
        }

    def advance_slot(
        self,
        *,
        slot_id: str | None = None,
        operator: str = "档案员·排班岗",
    ) -> dict[str, Any]:
        st = self._state()
        slot = st["slot"]
        if slot_id and slot_id != slot["slot_id"]:
            raise WorkflowError(f"时段不存在：{slot_id}", 404)

        active = self._executable_arrangements(slot)
        if active:
            a = active[0]
            return {
                "ok": False,
                "advanced": False,
                "message": (
                    f"时段 {slot['slot_id']} 已有可执行复审安排 {a['arrangement_id']}"
                    f"（{a['分区']}/{a['报告编号']}，状态 {a['状态']}）尚未核证完成；"
                    "同一时段不能发出两份可执行复审安排，请先登记核证结果再接续。"
                ),
                "slot": self.slot_view(slot),
                "active_arrangement": dict(a),
            }

        pending = sorted(
            (h for h in slot["holds"] if h["状态"] == HOLD_READY),
            key=lambda h: h.get("序号", 0),
        )
        if not pending:
            return {
                "ok": True,
                "advanced": False,
                "message": "当前没有待接续的暂留安排（T82 结论未到，或暂留已释放/已接续）。",
                "slot": self.slot_view(slot),
            }

        hold = pending[0]
        c = st["counters"]
        c["arr"] += 1
        arr = {
            "arrangement_id": f"ARR-{self._zone_tag(hold['分区'])}-{c['arr']:02d}",
            "分区": hold["分区"],
            "报告编号": hold["报告编号"],
            "报告版本": hold.get("报告版本", "V1"),
            "item_id": hold["item_id"],
            "序号": len(slot["arrangements"]) + 1,
            "状态": ARR_EXECUTABLE,
            "落位依据": "前一分区核证完成，纸件结论为应撤，暂留串行接续为本时段可执行安排",
            "确认方": operator,
            "确认时间": now_text(),
            "核证结果": None,
            "核证人": None,
            "核证时间": None,
            "接续自": hold["hold_id"],
        }
        slot["arrangements"].append(arr)
        hold["状态"] = HOLD_TAKEN
        hold["转为安排编号"] = arr["arrangement_id"]
        slot["状态"] = "核证接续中"

        task = next(
            (t for t in st["tasks"]
             if t["报告编号"] == hold["报告编号"] and not t.get("安排编号")),
            None,
        )
        if task is not None:
            task["安排编号"] = arr["arrangement_id"]
            task["状态"] = "已派·核证中"
        for b in st["batches"]:
            for row in b.get("办理列表", []):
                if row.get("报告编号") == hold["报告编号"]:
                    row["安排编号"] = arr["arrangement_id"]
                    row["状态"] = "已派补证·时段接续可执行"

        self._event(
            st, operator, "时段接续",
            f"时段 {slot['slot_id']}：{hold['hold_id']}（{hold['分区']}/{hold['报告编号']}）"
            f"接续为可执行安排 {arr['arrangement_id']}；此时段可执行安排仍只有 1 份。",
        )
        executable = self._executable_arrangements(slot)
        if len(executable) > 1:
            raise WorkflowError("接续后同一时段出现两份可执行安排", 409)
        self._persist_state(st)
        return {
            "ok": True,
            "advanced": True,
            "message": f"时段已接续：{hold['分区']}（{hold['报告编号']}）的暂留转为可执行安排 {arr['arrangement_id']}。",
            "new_arrangement": dict(arr),
            "hold": dict(hold),
            "slot": self.slot_view(slot),
            "task": dict(task) if task else None,
        }

    def slot_summary(self) -> dict[str, Any]:
        return self.slot_view(self._state()["slot"])


workflow = WithdrawalWorkflow()
