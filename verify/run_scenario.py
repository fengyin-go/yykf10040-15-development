#!/usr/bin/env python3
"""S11 批次撤件端到端验收脚本（仅用标准库）。

按题面规定的顺序，对「应撤」「不应撤」两条纸件复验分支各起一个
全新后端进程 + 全新 SQLite 库，驱动真实 HTTP 接口并断言：

  1. 一次批量提交 T81/T82（T83 不选）→ 处置回执；T81 当场生效、T82 待纸件复核
  2. 给 T81 补件 → 甲分区齐件
  3. 档案员提交本批排班（不指定时段归属）→ T81 待确认安排 + T82 非可执行暂留
  4. 竣工移交凭回执受理并确认时段 → 仅甲分区派补证，单时段仅 1 份可执行安排
  5. T82 纸件复验：
       - 应撤：T82 生效、乙分区派证；守卫拒绝在 T81 未完成时接续；
               T81 核证通过 → 时段接续 T82 → T82 核证通过
       - 不应撤：T82 保持有效、不派乙补证；暂留释放给能办的甲分区；
               T81 核证通过收尾
  6. 重办原批 → 仅回查，不新增补证责任；T83 与丙分区照常
  7. 全程校验「同一时段至多一份可执行复审安排」不变量

用法： python3 run_scenario.py [--branch upheld|rejected|both]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND_DIR = Path("/workspace/backend")
VENV_PY = BACKEND_DIR / ".venv" / "bin" / "python"
VERIFY_DIR = Path(__file__).resolve().parent
RUNTIME_DIR = VERIFY_DIR / "runtime"

BRANCHES = {
    "upheld": "应撤",
    "rejected": "不应撤",
}


class Client:
    def __init__(self, base: str, trace: list[dict]):
        self.base = base
        self.trace = trace
        self.step_no = 0

    def call(self, method: str, path: str, body=None, step: str = ""):
        self.step_no += 1
        url = self.base + path
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            url, data=data, method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8")
                status = resp.status
                parsed = json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            status = exc.code
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = {"_raw": raw}
        except Exception as exc:  # 连接失败等
            status, parsed = 0, {"_error": repr(exc)}
        record = {
            "step_no": self.step_no, "step": step, "method": method, "path": path,
            "request": body, "status": status, "response": parsed,
        }
        self.trace.append(record)
        return status, parsed


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def start_server(branch: str) -> tuple[subprocess.Popen, int, Path]:
    branch_dir = RUNTIME_DIR / branch
    shutil.rmtree(branch_dir, ignore_errors=True)
    branch_dir.mkdir(parents=True, exist_ok=True)
    db_path = branch_dir / "workbench.sqlite3"
    port = free_port()
    log_path = branch_dir / "server.log"
    env = os.environ.copy()
    env["WORKBENCH_DB"] = str(db_path)
    env["PYTHONPATH"] = str(BACKEND_DIR)
    log_f = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [str(VENV_PY), "-m", "uvicorn", "app.main:app",
         "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=str(BACKEND_DIR), env=env, stdout=log_f, stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    deadline = time.time() + 45
    while time.time() < deadline:
        if proc.poll() is not None:
            log_f.flush()
            raise RuntimeError(f"后端进程提前退出，见 {log_path}\n{log_path.read_text(encoding='utf-8')[-2000:]}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as resp:
                if resp.status == 200:
                    return proc, port, branch_dir
        except Exception:
            time.sleep(0.4)
    proc.kill()
    raise RuntimeError("后端健康检查超时")


def stop_server(proc: subprocess.Popen) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=8)


def run_branch(branch: str) -> dict:
    verdict_cn = BRANCHES[branch]
    trace: list[dict] = []
    checks: list[dict] = []
    proc = None
    summary: dict = {"branch": branch, "verdict": verdict_cn, "checks": checks, "trace": trace}

    def check(name: str, cond: bool, detail: str = "") -> bool:
        item = {"name": name, "passed": bool(cond), "detail": str(detail)[:800]}
        checks.append(item)
        print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f" — {str(detail)[:160]}" if detail and not cond else ""))
        return bool(cond)

    try:
        proc, port, branch_dir = start_server(branch)
        base = f"http://127.0.0.1:{port}"
        cli = Client(base, trace)
        print(f"\n================ 分支：T82 纸件复验结论 = {verdict_cn}（端口 {port}） ================")

        def state():
            _, data = cli.call("GET", "/api/withdrawal/state", step="读取流程快照")
            return data

        def assert_invariant(tag: str):
            st = state()
            inv = st.get("invariants", {})
            ok = inv.get("satisfied") is True and inv.get("slot_executable_arrangements", 0) <= 1
            check(f"[{tag}] 单时段可执行安排≤1 不变量", ok,
                  f"count={inv.get('slot_executable_arrangements')}")
            return st

        # ---- 0. 初始场景数据 -------------------------------------------
        _, reports_page = cli.call("GET", "/api/test_report?size=200", step="读取检测报告列表")
        reports = {r["报告编号"]: r for r in reports_page.get("items", [])}
        check("种子含 T81/T82/T83", all(k in reports for k in ("T81", "T82", "T83")),
              f"numbers={sorted(reports)}")
        check("初始 T81/T82/T83 均为已确认",
              all(reports[k].get("status") == "已确认" for k in ("T81", "T82", "T83")),
              {k: reports[k].get("status") for k in ("T81", "T82", "T83")})

        _, comp_page = cli.call("GET", "/api/completion?size=200", step="读取竣工移交列表")
        dossiers = {d.get("分区"): d for d in comp_page.get("items", []) if d.get("分区")}
        jia0, yi0, bing0 = dossiers.get("甲分区"), dossiers.get("乙分区"), dossiers.get("丙分区")
        check("三个分区移交案卷齐备", all(d is not None for d in (jia0, yi0, bing0)))
        jia_rounds_0 = len(jia0.get("审核轮次") or [])
        jia_materials_0 = list(jia0.get("原材料") or [])
        yi_rounds_0 = len(yi0.get("审核轮次") or [])
        check("甲案卷首轮审核轮次=1 且原材料已封存", jia_rounds_0 == 1 and len(jia_materials_0) >= 2,
              f"rounds={jia_rounds_0}, materials={jia_materials_0}")

        # ---- 1. 批量提交 T81+T82 ---------------------------------------
        st_code, r = cli.call("POST", "/api/withdrawal/batches",
                              {"report_numbers": ["T81", "T82"], "operator": "质检员·林检"},
                              step="①批量提交 T81/T82 撤件")
        check("批量提交 HTTP 200 且 ok", st_code == 200 and r.get("ok") is True, r.get("detail") or r.get("message"))
        check("首次提交非重放", r.get("replayed") is False)
        batch = r.get("batch") or {}
        receipt_no = batch.get("回执编号")
        batch_no = batch.get("批次编号")
        check("生成检测撤件处置回执编号", bool(receipt_no) and receipt_no.startswith("CJHC-"), receipt_no)
        items = {i["报告编号"]: i for i in batch.get("items", [])}
        check("回执逐项含 T81/T82 两项", set(items) == {"T81", "T82"}, list(items))
        check("T81 错页已核定→撤件当场生效", items["T81"]["处置状态"] == "撤件生效"
              and items["T81"].get("生效时间"), items["T81"].get("处置状态"))
        check("T82 待纸件复核且未提前撤件", items["T82"]["处置状态"] == "待纸件复核"
              and "不得提前撤件" in items["T82"].get("办理说明", ""), items["T82"].get("处置状态"))
        check("回执未勾选清单含 T83", any(n["报告编号"] == "T83" for n in batch.get("未勾选报告", [])),
              batch.get("未勾选报告"))

        _, t81row = cli.call("GET", f"/api/test_report/{reports['T81']['id']}", step="回查 T81 报告")
        _, t82row = cli.call("GET", f"/api/test_report/{reports['T82']['id']}", step="回查 T82 报告")
        _, t83row = cli.call("GET", f"/api/test_report/{reports['T83']['id']}", step="回查 T83 报告")
        check("T81 报告状态=已撤回", t81row.get("status") == "已撤回" and t81row.get("abnormal") is True,
              t81row.get("status"))
        check("T82 报告仍=已确认（现有送审有效）", t82row.get("status") == "已确认" and t82row.get("abnormal") is False,
              t82row.get("status"))
        check("T83 报告保持已确认", t83row.get("status") == "已确认", t83row.get("status"))
        assert_invariant("提交后")

        # 立即重复提交同一原批：只回查，不产生新批次/新责任
        _, r_dup = cli.call("POST", "/api/withdrawal/batches",
                            {"report_numbers": ["T82", "T81"], "operator": "质检员·林检"},
                            step="①b 同批乱序重复提交")
        check("重复提交识别为重放且同一回执", r_dup.get("replayed") is True
              and (r_dup.get("batch") or {}).get("回执编号") == receipt_no, r_dup.get("message"))
        _, batches_page = cli.call("GET", "/api/withdrawal/batches", step="批次列表")
        check("批次列表仍只有 1 个批次", len(batches_page.get("items", [])) == 1,
              len(batches_page.get("items", [])))

        # ---- 2. 给 T81 补件 --------------------------------------------
        _, sup = cli.call("POST", "/api/withdrawal/supplements/T81/submit",
                          {"materials": ["T81 替代原件（正确页码版全套）"], "operator": "甲分区资料员"},
                          step="②给 T81 登记替代原件补件")
        check("T81 补件登记成功且状态=已交齐", sup.get("ok") and "交齐" in sup.get("item", {}).get("补件状态", ""),
              sup.get("message"))
        _, comp_after_sup = cli.call("GET", "/api/completion?size=200", step="回查甲案卷补件")
        jia_now = next(d for d in comp_after_sup["items"] if d.get("分区") == "甲分区")
        check("甲案卷补证件齐=True", jia_now.get("补证件齐") is True)
        check("补件不覆盖原材料与首轮轮次",
              jia_now.get("原材料") == jia_materials_0
              and len(jia_now.get("审核轮次") or []) == jia_rounds_0,
              f"rounds={len(jia_now.get('审核轮次') or [])}")

        # ---- 3. 档案员办理本批排班 -------------------------------------
        _, sch = cli.call("POST", "/api/withdrawal/schedules",
                          {"receipt_no": receipt_no, "operator": "档案员·档小案"},
                          step="③档案员提交本批复审排班")
        check("排班提交成功", sch.get("ok") is True, sch.get("message") or sch.get("detail"))
        schedule = sch.get("schedule") or {}
        slot = sch.get("slot") or {}
        check("排班提交时未指定时段归属", schedule.get("提交时是否指定时段归属") is False)
        arrs = slot.get("arrangements", [])
        holds = slot.get("holds", [])
        check("时段落位 1 份 T81 待确认安排（尚不可执行）",
              len(arrs) == 1 and arrs[0]["报告编号"] == "T81" and arrs[0]["状态"] == "待确认"
              and slot.get("可执行安排数") == 0,
              [(a["报告编号"], a["状态"]) for a in arrs])
        check("T82 只有暂留且非可执行",
              len(holds) == 1 and holds[0]["报告编号"] == "T82" and holds[0]["状态"] == "暂留中"
              and "不是可执行" in holds[0].get("性质", ""),
              [(h["报告编号"], h["状态"]) for h in holds])
        check("排班后不变量满足", slot.get("不变量满足") is True)
        arr_jia_id = arrs[0]["arrangement_id"]
        hold_yi_id = holds[0]["hold_id"]

        _, sch2 = cli.call("POST", "/api/withdrawal/schedules",
                           {"batch": batch_no, "operator": "档案员·档小案"},
                           step="③b 重复提交排班")
        check("排班只提交一次：重复调用回查同一排班", sch2.get("replayed") is True
              and (sch2.get("schedule") or {}).get("schedule_id") == schedule.get("schedule_id"))

        # ---- 4. 竣工移交凭回执申请确认时段 -----------------------------
        _, acc = cli.call("POST", "/api/withdrawal/completion/applications",
                          {"receipt_no": receipt_no, "operator": "竣工移交岗·沈移交"},
                          step="④竣工移交受理回执并确认时段")
        check("竣工受理成功", acc.get("ok") is True, acc.get("message") or acc.get("detail"))
        check("受理回执编号一致", (acc.get("acceptance") or {}).get("回执编号") == receipt_no)
        handling = acc.get("办理列表") or []
        handling_numbers = [h["报告编号"] for h in handling]
        check("本批办理列表只派甲分区 T81（T82 未实际撤件不派）",
              handling_numbers == ["T81"], handling_numbers)
        t81_entry = handling[0] if handling else {}
        check("甲分区补证任务为第2轮且关联已确认安排",
              t81_entry.get("task_id") == "SUP-JIA-R2" and t81_entry.get("安排编号") == arr_jia_id
              and t81_entry.get("审核轮次") == 2, t81_entry)
        slot4 = acc.get("slot") or {}
        exec_arrs = [a for a in slot4.get("arrangements", []) if a["状态"] in ("可执行", "核证中")]
        check("确认后时段恰有 1 份可执行安排=ARR-JIA",
              slot4.get("可执行安排数") == 1 and len(exec_arrs) == 1
              and exec_arrs[0]["arrangement_id"] == arr_jia_id
              and exec_arrs[0]["确认方"] == "竣工移交岗·沈移交",
              [(a["arrangement_id"], a["状态"]) for a in slot4.get("arrangements", [])])
        check("未派证说明包含 T82 待纸件结论",
              any(p.get("报告编号") == "T82" for p in acc.get("未派证说明", [])))
        _, comp_acc = cli.call("GET", "/api/completion?size=200", step="回查甲案卷撤件理由")
        jia_acc = next(d for d in comp_acc["items"] if d.get("分区") == "甲分区")
        check("甲案卷追加后来撤件理由且原材料/首轮轮次保留",
              bool(jia_acc.get("后来撤件理由"))
              and jia_acc.get("原材料") == jia_materials_0
              and len(jia_acc.get("审核轮次") or []) == jia_rounds_0,
              jia_acc.get("后来撤件理由"))
        _, acc2 = cli.call("POST", "/api/withdrawal/completion/applications",
                           {"receipt_no": receipt_no}, step="④b 重复受理")
        check("竣工重复受理只回查不重复派证", acc2.get("replayed") is True
              and len(acc2.get("办理列表") or []) == 1
              and len(acc2.get("tasks") or []) == 1)
        assert_invariant("竣工确认后")

        # 接续守卫：T82 结论未出、且 T81 安排仍可执行时，禁止发出第二份安排
        _, guard0 = cli.call("POST", f"/api/withdrawal/slots/{slot['slot_id']}/advance", {},
                             step="④c 结论未到尝试接续（应被拒）")
        check("T81 未完成时接续被拒绝（单时段不变量守卫）", guard0.get("ok") is False,
              guard0.get("message"))

        # ---- 5. 纸件复验分支 -------------------------------------------
        _, pr = cli.call("POST", "/api/withdrawal/reports/T82/paper-review",
                         {"conclusion": verdict_cn, "reviewer": "复核员·高复核"},
                         step=f"⑤T82 原纸件复验={verdict_cn}")
        check(f"纸件复验接口 ok 且结论/分支={verdict_cn}",
              pr.get("ok") is True and pr.get("verdict") == verdict_cn
              and pr.get("branch") == f"withdraw_{branch}",
              pr.get("message") or pr.get("detail"))

        _, t82_after = cli.call("GET", f"/api/test_report/{reports['T82']['id']}", step="回查 T82 状态")
        _, comp_after_pr = cli.call("GET", "/api/completion?size=200", step="回查乙案卷")
        yi_pr = next(d for d in comp_after_pr["items"] if d.get("分区") == "乙分区")

        if branch == "upheld":
            check("应撤：T82 报告→已撤回且异常标记", t82_after.get("status") == "已撤回"
                  and t82_after.get("abnormal") is True, t82_after.get("status"))
            b_now = pr.get("batch") or {}
            it82 = next(i for i in b_now["items"] if i["报告编号"] == "T82")
            check("应撤：T82 逐项处置=撤件生效且记录复核结论",
                  it82["处置状态"] == "撤件生效" and "应撤" in str(it82.get("复核结论")), it82)
            hl = {h["报告编号"]: h for h in b_now.get("办理列表", [])}
            check("应撤：本批办理列表同步为甲+乙两个实际派定分区",
                  set(hl) == {"T81", "T82"} and hl["T82"]["task_id"] == "SUP-YI-R2"
                  and hl["T82"]["安排编号"] is None, hl)
            slot_pr = pr.get("slot") or {}
            check("应撤：暂留转待接续，但可执行安排仍只有 T81 一份",
                  slot_pr.get("可执行安排数") == 1
                  and any(h["hold_id"] == hold_yi_id and h["状态"] == "待接续"
                          for h in slot_pr.get("holds", [])),
                  [(h["hold_id"], h["状态"]) for h in slot_pr.get("holds", [])])
            check("应撤：乙案卷记录后来撤件理由，首轮原材料/轮次保留",
                  "应撤" in str(yi_pr.get("后来撤件理由"))
                  and len(yi_pr.get("审核轮次") or []) == yi_rounds_0
                  and len(yi_pr.get("原材料") or []) >= 2, yi_pr.get("后来撤件理由"))
            check("应撤：批次任务数=2", len(pr.get("tasks") or []) == 2)
            assert_invariant("应撤结论后")

            # T81 尚未核证完成时再次尝试接续 → 必须被守卫拒绝
            _, guard1 = cli.call("POST", f"/api/withdrawal/slots/{slot['slot_id']}/advance", {},
                                 step="⑤b T81 核证前尝试接续（应被拒）")
            check("应撤：T81 可执行安排未完成时接续被拒", guard1.get("ok") is False
                  and "两份可执行" in guard1.get("message", ""), guard1.get("message"))

            # T81 核证通过
            _, vjia = cli.call("POST", f"/api/withdrawal/arrangements/{arr_jia_id}/verify",
                               {"result": "通过", "reviewer": "现场核证岗·秦核证"},
                               step="⑤c T81/甲分区现场核证通过")
            check("T81 核证登记成功", vjia.get("ok") and vjia.get("arrangement", {}).get("状态") == "已完成"
                  and vjia.get("arrangement", {}).get("核证结果") == "通过", vjia.get("message"))
            check("T81 任务复审结果=通过", (vjia.get("task") or {}).get("复审结果") == "通过")
            check("T81 核证后提示可接续", vjia.get("continuation_available") is True)
            _, comp_vjia = cli.call("GET", "/api/completion?size=200", step="回查甲案卷第二轮")
            jia_v = next(d for d in comp_vjia["items"] if d.get("分区") == "甲分区")
            rounds_j = jia_v.get("审核轮次") or []
            check("甲案卷追加第2轮补证复审通过，第1轮原样保留",
                  len(rounds_j) == 2 and rounds_j[0]["轮次"] == 1 and rounds_j[1]["轮次"] == 2
                  and "补证复审" in rounds_j[1]["类型"] and rounds_j[1]["结论"] == "通过", rounds_j)

            # 接续 T82
            _, adv = cli.call("POST", f"/api/withdrawal/slots/{slot['slot_id']}/advance", {},
                              step="⑤d 时段接续给 T82/乙分区")
            check("接续成功且生成新的可执行安排", adv.get("ok") and adv.get("advanced") is True
                  and (adv.get("new_arrangement") or {}).get("报告编号") == "T82"
                  and (adv.get("new_arrangement") or {}).get("状态") == "可执行", adv.get("message"))
            arr_yi_id = (adv.get("new_arrangement") or {}).get("arrangement_id")
            slot_adv = adv.get("slot") or {}
            exec_now = [a for a in slot_adv.get("arrangements", []) if a["状态"] in ("可执行", "核证中")]
            check("接续后同一时段仍只有 1 份可执行安排且属于 T82",
                  slot_adv.get("可执行安排数") == 1 and len(exec_now) == 1
                  and exec_now[0]["arrangement_id"] == arr_yi_id
                  and exec_now[0]["接续自"] == hold_yi_id,
                  [(a["arrangement_id"], a["状态"]) for a in slot_adv.get("arrangements", [])])
            check("T82 暂留标记已接续并关联安排",
                  any(h["hold_id"] == hold_yi_id and h["状态"] == "已接续"
                      and h.get("转为安排编号") == arr_yi_id for h in slot_adv.get("holds", [])))
            assert_invariant("接续后")

            # T82 核证通过 → 各分区实际复审结果齐备
            _, vyi = cli.call("POST", f"/api/withdrawal/arrangements/{arr_yi_id}/verify",
                              {"result": "通过", "reviewer": "现场核证岗·秦核证"},
                              step="⑤e T82/乙分区现场核证通过")
            check("T82 核证登记成功", vyi.get("ok") and (vyi.get("arrangement") or {}).get("核证结果") == "通过",
                  vyi.get("message"))
            _, comp_vyi = cli.call("GET", "/api/completion?size=200", step="回查乙案卷第二轮")
            yi_v = next(d for d in comp_vyi["items"] if d.get("分区") == "乙分区")
            rounds_y = yi_v.get("审核轮次") or []
            check("乙案卷保留首轮并追加第2轮补证复审通过",
                  len(rounds_y) == 2 and rounds_y[0]["轮次"] == 1
                  and rounds_y[1]["轮次"] == 2 and rounds_y[1]["结论"] == "通过", rounds_y)
            final_state = assert_invariant("应撤收尾")
            final_batch = next(b for b in final_state["batches"] if b["回执编号"] == receipt_no)
            results = {h["报告编号"]: h for h in final_batch.get("办理列表", [])}
            check("最终办理列表：甲/乙均已派证且任务复审通过",
                  set(results) == {"T81", "T82"}
                  and all(t.get("复审结果") == "通过" for t in final_state["tasks"]),
                  [(t["task_id"], t["复审结果"]) for t in final_state["tasks"]])

        else:  # rejected（不应撤）
            check("不应撤：T82 报告仍=已确认且无异常", t82_after.get("status") == "已确认"
                  and t82_after.get("abnormal") is False, t82_after.get("status"))
            b_now = pr.get("batch") or {}
            it82 = next(i for i in b_now["items"] if i["报告编号"] == "T82")
            check("不应撤：T82 逐项处置=撤件不成立", it82["处置状态"] == "撤件不成立"
                  and "不应撤" in str(it82.get("复核结论")), it82["处置状态"])
            hl_numbers = [h["报告编号"] for h in b_now.get("办理列表", [])]
            check("不应撤：办理列表仍只有实际撤件的甲分区", hl_numbers == ["T81"], hl_numbers)
            check("不应撤：只派了甲分区 1 个补证任务", len(pr.get("tasks") or []) == 1
                  and (pr["tasks"][0] if pr.get("tasks") else {}).get("task_id") == "SUP-JIA-R2")
            slot_pr = pr.get("slot") or {}
            hold_now = next(h for h in slot_pr.get("holds", []) if h["hold_id"] == hold_yi_id)
            check("不应撤：T82 暂留已释放", hold_now["状态"] == "已释放" and bool(hold_now.get("释放原因")),
                  hold_now.get("状态"))
            release = slot_pr.get("最近释放") or {}
            check("不应撤：释放时段交给能办的甲分区", release.get("释放承接分区") == "甲分区", release)
            exec_arrs = [a for a in slot_pr.get("arrangements", []) if a["状态"] in ("可执行", "核证中")]
            check("不应撤：时段唯一可执行安排仍是甲分区 ARR-JIA",
                  slot_pr.get("可执行安排数") == 1 and exec_arrs[0]["arrangement_id"] == arr_jia_id,
                  [(a["arrangement_id"], a["状态"]) for a in slot_pr.get("arrangements", [])])
            check("不应撤：乙案卷首轮材料/轮次保留并留复核记录",
                  len(yi_pr.get("审核轮次") or []) == yi_rounds_0
                  and any(e.get("结论") == "不应撤" for e in yi_pr.get("撤件复核记录") or [])
                  and "不应撤" in str(yi_pr.get("后来撤件结论")),
                  {"rounds": yi_pr.get("审核轮次"), "logs": yi_pr.get("撤件复核记录")})
            assert_invariant("不应撤结论后")

            _, adv0 = cli.call("POST", f"/api/withdrawal/slots/{slot['slot_id']}/advance", {},
                               step="⑤b 不应撤后尝试接续")
            st_after_adv = assert_invariant("不应撤 advance 探测后")
            slot_after_adv = st_after_adv["slot"]
            check("不应撤：advance 不产生 T82 安排（被无待接续/前序未完成守卫拦截）",
                  adv0.get("advanced") is not True
                  and [a["报告编号"] for a in slot_after_adv.get("arrangements", [])] == ["T81"]
                  and slot_after_adv.get("可执行安排数") == 1,
                  adv0.get("message"))

            # 重复纸件复验必须被拒绝（结论不可改判）
            _, pr_again = cli.call("POST", "/api/withdrawal/reports/T82/paper-review",
                                   {"conclusion": "应撤", "reviewer": "另一位复核员"},
                                   step="⑤c 试图改判为应撤（应被拒）")
            check("纸件结论签发后不可重复/改判", pr_again.get("ok") is False, pr_again.get("message"))

            # 甲分区核证通过收尾（释放的时段由能办的甲分区完成复审）
            _, vjia = cli.call("POST", f"/api/withdrawal/arrangements/{arr_jia_id}/verify",
                               {"result": "通过", "reviewer": "现场核证岗·秦核证"},
                               step="⑤d T81/甲分区现场核证通过")
            check("T81 核证通过", vjia.get("ok") and (vjia.get("arrangement") or {}).get("核证结果") == "通过",
                  vjia.get("message"))
            _, comp_vjia = cli.call("GET", "/api/completion?size=200", step="回查甲案卷第二轮")
            jia_v = next(d for d in comp_vjia["items"] if d.get("分区") == "甲分区")
            rounds_j = jia_v.get("审核轮次") or []
            check("甲案卷第2轮补证复审通过、第1轮保留",
                  len(rounds_j) == 2 and rounds_j[1]["结论"] == "通过" and rounds_j[0]["轮次"] == 1)
            final_state = assert_invariant("不应撤收尾")
            final_batch = next(b for b in final_state["batches"] if b["回执编号"] == receipt_no)
            check("不应撤最终办理列表仍只有甲分区且其复审通过",
                  [h["报告编号"] for h in final_batch.get("办理列表", [])] == ["T81"]
                  and final_state["tasks"][0]["复审结果"] == "通过",
                  [(t["task_id"], t["复审结果"]) for t in final_state["tasks"]])

        # ---- 6. 重办原批（幂等回查）-----------------------------------
        _, replay = cli.call("POST", "/api/withdrawal/batches",
                             {"report_numbers": ["T81", "T82"], "operator": "质检员·林检"},
                             step="⑥重办原批（同批再次提交）")
        check("重办原批返回 replayed", replay.get("replayed") is True, replay.get("message"))
        rb = replay.get("batch") or {}
        check("重办不换批次/回执", rb.get("批次编号") == batch_no and rb.get("回执编号") == receipt_no)
        st_final = state()
        same_tasks = [t for t in st_final["tasks"] if t["批次编号"] == batch_no]
        replay_tasks = replay.get("tasks") or []
        check("重办不新增补证任务（责任不重发）",
              len(same_tasks) == len(replay_tasks) == (2 if branch == "upheld" else 1),
              [(t["task_id"]) for t in same_tasks])
        check("重办后办理列表与分支终态一致",
              sorted(h["报告编号"] for h in rb.get("办理列表", []))
              == sorted(h["报告编号"] for h in final_batch.get("办理列表", [])))
        check("重办回查次数已累计", int(rb.get("重复回查次数", 0)) >= 2, rb.get("重复回查次数"))

        # 专用处置回执查询接口（竣工移交持有的回执凭证）
        _, rcpt = cli.call("GET", f"/api/withdrawal/receipts/{receipt_no}",
                           step="⑥b 按回执号查询检测撤件处置回执")
        rcpt_doc = rcpt.get("receipt") or {}
        check("回执查询返回同一份可继续处理的处置回执（含两项逐项处置）",
              rcpt.get("ok") is True and rcpt_doc.get("回执编号") == receipt_no
              and rcpt_doc.get("可继续处理") is True
              and len(rcpt_doc.get("逐项处置") or []) == 2,
              rcpt.get("detail") or rcpt_doc.get("回执编号"))

        # ---- 7. 未勾报告 T83 与丙分区照常 ------------------------------
        _, t83_final = cli.call("GET", f"/api/test_report/{reports['T83']['id']}", step="终查 T83")
        _, comp_final = cli.call("GET", "/api/completion?size=200", step="终查竣工移交")
        bing_final = next(d for d in comp_final["items"] if d.get("分区") == "丙分区")
        check("T83 全程仍为已确认、未被撤件", t83_final.get("status") == "已确认"
              and t83_final.get("abnormal") is False, t83_final.get("status"))
        check("丙分区 T83 移交案卷原轮次通过、未被批次改写",
              bing_final.get("status") == "已确认"
              and len(bing_final.get("审核轮次") or []) == 1
              and (bing_final["审核轮次"][0].get("结论") == "通过")
              and not bing_final.get("后来撤件理由"),
              bing_final.get("审核轮次"))
        check("T83 出现在批次未勾选清单",
              any(n["报告编号"] == "T83" for n in rb.get("未勾选报告", [])))

        # 事件轨迹关键节点
        actions = " ".join(e.get("action", "") for e in st_final.get("events", []))
        for keyword in ("批量提交撤件", "补件登记", "提交本批复审排班", "受理回执", "纸件复验", "原批重复提交"):
            check(f"事件轨迹包含「{keyword}」", keyword in actions, actions[:300])

    except Exception as exc:  # 脚本级异常也要落盘并失败
        import traceback as tb
        check("脚本执行未抛异常", False, tb.format_exc()[-1200:])
        summary["fatal"] = repr(exc)
    finally:
        if proc is not None:
            stop_server(proc)

    trace_path = VERIFY_DIR / f"trace-{branch}.json"
    trace_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    passed = sum(1 for c in checks if c["passed"])
    failed = len(checks) - passed
    print(f"\n分支 {branch}（{verdict_cn}）：{passed} 通过 / {failed} 失败；轨迹已写入 {trace_path}")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--branch", choices=["upheld", "rejected", "both"], default="both")
    args = parser.parse_args()
    branches = ["upheld", "rejected"] if args.branch == "both" else [args.branch]
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    all_ok = True
    for branch in branches:
        summary = run_branch(branch)
        if any(not c["passed"] for c in summary["checks"]):
            all_ok = False
    print("\n================ 总结 ================")
    print("全部断言通过" if all_ok else "存在失败断言，见 trace-*.json 与上方 FAIL 行")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
