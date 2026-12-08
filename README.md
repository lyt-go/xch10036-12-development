# 桥梁健康监测智能分析系统

桥梁工程师、检测技师和结构分析师共同监测桥梁健康状态，采集传感器数据，AI模型分析结构损伤趋势后按规范生成评估报告。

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
| 桥梁档案 | `bridge_register` | 桥梁档案 | 桥梁编号、桥梁名称、结构类型 |
| 传感器部署 | `sensor_deploy` | 传感器档案 | 传感器编号、传感器类型、安装位置 |
| 应变数据 | `strain_data` | 应变记录 | 记录编号、传感器编号、应变值 |
| 振动数据 | `vibration_data` | 振动记录 | 记录编号、传感器编号、振动频率 |
| 位移监测 | `displacement_data` | 位移记录 | 记录编号、传感器编号、水平位移 |
| 巡检任务 | `inspection_task` | 巡检任务 | 任务编号、对应桥梁、巡检类型 |
| 病害记录 | `defect_record` | 病害记录 | 病害编号、对应桥梁、病害类型 |
| 维修方案 | `repair_plan` | 维修方案 | 方案编号、对应病害、维修工艺 |
| 荷载试验 | `load_test` | 试验记录 | 试验编号、对应桥梁、试验类型 |
| 腐蚀监测 | `corrosion_monitor` | 腐蚀记录 | 记录编号、对应桥梁、检测部位 |
| 索力监测 | `cable_force` | 索力记录 | 记录编号、对应桥梁、拉索编号 |
| 温度监测 | `temperature_monitor` | 温度记录 | 记录编号、对应桥梁、测点位置 |
| 预应力监测 | `tendon_monitor` | 预应力记录 | 记录编号、对应桥梁、钢束编号 |
| 损伤预测 | `damage_predict` | 预测结果 | 预测编号、对应桥梁、预测模型 |
| 支座监测 | `bearing_monitor` | 支座记录 | 记录编号、对应桥梁、支座编号 |
| 风振监测 | `wind_monitor` | 风振记录 | 记录编号、对应桥梁、风速值 |
| 伸缩缝监测 | `expansion_joint` | 伸缩缝记录 | 记录编号、对应桥梁、缝编号 |
| 裂缝监测 | `crack_monitor` | 裂缝记录 | 记录编号、对应桥梁、裂缝位置 |
| AI模型配置 | `ai_model_config` | 模型配置 | 模型编号、模型名称、预测目标 |
| 报告生成 | `report_generate` | 评估报告 | 报告编号、对应桥梁、报告类型 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 管养权移交与在途发布授权

评估报告在发布可能横跨管养权移交（原单位已受理未返回、接收单位完成交接）。
该能力由独立子系统承载，领域逻辑在 `backend/app/services/handover.py`
（`HandoverService` / 单例 `handover_service`，`app/services/transfer.py` 提供
`TransferService` 别名），路由在 `backend/app/routers/handover.py`
（`/api/handover`，并自动暴露 `/api/transfer` 别名），前端页面为
`frontend/src/views/HandoverView.vue`（导航「管养权移交」，路由 `/handover`）。

核心规则：

- **移交记录按桥梁定范围**：登记 `A → B` 时必须指定一座或多座桥梁，授权调整
  只作用于这些桥梁；其他桥梁的归档待办与资格链不变。
- **两类资格分别查证**：`publish`（发布资格）与 `archive`（归档资格）各有独立
  凭据行与 `GET /api/handover/verify?unit=&bridge=`（可带 `capability`）结论；
  移交后接收方两项凭据置「有效」，移交方置「已失效」。
- **发布者台账只增不改**：报告 `审核发布` 时把确认发布主体写入
  `ho_report_publishers`；种子中已发布的 REPO-001 启动时补登历史发布者
  （广东省管养局 / 张丰龙，来源 `seed_history`），移交后仍可通过
  `GET /api/handover/reports/{id}/authority` 与 `/publishers` 查回。
- **归档待办可查到当前办结单位**：报告状态为「已发布」即进入归档待办，
  `GET /api/handover/archive-todos` 每条附带 `current_archive_unit`、
  `closable_by`、`pending_confirmations` 与冲突数；
  `POST /api/handover/reports/{id}/archive` 校验调用单位的归档资格，
  非当前有权单位会被拒绝并提示当前可办结单位。
- **在途冲突登记**：登记移交时若指定桥梁上存在「已受理」的发布申请，
  自动生成 `ho_conflicts` 冲突记录（同一份报告上原单位在途办理与接收方交接），
  报告授权视图给出「还需要谁确认」，原审核返回或人工可解决冲突。
- **发布申请幂等、回执唯一**：`POST /api/handover/publish-requests` 携带
  `idempotency_key`（或按报告+单位归并在途申请）；首次受理固化
  办理去向 `route_to` 并签发唯一 `receipt_no`。断线后用同一键重试或调用
  `POST /api/handover/publish-requests/{id}/retry`，只返回原申请、原去向、
  原回执并累加重试次数，绝不新建申请或第二份回执；
  `POST .../{id}/return` 登记原审核结果返回（必要时把报告推进到「已发布」）。

完整场景验收见 `backend/tests/test_handover_transfer.py`
（A 发出发布后断线 → 登记移交 B → B 查归档待办与待确认项 → A 重试查回原
去向/回执 → 其他桥梁待办不受影响 → 审核返回后 B 办结归档），运行：

```bash
cd backend
.venv/bin/python -m pytest tests/test_handover_transfer.py -q
```

无 `httpx` 时其中的 HTTP 用例自动跳过，服务层场景全部直接运行。
