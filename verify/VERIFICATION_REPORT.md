# 批次撤件功能 · 场景验收报告（T81 / T82 / T83）

日期：2026-12-01　对象：施工作业日志台（FastAPI + Vue 3）
验收方式：`verify/run_scenario.py` 对**两条纸件复验分支**各启动一个全新后端进程与全新 SQLite 库，
按题面规定顺序驱动真实 HTTP 接口并逐项断言。最终结果：

| 分支 | 纸件复验结论 | 断言数 | 结果 | 轨迹 |
| --- | --- | --- | --- | --- |
| `upheld` | T82「应撤」（撤件成立，时段接续） | 72 | **全部通过** | `trace-upheld.json` |
| `rejected` | T82「不应撤」（撤件驳回，时段释放） | 68 | **全部通过** | `trace-rejected.json` |

合计 **140 项断言、0 失败**，脚本退出码 0；完整请求/响应轨迹见两份 `trace-*.json`，
逐条 PASS 输出见 `run_output.txt`。

复现：

```bash
python3 /workspace/verify/run_scenario.py --branch both     # 两条分支
python3 /workspace/verify/run_scenario.py --branch upheld   # 仅应撤分支
python3 /workspace/verify/run_scenario.py --branch rejected # 仅不应撤分支
```

脚本仅用 Python 标准库；后端使用仓库自带 `/workspace/backend/.venv`，
每分支使用独立库 `verify/runtime/<branch>/workbench.sqlite3` 与随机端口，互不污染。

---

## 1. 交付内容

### 后端

| 文件 | 说明 |
| --- | --- |
| `backend/app/seed.py` | 新增场景种子：检测报告 **T81/T82/T83**（id 4/5/6，含分区、报告版本 V1、核定/纸件状态）；竣工移交分区案卷 **甲分区 COMP-JIA-01 / 乙分区 COMP-YI-01 / 丙分区 COMP-BING-01**（含原材料、第 1 轮审核、引用报告版本）；新流程集合 `withdrawal_flow`（本班唯一现场核证时段 `HD-SLOT-01`，14:00–15:00） |
| `backend/app/services/withdrawal.py` | 批次撤件领域服务（约 1190 行）：批次/回执、逐项处置、补件、排班落位、竣工受理派证、纸件两分支复验、核证登记、单时段接续/释放、幂等回查、事件轨迹、不变量校验，并把报告状态与分区案卷同步回 `test_report` / `completion` 通用集合 |
| `backend/app/routers/withdrawal.py` | 12 个 `/api/withdrawal/...` 路由（含专用回执查询） |
| `backend/app/routers/__init__.py` | 新路由**先于**通用资源路由注册，避免 `/api/{module}/{entry_id}` 动态路由抢占 |

### 前端

| 文件 | 说明 |
| --- | --- |
| `frontend/src/api/withdrawal.ts` | 批次撤件工作流 API 封装与类型 |
| `frontend/src/components/WithdrawalPanel.vue` | 「批次撤件·处置回执与复审排班」控制台：①–⑨ 操作按钮、时段安排/暂留、回执逐项处置、本批办理列表、补证任务轮次与结果、办理轨迹、不变量指示灯 |
| `frontend/src/views/WorkbenchView.vue` | 检测报告列表新增**多选复选框 + 全选 +「批次撤件（已选 N 条）」**按钮（`data-testid="batch-withdraw-submit"`、`batch-check-<id>`、`batch-select-all`）；检测报告与竣工移交页挂载 `WithdrawalPanel`，操作后自动刷新列表与面板 |

`npm run typecheck`（vue-tsc）与 `npm run build`（vue-tsc + vite）均通过；
Vite dev（5173）经代理访问 `/api/withdrawal/state` 正常，两个 SFC 经 dev 转换均 200。

---

## 2. 领域规则与状态机

- **批次回执**：一次勾选多条报告提交，生成 `CJHC-20261201-001` 检测撤件处置回执与批次 `B20261201-001`，
  逐项给出处置状态；回执 `可继续处理=true`，供竣工移交受理。
- **T81（甲分区）**：错页已核定（种子 `撤件当场生效=true`）→ 提交批次瞬间
  报告 `status=已撤回 / abnormal=true`，逐项 `撤件生效`，当场生效。
- **T82（乙分区）**：原纸件在途 → 逐项 `待纸件复核`；在复核员签发结论前
  **报告保持 `已确认`、不标记异常、不撤回**（乙分区现有送审继续有效）。
- **T83（丙分区）**：不勾选；全程 `已确认`，丙分区案卷第 1 轮「通过」原样保留。
- **唯一时段 `HD-SLOT-01`** 上区分两类记录：
  - **复审安排 `arrangements`**：状态 `待确认 → 可执行 → 核证中 → 已完成/核证不通过`；
    只有 `可执行/核证中` 计入「可执行安排数」。
  - **暂留 `holds`**：状态 `暂留中 → 待接续 → 已接续`，或 `暂留中 → 已释放`；
    **暂留不是可执行安排、没有核证结果，也不触发提前撤件**。
- **不变量**：任何时刻同一时段 `可执行安排数 ≤ 1`；所有写路径在事务内复核，
  违规返回 `ok:false` / HTTP 409。
- **派证规则**：竣工移交凭回执受理时，只对「逐项已 `撤件生效` **且** 分区案卷引用
  `报告编号@版本`（T81@V1）」的分区创建第 2 轮补证任务并写入本批办理列表；
  T82 当时未生效 → 仅出现在 `未派证说明` 与时段暂留中。
- **留痕**：已办移交案卷的 `原材料` 与 `审核轮次`（第 1 轮）全程不被覆盖，
  仅追加 `后来撤件理由` / `撤件复核记录`，核证后追加第 2 轮补证复审结论。
- **幂等**：同一报告集合（顺序无关）重复提交返回同一批次/回执与当前逐项处置，
  只累加「重复回查次数」与事件，**不新建批次、不新增补证任务、不重发分区责任**；
  排班提交、竣工受理、纸件结论同样幂等/不可改判。

---

## 3. 规定动作执行顺序与实测结果

两条分支都严格按题面顺序执行了前 4 步与收尾重办（下列编号对应脚本步骤与面板按钮）：

1. **批量提交 T81、T82（T83 不选）**
   `POST /api/withdrawal/batches {"report_numbers":["T81","T82"]}`
   → 回执 `CJHC-20261201-001`；T81=`撤件生效`（T81 报告随即 `已撤回`），
   T82=`待纸件复核`（T82 仍 `已确认`）；未勾选清单含 T83。
   乱序重复提交 `["T82","T81"]` → `replayed=true`，批次列表仍只有 1 个批次。
2. **给 T81 补件**
   `POST /api/withdrawal/supplements/T81/submit`（替代原件正确页码版全套）
   → T81 项 `补件状态=替代原件已交齐`；甲案卷 `补证件齐=true`，
   `原材料` 与第 1 轮审核与补件前逐字一致。
3. **T82 纸件未到、时段未开始时办理本批排班**
   `POST /api/withdrawal/schedules`（档案员）
   → 排班 `PB-20261201-001`，`提交时是否指定时段归属=false`（没有指定时段给谁）；
   按规则落位：`ARR-JIA-01`（T81/甲）状态 `待确认`（尚不可执行，可执行数=0），
   `HOLD-YI-01`（T82/乙）`暂留中`，性质明确为非可执行暂留。重复排班回查同一排班。
4. **从竣工移交申请确认这一时段**
   `POST /api/withdrawal/completion/applications`（凭回执号）
   → 受理 `SL-20261201-001`；`ARR-JIA-01` 转 `可执行`（确认方=竣工移交岗·沈移交），
   时段可执行安排数=1；本批办理列表仅 `T81/甲分区 → SUP-JIA-R2（第2轮）→ ARR-JIA-01`；
   T82 列入未派证说明；甲案卷追加 `后来撤件理由`，原材料/首轮轮次不变。
   重复受理 `replayed=true`，任务仍只有 1 个。
   此时调用接续接口被守卫拒绝（T81 安排仍可执行）：
   `ok:false「已有可执行复审安排 ARR-JIA-01…同一时段不能发出两份可执行复审安排」`。

### 分支 A：T82 纸件复验 = 应撤（`trace-upheld.json`，72/72）

5. `POST /api/withdrawal/reports/T82/paper-review {"conclusion":"应撤"}`（复核员·高复核）
   → T82 报告 `已撤回/abnormal=true`；T82 项 `撤件生效`；
   乙分区 **此时才** 派 `SUP-YI-R2` 并同步进办理列表（甲+乙两个实际派定分区）；
   `HOLD-YI-01` 转 `待接续`；时段可执行安排仍只有 `ARR-JIA-01` 一份。
   再次尝试 `advance` 被同一不变量守卫拒绝。
6. `POST /api/withdrawal/arrangements/ARR-JIA-01/verify {result:"通过"}`
   → 甲分区现场核证通过，`ARR-JIA-01=已完成`，`SUP-JIA-R2=复审通过·已完成`；
   甲案卷追加第 2 轮「补证复审 通过」，第 1 轮原样保留；返回 `continuation_available=true`。
7. `POST /api/withdrawal/slots/HD-SLOT-01/advance`
   → 暂留 `HOLD-YI-01` **接续**为新可执行安排 `ARR-YI-02`（`接续自=HOLD-YI-01`）；
   接续瞬间可执行安排数仍为 1 且属于 T82；办理列表 T82 行回填安排编号。
8. `POST /api/withdrawal/arrangements/ARR-YI-02/verify {result:"通过"}`
   → 乙分区核证通过，`SUP-YI-R2=复审通过·已完成`；乙案卷保留第 1 轮并追加第 2 轮通过；
   时段状态收尾为 `已完成`。
9. **重办原批** `POST /api/withdrawal/batches {"report_numbers":["T81","T82"]}`
   → `replayed=true`，同一批次/回执，回查次数累计为 2；任务仍为 `SUP-JIA-R2`、`SUP-YI-R2`
   两个（**未重发任何补证责任**），办理列表与终态一致。
10. **未勾报告与各分区实际复审结果**：T83 仍 `已确认`；丙分区案卷仍为第 1 轮通过、无撤件理由；
    最终办理列表甲、乙均为第 2 轮补证复审 **通过**。

终态快照：

```text
回执 CJHC-20261201-001：本批报告全部撤件生效（T81 当场生效；T82 纸件复核应撤）
安排：ARR-JIA-01 T81 已完成 通过；ARR-YI-02 T82 已完成 通过（接续自 HOLD-YI-01）
暂留：HOLD-YI-01 T82 已接续 → ARR-YI-02
任务：SUP-JIA-R2 甲 复审通过；SUP-YI-R2 乙 复审通过
不变量：slot_executable_arrangements=0（收尾），全程 ≤1，satisfied=true
```

### 分支 B：T82 纸件复验 = 不应撤（`trace-rejected.json`，68/68）

5. `paper-review {"conclusion":"不应撤"}`
   → **T82 报告保持 `已确认`、`abnormal=false`**；T82 项 `撤件不成立`；
   **不创建乙分区补证任务**，办理列表仍只有 `T81/甲 → SUP-JIA-R2`；
   `HOLD-YI-01` 转 `已释放`，`slot.最近释放.释放承接分区=甲分区`
   （释放的时段容量回流排班池，交给替代原件齐件、持有本时段唯一安排的能办分区）；
   乙案卷保留首轮材料/轮次，写入 `撤件复核记录(不应撤)` 与 `后来撤件结论`。
   随后 `advance` 不会产生 T82 安排（被「前序安排仍可执行 / 无待接续」拦截），
   时段安排仍只有 `ARR-JIA-01`。
   再次对 T82 签发「应撤」试图改判 → `ok:false`（结论签发后不可重复/改判）。
6. 登记 `ARR-JIA-01` 核证通过 → 甲案卷第 2 轮通过，时段收尾 `已完成`。
7. **重办原批** → `replayed=true`，任务仍只有 `SUP-JIA-R2` 一个，办理列表仍只有甲分区；
   T82 始终未被撤回；T83/丙分区照常。

终态快照：

```text
回执 CJHC-20261201-001：已办结：T81 撤件生效；T82 纸件复验不应撤（撤件驳回，原报告照常有效）
安排：ARR-JIA-01 T81 已完成 通过（无 T82 安排）
暂留：HOLD-YI-01 T82 已释放；最近释放承接分区=甲分区
任务：仅 SUP-JIA-R2 甲 复审通过（无 SUP-YI-R2）
不变量：satisfied=true
```

---

## 4. 接口清单（前缀 `/api/withdrawal`）

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/state` | 流程完整快照（时段/安排/暂留、批次回执、任务、事件、T 报告与分区案卷、不变量） |
| GET | `/batches`、`/batches/{ref}` | 批次列表 / 按批次号或回执号查批次与逐项处置 |
| GET | `/receipts/{ref}` | 竣工移交持有的「检测撤件处置回执」凭证（按回执号/批次号查询，含逐项处置与办理状态） |
| POST | `/batches` | 多选报告批量提交（`report_ids` / `report_numbers` / `reports`）；同集合重复提交幂等回查 |
| POST | `/supplements/{report_number}/submit` | 登记分区替代原件补件（T81 补件） |
| POST | `/schedules` | 档案员提交一次本批复审排班（可带 `receipt_no`） |
| POST | `/completion/applications` | 竣工移交凭回执受理补证复审、确认时段、同步实际派定分区 |
| POST | `/reports/{report_number}/paper-review` | 复核员纸件复验签发 `应撤` / `不应撤` |
| POST | `/arrangements/{arrangement_id}/verify` | 登记现场核证结果（通过/不通过）并追加案卷审核轮次 |
| POST | `/slots/{slot_id}/advance`、`/slots/advance` | 前序完成后把待接续暂留串行提升为可执行安排（双安排守卫） |

通用接口保持不变：`GET /api/test_report`、`GET /api/completion`、
`GET /api/{module}/{id}` 等仍可读到同步后的报告/案卷状态；原有 20 个模块与前端工作台不受影响。

## 5. 前端操作路径

- 检测报告页（`/test_report`）：表格首列出现复选框，可多选 T81、T82
  （T83 不勾），点页头「批次撤件（已选 N 条）」即提交；下方
  「批次撤件 · 检测撤件处置回执与复审排班」面板可用 ①–⑨ 按钮完整演练，
  并实时展示回执逐项状态、时段安排/暂留、办理列表与轨迹。
- 竣工移交页（`/completion`）：同一面板提供「④ 竣工移交受理回执·确认时段」
  与办理列表、各分区复审轮次/结果查看。
- 已通过 `npm run typecheck` 与 `npm run build`；dev 代理联调通过。

## 6. 结论

题面要求的能力与时序全部落地并经自动化场景验证：

- ✅ 同一批问题报告支持多选批量撤件，产出竣工移交可继续处理的处置回执；
- ✅ T81 错页核定当场生效；T82 待原纸件复核、不提前撤件；T83 不选且照常使用；
- ✅ 唯一现场核证时段：齐件的 T81 先用（可执行安排经竣工确认），T82 仅非可执行暂留；
- ✅ 应撤分支：T82 生效并派乙分区补证，T81 核证后时段**串行接续**，两分区均复审通过；
- ✅ 不应撤分支：T82 保持有效、不派补证，暂留**释放给能办的甲分区**；
- ✅ 同一时段任何时刻至多一份可执行安排（守卫与不变量断言覆盖提交/确认/结论/接续各时点）；
- ✅ 竣工移交只对实际撤件且引用该版报告的分区派补证，并同步本批办理列表；
  已办移交的原材料、审核轮次、后来撤件理由完整保留；
- ✅ 原批重复提交只回查逐项处置，不重发旧分区补证责任。
