# 燃煤机组能效与方案试算 · AI 交接

仓库 `lanxinova/coal-unit-efficiency`，默认分支 `master`，本指南核对的源码提交 `d28cfbce56417d83945651e803350b1f6983c608`。

## 接手顺序

读取 [AGENTS.md](AGENTS.md)、[README.md](README.md) 和主仓 [AI 导入指南](https://github.com/lanxinova/smart-power-plant/blob/main/AI-IMPORT.md)。开发前对照中央任务台账、目标分支和 Git 状态。复现时按需检出本页固定提交。

## 业务链路

读取机组和工况快照 → 计算效率或耗差 → 关联煤质、时间证据与经摘要核验的煤场出场 FIFO 上仓依据（多批次加权折算，保留非炉前直测边界） → 查看试算、稳燃氧量窗口及报表。

## 源码入口

- [backend/app/routers/efficiency.py](backend/app/routers/efficiency.py)
- [backend/app/routers/optimization.py](backend/app/routers/optimization.py)
- [backend/app/routers/dispatch.py](backend/app/routers/dispatch.py)
- [backend/app/routers/integration.py](backend/app/routers/integration.py)
- [backend/app/services/efficiency_engine.py](backend/app/services/efficiency_engine.py)
- [backend/app/services/economic_dispatch.py](backend/app/services/economic_dispatch.py)
- [backend/app/services/outcome_feedback.py](backend/app/services/outcome_feedback.py)
- [backend/app/services/coal_quality_adapter.py](backend/app/services/coal_quality_adapter.py)
- [backend/app/services/coal_time_evidence.py](backend/app/services/coal_time_evidence.py)
- [backend/app/services/yard_consumption_lineage.py](backend/app/services/yard_consumption_lineage.py)
- [frontend/src/pages/DispatchCompare.tsx](frontend/src/pages/DispatchCompare.tsx)
- [frontend/src/pages/Optimization.tsx](frontend/src/pages/Optimization.tsx)

## 改动时优先核查

- 查煤质热值基准、批次时间窗口与缺测降级，保存情景输入和可解释约束。
- 区分试算、历史数据回测和现场验收。煤质接口变更时联验生产方与消费方契约。

## 局部回归

按仓内 README 和 [CI 配置](.github/workflows/quality.yml) 安装依赖。建议先在新终端复跑任务相关用例，再按 CI 扩大验证范围。

```bash
cd backend
python -m pytest -q tests/test_boiler_efficiency.py tests/test_coal_time_evidence.py tests/test_yard_consumption_lineage.py tests/test_economic_dispatch.py tests/test_optimization_feedback.py tests/test_optimizer_quality.py
```

界面改动在 `frontend/` 运行 `npm ci && npm run build`。交接时保存实际 SHA、复跑结果与未覆盖边界。演示和验证使用虚构数据。
