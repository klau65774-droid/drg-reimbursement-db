# drg-reimbursement-db

[English README](README.md) | **中文文档** | [API 契约](docs/API_CONTRACT.md) | [使用指南](docs/USAGE_GUIDE.md) | [数据集说明](datasets/README.md)

**drg-reimbursement-db** 基于开源项目 [yubin-park/drgpy](https://github.com/yubin-park/drgpy)（Apache-2.0，锁定未修改基线提交 `e70d7a0388ec55b6de40cdebe46f9d9d15361d70`）进行工程级升级，构建了一套 **100% 本地 CPU 运行、零付费大模型依赖的医保 MS-DRG 分组加速引擎、SQLite WAL 报销基准数据库与 CC/MCC 高靠编码合规审计工作台**。

---

## 系统架构

```mermaid
flowchart LR
    UI["React + Vite 工作台<br/>(Apple 级动效与明暗主题)"] -->|/api/v1/*| API["FastAPI 服务<br/>(extra=forbid + 流式 413 限制)"]
    API --> FAST["FastDRGEngine<br/>(共享编译索引 + 有界 LRU 缓存)"]
    API --> BASE["Upstream drgpy<br/>(未修改上游基线逐条校验)"]
    API --> AUDIT["UpcodingAuditor<br/>(留一法 CC/MCC + POA N/U + Safe-Harbor 脱敏)"]
    FAST --> DB["SQLite WAL 数据库<br/>(住院病例 / CMS 基准 / 合规告警)"]
    AUDIT --> DB
```

### 核心升级特性
1. **缓存加速、与上游逐位一致的 MS-DRG 分组引擎 (`backend/drg_studio/fast_drg.py`)**：
   - 消除上游每次实例化重复解压 `.json.xz`、运行时 `split("|")` 与遍历 24 个非激活 MDC 函数的性能瓶颈，采用进程级共享不可变 `CompiledDRGIndex`（覆盖 `v36`–`v43.1`）、预分区 PDX/SDX/多手术/ORPCS 规则表、增量严重度排除收敛及线程安全有界 LRU 缓存。
   - 提供 `python -O` 安全的显式校验异常 `DRGValidationError` 与严格的 ICD-10-CM/PCS 编码规范化（去空格、转大写、去小数点），在全部上游 `test_mdc*` 与 `test_gold_cases` 用例中保持 **100% MS-DRG / MDC 一致性**。
2. **SQLite WAL 住院报销与 CMS 基准数据库 (`backend/drg_studio/database.py`)**：
   - 完整 ACID 关系表结构（`inpatient_cases`、`case_diagnoses`、`case_procedures`、`drg_assignments`、`cms_drg_benchmarks`、`upcoding_alerts`），支持并发读写与幂等增量导入。
   - 自动计算人群 **CMI（病例组合指数）**、MDC 分布、外科/内科占比，以及与 **CMS 官方 MS-DRG 地域/全国报销基准** 的费用偏差与超支识别。
3. **CC/MCC 高靠编码反事实敏感性与合规审计 (`backend/drg_studio/audit.py`)**：
   - 对每例住院病案的次要诊断执行留一法（Leave-One-Out）反事实重分组，精确定位触发 MCC/CC 提档的编码及权重/金额增量，核查 CMS 院内获得性病症（HAC）`POA=N`/`U` 排除规则，并执行 PHI 模式脱敏。
4. **全栈交互式审计工作台 (`frontend/`)**：
   - 包含 `MS-DRG Grouper`、`Upcoding Audit`、`Cohort CMI`、`CMS Benchmarks` 四个键盘无障碍视图，支持零闪烁 `light-dark()` 主题切换、折叠区 `inert` 隔离与 `1440 / 768 / 375` 响应式布局。

---

## 三层外部盲测实测结果（`docs/test_metrics.json`）

在本地 Windows CPU 上对外部密封公开数据集（**MIMIC-IV Clinical Database Demo v2.2** ODbL v1.0 与 **CMS Medicare Inpatient Hospitals by Geography and Service** Public Domain）完成独立单轮验证（`generated_at_utc: 2026-11-28T07:40:22Z`，`overall_pass: true`、`all_gates_passed: true`）：

### Tier 1 — MS-DRG `v43.1` 一致性与吞吐（MIMIC-IV Demo 123 例 ICD-10 住院病案）
| 评测指标 | 未修改 `drgpy` 基线 | `FastDRGEngine` | 对比结论 |
| :--- | :---: | :---: | :--- |
| **MS-DRG 分组一致率** | `123 / 123` | `123 / 123` | **`100.0%` 逐例一致** |
| **冷复用初始化 + 首条分组** | `231.285 ms` | `0.201 ms` | **`1,150.67x` 加速** |
| **无缓存 123 例批处理** *(含严格编码校验)* | `7.607 ms` (`p50 0.0534`) | `7.802 ms` (`p50 0.0569`) | `0.98x` (`p95 0.1282 ms`) |
| **5 轮缓存队列重放** (`492` 命中 / `123` 未命中) | `26.042 ms` | `8.877 ms` | **`2.93x` 加速** |
| **医院原始 `HCFA` DRG 对照** (`99` 例可比病案) | — | `80` 精确一致 / `86` 同 MDC | `80.81%` 精确匹配，`86.87%` 同 MDC |

### Tier 2 — CMS 基准库入库与 SQLite WAL 队列分析
| 评测项目 | 实测结果 |
| :--- | :--- |
| **CMS `cms_inpatient_drg_geo.csv` 入库** | **`26,571` 行**（`767` 条全国与 `25,804` 条州级记录）耗时 **`294.165 ms`**（库内共 `26,572` 行，全国出院数加权均值 `$18,728.28`） |
| **MIMIC-IV SQLite WAL 队列入库** | **`123` 例住院病案**入库并审计耗时 **`445.855 ms`** |
| **队列 CMI 与术式分布** | **CMI `3.3043`**，外科占比 **`29.27%`**，覆盖 **`10`** 个 MDC |
| **CMS 报销超支检测** | 识别 **`18` 例超支（`14.63%`）**，累计偏差 **`$69,046.09`** |

### Tier 3 — 合规审计、Safe-Harbor 脱敏与安全护栏
| 检查项 | 实测结果 |
| :--- | :--- |
| **CC/MCC 反事实提档驱动病例** | 在 MIMIC-IV Demo 中定位 **`25`** 例由次要诊断驱动提档的住院病案 |
| **HAC `POA=N`/`U` 排除阻断** | **通过**（`poa_hac_guard_passed: true`） |
| **`python -O` 显式校验防绕过** | **通过**（`python_o_validation_safe: true`） |
| **Safe-Harbor PHI 脱敏** (`15` 条合成 PHI vs `15` 条良性诱饵) | **召回率 `100.0%`**，**诱饵误报率 `0.0%`** |
| **SQLite WAL 并发幂等 & FastAPI 边界防护** | **通过**（`sqlite_wal_concurrent_idempotent: true`、`413`/`422` 严格拦截） |

---

CMS v43.1 生效期为 2026 年 4 月 1 日至 9 月 30 日。地理支付数据提供历史观察支付额。界面中的参考权重来自观察支付额换算或演示数据，队列 CMI 为病例入库参考权重的平均值。正式 RW、几何平均住院日与算术平均住院日见 IPPS Table 5。[CMS 分组版本](https://www.cms.gov/medicare/payment/prospective-payment-systems/acute-inpatient-pps/ms-drg-classifications-and-software)、[FY 2026 IPPS Table 5](https://www.cms.gov/medicare/payment/prospective-payment-systems/acute-inpatient-pps/fy-2026-ipps-final-rule-home-page)

修复证据、复测结果与发布门禁见[独立审计与测试报告](docs/AUDIT_AND_TEST_REPORT.md)。

## 控制台实机截图（12 矩阵浏览器 QA 验证）

| 桌面暗色 (`1440×900`) — 分组工作台 | 桌面亮色 (`1440×900`) — 高靠审计 |
| :---: | :---: |
| ![Grouper Dark](docs/screenshots/01-desktop-dark-grouper.png) | ![Audit Light](docs/screenshots/02-desktop-light-audit.png) |

| 桌面暗色 (`1440×900`) — 队列 CMI | 桌面亮色 (`1440×900`) — CMS 基准库 |
| :---: | :---: |
| ![Cohort Dark](docs/screenshots/03-desktop-dark-cohort.png) | ![Benchmarks Light](docs/screenshots/04-desktop-light-benchmarks.png) |

| 平板 (`768×900`) | 手机 (`375×812`) |
| :---: | :---: |
| ![Tablet Grouper](docs/screenshots/05-tablet-768-grouper.png) | ![Mobile Grouper](docs/screenshots/06-mobile-375-grouper.png) |

---

## 三步本地启动（Windows PowerShell / 纯 CPU）

### 1. 创建虚拟环境并安装后端依赖
```powershell
uv venv .venv --python 3.12
uv pip install --python .venv\Scripts\python.exe -e .\backend[dev]
```

### 2. 运行静态检查与单元测试
```powershell
.venv\Scripts\python.exe -m ruff check --config backend\pyproject.toml backend\drg_studio tests\backend benchmarks\run_isolated_eval.py
.venv\Scripts\python.exe -m mypy --config-file backend\pyproject.toml backend\drg_studio tests\backend benchmarks\run_isolated_eval.py
.venv\Scripts\python.exe -m pytest tests\backend -v
.venv\Scripts\python.exe -m pytest backend\upstream_baseline\tests -q
```

### 3. 启动后端与前端开发控制台
```powershell
# 终端 1：后端 API (:8000)
.venv\Scripts\python.exe -m uvicorn drg_studio.api:app --host 127.0.0.1 --port 8000

# 终端 2：前端控制台 (:5173)
cd frontend
npm install
npm test
npm run build
npm run dev
```

数据来源与复现方法请见 [datasets/README.md](datasets/README.md)。

---

## 开源协议与致谢

本项目基于 **Apache License 2.0** 协议开源（见 [LICENSE](LICENSE)）。
`backend/upstream_baseline/` 目录完整保留上游项目 `yubin-park/drgpy`（`Copyright 2019 Yubin Park`，Apache-2.0）的原始代码与版权声明。
