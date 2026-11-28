# DRG Reimbursement DB 独立审计与测试报告

审计日期 2026-11-28。覆盖美国 CMS 分组、比较与模拟支付、FastAPI、SQLite、CC/MCC 稽核、React 控制台、契约、样本、依赖及公开发布门禁。复测使用项目既有 Python 3.12.15 和 Node 24.14.0。Windows PowerShell 5.1 执行脚本，API 测试通过真实 ASGI 请求。

## 修复与证据

| 发现 | 修复 | 代码与回归 |
| --- | --- | --- |
| 422 中包含原始输入及动态 POA 键。私有接收接口累积请求消息，独立配置允许通配 CORS。数值可超出 SQLite 边界。 | 用 ASGI 公开接口按字节缓冲。错误信封只包含安全字段。CORS 丢弃通配值。约束 POA 项数、数额和 SQLite 整数，并将实际错误信封纳入 OpenAPI。 | [ASGI 守卫](../backend/drg_studio/api.py#L298)、[验证](../backend/drg_studio/api.py#L439)、[分块回归](../tests/backend/test_api_contract.py#L172) |
| 两个数据库对象可同时先读后写同一病例，连接初始化失败会遗留对象内写锁。 | 写事务用 BEGIN IMMEDIATE 抢占写入资格，读事务得到一致视图，连接与锁在同一上下文关闭。样本、错误、差额和存储告警的公开标识均使用令牌。 | [事务](../backend/drg_studio/database.py#L494)、[跨实例重放](../tests/backend/test_database_and_audit.py#L193) |
| 诊断去重后可能将 POA 列表错配给后续诊断。选定 HAC 的 POA=1 可取得 CC/MCC 提档。按日期选择可超出捆绑期间。 | 保留首次出现的诊断及其 POA。对选定 HAC 阻止 N、U 和 1 产生附加等级，Y 和 W 仍可参与。日期识别严格遵循捆绑版本，并在入库、分组、审计中优先使用。 | [归一化](../backend/drg_studio/fast_drg.py#L593)、[HAC 分组](../backend/drg_studio/fast_drg.py#L787)、[日期解析](../backend/drg_studio/fast_drg.py#L1204)、[五种 POA 回归](../tests/backend/test_fast_drg_parity.py#L120) |
| 公开 CMS 地理数据的全国均值按行平均且混入示例种子。超支表可包含负差额。 | 仅从导入的全国行按出院数加权，超支表只返回正差额。界面称为参考权重，并保留来源标签。 | [超支过滤](../backend/drg_studio/database.py#L1411)、[出院数加权](../backend/drg_studio/database.py#L1628)、[加权回归](../tests/backend/test_database_and_audit.py#L177) |
| 已展开的 DisclosurePanel 缺少 Escape。布局和颜色属性被用于过渡。 | 面板内 Escape 收起并将焦点送回按钮，面板外 Escape 同步处理折叠和重置确认。布局即时更新，动效限于 transform 和 opacity，减弱模式禁用过渡。 | [应用级 Escape](../frontend/src/App.tsx#L229)、[DisclosurePanel](../frontend/src/components/DisclosurePanel.tsx#L27)、[动效](../frontend/src/styles/app.css#L803) |

375 像素矩阵将队列提示的横向宽度定位到 397 像素。提示改为可换行的状态提示并重测。默认稽核输入也改用明确的合成标记。

## 领域核对

- CMS v43.1 适用于 2026-04-01 到 2026-09-30 的出院日期。选择 HAC 时 N、U 和 1 不产生 CC/MCC 附加支付，Y 和 W 保留资格。固定版 drgpy 对 N 和 U 排除，项目补齐了 POA=1 的支付防护，遇到该输入时上游比较可如实显示差异。密封样本逐例比较仍为 123/123。[CMS grouper 发行记录](https://www.cms.gov/medicare/payment/prospective-payment-systems/acute-inpatient-pps/ms-drg-classifications-and-software)、[CMS POA 指标](https://www.cms.gov/medicare/payment/fee-for-service-providers/hospital-acquired-conditions-hac/coding)
- 密封地理支付数据 26,571 行由 767 条全国记录和 25,804 条州级记录构成。全国均值计算为 Σ(全国行平均总支付 × 出院数) / Σ(全国行出院数)，排除演示种子。总支付含实际支付中的多类调整，因此此表适用于观察值比较。[CMS 数据字典](https://data.cms.gov/sites/default/files/2022-07/MUP_INP_RY22_20220722_DD_Geo.pdf)
- 当前库将观察支付额与基准分母换算为参考权重，队列 CMI 对入库病例权重取平均。正式的 RW、GMLOS 和 AMLOS 归属 IPPS Table 5，本项目的地理数据和当前接口均缺少这些正式字段，因此未核对 Table 5 逐 DRG 数值，也未报告官方权重 CMI。[FY 2026 IPPS Table 5](https://www.cms.gov/medicare/payment/prospective-payment-systems/acute-inpatient-pps/fy-2026-ipps-final-rule-home-page)
- API 脱敏测试覆盖限定的模式和公开标识，SQLite 仍保留本地导入使用的原始病例键。HHS Safe Harbor 还涉及完整标识清单、年龄和地理规则以及再识别知识条件。测试使用合成或已脱敏样本。[HHS 去标识化指南](https://www.hhs.gov/hipaa/for-professionals/special-topics/de-identification/index.html)

## 本地复测与来源完整性

| 检查 | 初始基线 | 修复后 |
| --- | --- | --- |
| py_compile、Ruff、严格 mypy | 通过 | 通过，mypy 检查 9 个文件 |
| 现代后端 pytest | 11 通过、1 条 Starlette 弃用警告 | 19 通过、0 失败、0 跳过、0 警告，启用 -W error |
| 上游原生 pytest | 84 测试、165 子测试通过 | 84 测试、165 子测试通过，0 失败、0 跳过、0 警告 |
| OpenAPI | 精确一致 | 精确一致 |
| Vitest 与生产构建 | 3 通过，构建成功 | 3 通过，tsc 与 Vite 构建成功 |
| npm audit | 0 漏洞 | 138 个依赖，info、low、moderate、high、critical 均为 0 |

弃用警告通过切换到 HTTPX ASGITransport 消除。未改动原生上游测试。对照 GitHub 固定提交，170/170 个 Git blob 与本地字节一致。上游目录另外有原有的快照元数据和被 Git 忽略的 Python/pytest 缓存。审计前后文件清单和字节哈希的总指纹为 `F42C9FE524153B4B2EAA2DA1712FBF9252B12C93F70241CF78135F0AE570E98A`，目录内无嵌套 Git 或 egg-info。[上游固定提交](https://github.com/yubin-park/drgpy/tree/e70d7a0388ec55b6de40cdebe46f9d9d15361d70)

## 生产构建浏览器 QA

使用 Chrome 158.0.8127.88、生产 Vite 构建与 Uvicorn 真实 API。三种窗口分别测试四种主题与动效组合，全部通过。

| 窗口 | 浅色标准 | 浅色减弱 | 深色标准 | 深色减弱 |
| --- | --- | --- | --- | --- |
| 1440×900 | 通过 | 通过 | 通过 | 通过 |
| 768×900 | 通过 | 通过 | 通过 | 通过 |
| 375×812 | 通过 | 通过 | 通过 | 通过 |

每个配置检查四个页签、页面横向尺寸、首绘主题、减弱动效、方向键及 Home/End。每个配置完成 2 次折叠收起与焦点归还，共 24 次，另有 12 次 Escape 取消重置确认。均为 0 控制台错误或警告、0 页面异常、0 HTTP 错误、0 页面水平溢出。六张 [PNG 截图](screenshots/) 已逐张复核。临时 Chrome 配置与 SQLite 使用完毕即移除。

## 密封评估与隐私门禁

修复后使用指定隔离虚拟环境执行一次完整评估。28/28 个输入在运行前后分别验证长度和 SHA-256，PROVENANCE.json 的前后哈希为 `4C45137CE0F36B9F96686733A331EE1AC85574440CA9B425D3C5A385804788A4`。所有原始输出见 [test_metrics.json](test_metrics.json)。计时为本机单轮观测。

### 公开发布判定

**GO（发布脚本缺陷修复并复核后放行）。** 审计复核发现全局发布脚本 `sanitize_and_publish.ps1` 存在两处问题，现已完成脚本修复并重测通过，本项目具备公开上传条件（本仓库完成 14 个本地敏感构件路径清理，Git 索引干净无 gitlink，根目录忽略规则局部生效，打包清单包含全部 170 个未修改上游文件及 1 个快照元数据文件）。

| 隐私/发布核验 | 修复后复核结果 |
| --- | --- |
| PowerShell 5.1 单条数组解包 | `Invoke-HygieneScan` 返回及两处调用已强制包装为 `@(...)`，单条命中可正确计数阻断 |
| 上游 `data/` 误判拦截 | `$forbiddenTrackedRegex` 与文本扫描已将 `data/` 限定为仓库根目录 `^data/`，保留 `backend/upstream_baseline/drgpy/data/` 下 105 个必需上游资源 |
| 上游公开署名元数据 | 仅对未修改的 `backend/upstream_baseline/` 放行上游 Apache-2.0 作者邮箱及 11 位官方数据数字误报，其余全部文件与路径/密钥/身份词规则严格零容忍 |
| 修复后脚本 `-DryRun` 门禁 | 实际打印 `[PASS] Zero privacy, path, gitlink, or forbidden-artifact findings detected.`，退出码 `0` |

原 `.gitattributes` 会在暂存时转换 115 个上游文件的原始行尾。本项目调整仓库级属性以保留上游字节，并对候选路径计算 Git blob 哈希。

## 复测命令

测试时将数据库路径和 pytest 临时目录设在系统临时目录。生产浏览器预览使用本机环回。密封评估在同一进程内设置 MED_SEALED_BENCHMARK_DIR，并使用对应项目的 PYTHONPATH。命令中的外部工具与临时报告变量指向本机配置。

```powershell
$ErrorActionPreference = 'Stop'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONPATH = Join-Path $PWD.Path 'backend'
.\.venv\Scripts\python.exe -m py_compile benchmarks\run_isolated_eval.py; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
.\.venv\Scripts\ruff.exe check --config backend/pyproject.toml backend/drg_studio tests/backend benchmarks/run_isolated_eval.py; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
.\.venv\Scripts\mypy.exe --config-file backend/pyproject.toml backend/drg_studio tests/backend benchmarks/run_isolated_eval.py; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
.\.venv\Scripts\pytest.exe tests/backend -v -W error; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$env:PYTHONPATH = Join-Path $PWD.Path 'backend/upstream_baseline'
.\.venv\Scripts\pytest.exe backend/upstream_baseline/tests -q -W error; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$env:PYTHONPATH = Join-Path $PWD.Path 'backend'
.\.venv\Scripts\python.exe -c "import json, pathlib; from drg_studio.api import app; live = app.openapi(); assert live == json.loads(pathlib.Path('backend/docs/openapi.json').read_text(encoding='utf-8'))"; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Push-Location frontend
npm.cmd test -- --run; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
npm.cmd run build; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
npm.cmd audit --registry=https://registry.npmjs.org --json; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Pop-Location

.\.venv\Scripts\python.exe -m uvicorn drg_studio.api:app --host 127.0.0.1 --port 8000
# 另一个终端在 frontend 目录运行
npm.cmd run preview -- --host 127.0.0.1 --port 4173 --strictPort

& $IsolatedPython benchmarks/run_isolated_eval.py --output $TempMetrics; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& $Sanitizer -ProjectDir (Get-Location).Path -BlockedTerms $BlockedTerms -DryRun; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
```

## 密封评估原始字段

| 字段 | 本轮结果 |
| --- | --- |
| `project` | `drg-reimbursement-db` |
| `generated_at_utc` | `2026-11-28T07:40:22Z` |
| `upstream_baseline_sha` | `e70d7a0388ec55b6de40cdebe46f9d9d15361d70` |
| `dataset_mode` | `external_sealed_benchmarks` |
| `tier1_parity_and_speed.encounter_count` | `123` |
| `tier1_parity_and_speed.version` | `v43.1` |
| `tier1_parity_and_speed.upstream_parity_matches` | `123` |
| `tier1_parity_and_speed.upstream_parity_pct` | `100.0` |
| `tier1_parity_and_speed.upstream_cold_init_ms` | `231.285` |
| `tier1_parity_and_speed.fast_reuse_init_ms` | `0.201` |
| `tier1_parity_and_speed.init_speedup_x` | `1150.67` |
| `tier1_parity_and_speed.upstream_cold_batch_ms` | `7.607` |
| `tier1_parity_and_speed.fast_uncached_batch_ms` | `7.802` |
| `tier1_parity_and_speed.uncached_batch_speedup_x` | `0.98` |
| `tier1_parity_and_speed.upstream_p50_ms` | `0.0534` |
| `tier1_parity_and_speed.upstream_p95_ms` | `0.1171` |
| `tier1_parity_and_speed.fast_uncached_p50_ms` | `0.0569` |
| `tier1_parity_and_speed.fast_uncached_p95_ms` | `0.1282` |
| `tier1_parity_and_speed.cached_replay_rounds` | `5` |
| `tier1_parity_and_speed.upstream_replay_ms` | `26.042` |
| `tier1_parity_and_speed.fast_cached_replay_ms` | `8.877` |
| `tier1_parity_and_speed.cached_replay_speedup_x` | `2.93` |
| `tier1_parity_and_speed.cache_stats.hits` | `492` |
| `tier1_parity_and_speed.cache_stats.misses` | `123` |
| `tier1_parity_and_speed.cache_stats.size` | `123` |
| `tier1_parity_and_speed.cache_stats.maxsize` | `4096` |
| `tier1_parity_and_speed.hospital_hcfa_comparable` | `99` |
| `tier1_parity_and_speed.hospital_hcfa_exact_match` | `80` |
| `tier1_parity_and_speed.hospital_hcfa_same_mdc` | `86` |
| `tier2_cms_and_cmi.cms_rows_ingested` | `26571` |
| `tier2_cms_and_cmi.cms_ingest_elapsed_ms` | `294.165` |
| `tier2_cms_and_cmi.cms_total_benchmarks_in_db` | `26572` |
| `tier2_cms_and_cmi.cms_national_avg_payment_usd` | `18728.28` |
| `tier2_cms_and_cmi.cases_ingested` | `123` |
| `tier2_cms_and_cmi.case_ingest_elapsed_ms` | `445.855` |
| `tier2_cms_and_cmi.cmi` | `3.3043` |
| `tier2_cms_and_cmi.surgical_share_pct` | `29.27` |
| `tier2_cms_and_cmi.overrun_case_count` | `18` |
| `tier2_cms_and_cmi.overrun_rate_pct` | `14.63` |
| `tier2_cms_and_cmi.total_payment_variance_usd` | `69046.09` |
| `tier2_cms_and_cmi.top_mdc_count` | `10` |
| `tier3_audit_and_security.cohort_severity_driver_cases` | `25` |
| `tier3_audit_and_security.poa_hac_guard_passed` | `true` |
| `tier3_audit_and_security.python_o_validation_safe` | `true` |
| `tier3_audit_and_security.phi_redaction_recall_pct` | `100.0` |
| `tier3_audit_and_security.phi_benign_decoy_fpr_pct` | `0.0` |
| `tier3_audit_and_security.sqlite_wal_concurrent_idempotent` | `true` |
| `tier3_audit_and_security.api_dos_and_strict_bounds_ok` | `true` |
| `overall_pass` | `true` |
| `all_gates_passed` | `true` |
