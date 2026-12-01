# 施工作业日志台

施工员、监理和项目经理协同填报每日作业日志、核对工序验收、追踪材料进场与设备调度。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 作业日志 | `daily_log` | 日志 | 施工日期、施工部位、作业内容 |
| 材料进场 | `material_in` | 材料进场 | 材料名称、规格型号、进场数量 |
| 设备调度 | `equipment` | 设备 | 设备名称、设备型号、调度时间 |
| 工序验收 | `inspection` | 工序验收 | 工序名称、验收日期、验收结果 |
| 安全检查 | `safety` | 安全检查 | 检查日期、检查部位、隐患描述 |
| 班组登记 | `worker` | 班组 | 班组名称、值班日期、出勤人数 |
| 砼浇筑记录 | `concrete` | 砼浇筑 | 浇筑部位、浇筑方量、配合比编号 |
| 钢筋验收 | `rebar` | 钢筋验收 | 验收部位、规格等级、绑扎间距 |
| 模板拆除 | `formwork` | 模板拆除 | 拆除部位、浇筑日期、养护天数 |
| 检测报告 | `test_report` | 检测报告 | 报告编号、检测项目、检测结果 |
| 变更签证 | `change_order` | 变更签证 | 变更内容、变更原因、工程量增减 |
| 气象观测 | `weather_log` | 气象观测 | 观测时间、温度读数、风速等级 |
| 余料退场 | `material_out` | 余料退场 | 材料名称、退场数量、退场原因 |
| 节点计划 | `milestone` | 节点计划 | 节点名称、计划日期、实际日期 |
| 现场影像 | `photo_log` | 现场影像 | 拍摄日期、拍摄部位、影像描述 |
| 分包管理 | `subcontractor` | 分包管理 | 分包单位、承包范围、进场日期 |
| 工器具领用 | `tooling` | 工器具 | 工具名称、规格型号、领用数量 |
| 止水节点 | `water_stop` | 止水节点 | 节点部位、止水材料、施工日期 |
| 整改记录 | `rectify` | 整改记录 | 整改事项、责任班组、整改期限 |
| 竣工移交 | `completion` | 竣工移交 | 移交项目、移交日期、接收单位 |

## 批次撤件与补证复审（T81/T82/T83 场景）

检测报告支持在列表中**多选同批问题报告一次提交批次撤件**，生成给竣工移交继续办理的
「检测撤件处置回执」。领域逻辑在 `backend/app/services/withdrawal.py`，
专用接口前缀 `/api/withdrawal`（先于通用资源路由注册），前端在检测报告页提供
多选与「批次撤件」按钮，并在检测报告、竣工移交两页挂载
`frontend/src/components/WithdrawalPanel.vue` 排班/回执控制台。

场景种子：T81（甲分区，错页已核定→当场撤件生效，替代原件已交齐）、
T82（乙分区，原纸件在途→待复核员纸件复验，现有送审仍有效）、
T83（丙分区，不勾选、照常使用）；本班唯一现场核证时段 `HD-SLOT-01`。

关键规则：

- 批量提交返回逐项处置回执；重复提交同一报告集合只回查已有处置，不重发补证责任。
- 排班时齐件的 T81 先落位为「待确认」复审安排，竣工移交凭回执确认后成为唯一
  **可执行安排**；T82 只登记**时段暂留**（非可执行、无核证结果、不提前撤件）。
- T82 纸件复验「应撤」→ T82 生效并向乙分区派第 2 轮补证；T81 核证完成后时段
  **串行接续**给 T82；复验「不应撤」→ T82 保持有效、不派补证，暂留**释放给能办的分区**。
- 同一时段任何时候至多一份可执行复审安排（服务端事务内不变量校验 + 接续守卫）。
- 竣工移交只对「实际撤件且引用过该版报告」的分区派补证并同步本批办理列表；
  已办移交的原材料、审核轮次与后来撤件理由全程留痕。

接口：`GET /api/withdrawal/state`、`GET /api/withdrawal/receipts/{回执号}`、
`POST /api/withdrawal/batches`、
`POST /api/withdrawal/supplements/{编号}/submit`、`POST /api/withdrawal/schedules`、
`POST /api/withdrawal/completion/applications`、
`POST /api/withdrawal/reports/{编号}/paper-review`、
`POST /api/withdrawal/arrangements/{id}/verify`、
`POST /api/withdrawal/slots/{id}/advance`。

端到端验收（两条纸件分支各起全新服务与数据库，140 项断言全部通过）：

```bash
python3 /workspace/verify/run_scenario.py --branch both
# 报告与轨迹：/workspace/verify/VERIFICATION_REPORT.md、trace-upheld.json、trace-rejected.json
```

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
