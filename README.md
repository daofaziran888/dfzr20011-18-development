# 水域生态巡护记录

巡护员、监测员和河长在移动端中记录水域生态巡护路线、水质采样与岸线变化，支持离线工作、断网回传和现场照片归档。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台（整改督办内嵌换班复核面板）
│   ├── src/views/MobilePackView.vue     移动查验包：出具/下载/离线阅读/迟到补交
│   ├── src/components/ShiftReviewPanel.vue  整改督办换班复核面板
│   ├── src/data/modules.ts              业务模块配置（含办理回执、查验待办）
│   ├── src/api/              统一请求封装与 mobile-pack.ts
│   ├── src/utils/mobile-pack-cache.ts   查验包离线缓存与清单哈希校验
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/routers/mobile_pack.py  移动查验包出具/下载/补交/换班复核
│   ├── app/services/<key>.py    每个模块独立领域逻辑（mobile_pack.py 为查验包核心）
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
| 巡护路线 | `patrol_route` | 路线 | 路线名称、起止点位、巡护频次 |
| 水质采样 | `water_sample` | 采样记录 | 采样点、pH值、溶解氧 |
| 岸线变化 | `bankline` | 岸线记录 | 观测点位、变化类型、变化幅度 |
| 物种观察 | `species` | 物种记录 | 物种名称、个体数量、观察生境 |
| 气象观测 | `weather` | 气象记录 | 观测时间、气温、风速 |
| 现场影像 | `photo` | 影像记录 | 拍摄位置、拍摄时间、图片描述 |
| 污染事件 | `pollution` | 事件记录 | 事件描述、发现位置、污染类型 |
| 监测设备 | `device` | 设备 | 设备编号、设备类型、安装位置 |
| 离线同步 | `offline_sync` | 同步队列 | 同步类型、数据条数、创建时间 |
| 任务派发 | `dispatch` | 任务单 | 任务内容、指派人员、执行时段 |
| 月度简报 | `report` | 简报 | 简报周期、覆盖河段、异常项数 |
| 整改督办 | `rectify` | 整改单 | 整改事项、责任单位、整改期限 |
| 季度评估 | `season_report` | 评估报告 | 评估指标、数据来源、评分结果 |
| 本底调查 | `baseline` | 调查记录 | 调查区域、调查方法、调查人员 |
| 预警阈值 | `warning` | 阈值配置 | 监测指标、预警上限、预警下限 |
| 巡护船艇 | `vehicle` | 船艇记录 | 船艇编号、船艇类型、巡航里程 |
| 协调会议 | `meeting` | 会议记录 | 会议主题、参会单位、决议事项 |
| 界桩标识 | `marker` | 界桩 | 界桩编号、经纬度、设置日期 |
| 办理回执 | `case_receipt` | 办理回执 | 回执编号、案件编号、整改单编号、签收人、出具时间 |
| 查验待办 | `inspection_todo` | 查验待办 | 待办类型（换班复核/补验）、案件编号、查验包编号、责任人 |

## 移动查验包（移动端证据导出与换班复核）

手机端此前无法为**已签收污染案件**导出证据文件。新增「移动查验」页（前端路由
`/mobile-pack`，导航「移动查验」）与后端 `app/services/mobile_pack.py`、
`app/routers/mobile_pack.py`，支撑现场换班时把成套材料发给接手人在河岸查验。

核心约定：

- **成套归集、按案件ID权威关联**：查验包只收录目标案件关联的整改单（`rectify`）、
  办理回执（`case_receipt`）和已核证据照片（`photo`）。关联以 `cross_refs`
  （`photo_of_pollution` / `auto_rectify` / `case_receipt` / `rectify_evidence` 等）
  为准，编号文本仅作兜底；**号码相同的另案图**（如种子中 `PHOT-0008` 与案件
  id=5 同号 `POLL-0005` 但权威关联案件 id=6）一律排除并在清单 `excluded_materials`
  留痕。
- **出具即冻结**：`POST /api/mobile-pack/cases/{case_ref}/build` 生成
  `package_id`（`MIP-<案件号>-<时间戳>-<随机>`）与 `manifest`（每份材料含
  SHA-256，清单整体哈希 `manifest_sha256`），台账行保存在 `mobile_pack` 模块。
  之后迟到补交的照片只写 `photo` 并生成「补验」待办，**不修改**已交付清单；
  前端把清单缓存到 localStorage 并用 WebCrypto 复核哈希。
- **单个完整文件、无网可开**：`GET /api/mobile-pack/packages/{id}/download`
  返回 ZIP（`manifest.json`、自包含 `查验包说明.html`（内联样式与证据 SVG，
  无外部资源）、`documents/` 单据 JSON+HTML、`evidence/` 照片 SVG+元数据、
  `checksums.sha256`、`README.txt`）；`?format=json` 导出单份清单 JSON。
  下载支持 `?delay_ms=` 放大下载窗口，便于演练「补交请求到达时文件还在下载」。
- **迟到证据与换班复核路由**：
  - `POST /api/mobile-pack/cases/{case_ref}/late-photos` 登记下载期间迟到的
    整改后照片（`sync_state=pending` 表示仍未同步），并生成补验待办；
  - `POST /api/mobile-pack/shift-review`（整改督办页内嵌的换班复核面板也调用它，
    另有别名 `POST /api/rectify/{rectify_id}/shift-review`）消费查验包：
    证据仍「待同步」→ `decision=waiting_sync`、`routing.action=wait`（应等待）；
    已到达但待核 → `decision=routed_supplement`、`routing.action=supplement_todo`
    并返回补验待办编号（走 `/inspection_todo` 另一条待办）；全部已核 →
    `review_passed`。响应始终给出 `adopted_case_id` / `adopted_case_no`
    （实际采用的案件编号，同号多案时以出具时锁定的案件ID为准）与
    `pending_materials`（哪份材料仍待核）。
  - `POST /api/mobile-pack/todos/{todo_ref}/verify` 或查验待办页的
    「完成补验」动作把迟到照片置为已核；再次提交复核即通过，原包清单不变。
- 路径别名：`/api/mobile_pack/...`、`/api/inspection-pack/...`、
  `/api/evidence-pack/...`、`/api/mobile-inspection/...` 与主路径等价；
  服务兼容模块 `app/services/inspection_pack.py`、`app/services/evidence_pack.py`。

种子数据内置完整演示链路：污染案件 `POLL-0005`（id=5，签收人王河长，
淮河入河口南岸）→ 整改单 `RECT-0005` → 办理回执 `RECV-0002` → 已核照片
`PHOT-0006/0007`；同号码另案 `POLL-0005`（id=6）及其照片 `PHOT-0008` 用于
验证排除规则。场景测试见 `backend/tests/test_mobile_pack.py`（含真实 uvicorn
HTTP 端到端用例）。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
