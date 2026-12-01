import {
  Alert,
  Button,
  Card,
  Col,
  Descriptions,
  Input,
  InputNumber,
  Row,
  Select,
  Space,
  Statistic,
  Switch,
  Table,
  Tag,
  Typography,
  message,
} from "antd";
import { isAxiosError } from "axios";
import ReactECharts from "echarts-for-react";
import { useEffect, useMemo, useState } from "react";
import { api } from "../api/client";
import { useUnits } from "../api/hooks";
import type {
  DispatchPlanResult,
  EconomicScenarioCompareResponse,
  MarketSlotInput,
  UnitDispatchConstraintsInput,
} from "../api/types";

const { Text } = Typography;

interface EditableSlotRow extends MarketSlotInput {
  plan_a_mw: number;
  plan_b_mw: number;
}

function buildPeakValleyPreset(capacityMw: number): EditableSlotRow[] {
  const cap = Math.max(200, Math.round(capacityMw));
  const minStable = Math.round(cap * 0.45);
  const mid = Math.round(cap * 0.72);
  const high = Math.round(cap * 0.92);
  return [
    { slot_id: "00-04 低谷", duration_hours: 4, electricity_price_cny_mwh: 180, dispatch_min_mw: 0, dispatch_max_mw: cap, maintenance_outage: false, plan_a_mw: minStable, plan_b_mw: mid },
    { slot_id: "04-08 检修", duration_hours: 4, electricity_price_cny_mwh: 160, dispatch_min_mw: 0, dispatch_max_mw: 0, maintenance_outage: true, plan_a_mw: 0, plan_b_mw: 0 },
    { slot_id: "08-12 午峰", duration_hours: 4, electricity_price_cny_mwh: 460, dispatch_min_mw: minStable, dispatch_max_mw: cap, maintenance_outage: false, plan_a_mw: high, plan_b_mw: mid },
    { slot_id: "12-16 负电价", duration_hours: 4, electricity_price_cny_mwh: -80, dispatch_min_mw: 0, dispatch_max_mw: cap, maintenance_outage: false, plan_a_mw: minStable, plan_b_mw: high },
    { slot_id: "16-20 晚峰", duration_hours: 4, electricity_price_cny_mwh: 560, dispatch_min_mw: minStable, dispatch_max_mw: cap, maintenance_outage: false, plan_a_mw: high, plan_b_mw: mid },
    { slot_id: "20-24 平段", duration_hours: 4, electricity_price_cny_mwh: 320, dispatch_min_mw: minStable, dispatch_max_mw: cap, maintenance_outage: false, plan_a_mw: mid, plan_b_mw: mid },
  ];
}

function buildViolationPreset(capacityMw: number): EditableSlotRow[] {
  const rows = buildPeakValleyPreset(capacityMw);
  // 方案 B 刻意在检修停机时段排出力，演示不可行情景硬约束拦截
  return rows.map((r, idx) =>
    idx === 1 ? { ...r, plan_b_mw: Math.round(capacityMw * 0.5) } : r
  );
}

const recommendLabel: Record<EconomicScenarioCompareResponse["recommended_plan"], { text: string; type: "success" | "warning" | "info" }> = {
  plan_a: { text: "推荐方案 A（可行且净边际贡献更优）", type: "success" },
  plan_b: { text: "推荐方案 B（可行且净边际贡献更优）", type: "success" },
  equal: { text: "方案 A 与方案 B 均可行且净边际贡献持平", type: "info" },
  none_feasible: { text: "两套方案均存在约束违约，当前无可执行推荐方案", type: "warning" },
};

export default function DispatchCompare() {
  const units = useUnits();
  const [unitCode, setUnitCode] = useState<string>("");
  const [slots, setSlots] = useState<EditableSlotRow[]>([]);
  const [constraints, setConstraints] = useState<UnitDispatchConstraintsInput>({
    min_stable_load_mw: 270,
    max_ramp_mw_per_hour: 180,
    standard_coal_price_cny_per_tonne: 980,
    startup_cost_cny: 120000,
    part_load_heat_rate_penalty: 0.18,
    initial_online: true,
    initial_load_mw: 360,
  });
  const [assumptionEvidence, setAssumptionEvidence] = useState(
    "离线日前峰谷与负电价模拟情景，标煤价 980 元/tce，含 04-08 检修停运窗口"
  );
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<EconomicScenarioCompareResponse | null>(null);

  const selectedUnit = useMemo(
    () => units.find((u) => u.code === unitCode) ?? null,
    [units, unitCode]
  );

  useEffect(() => {
    if (units.length && !unitCode) {
      const first = units[0];
      setUnitCode(first.code);
      setSlots(buildPeakValleyPreset(first.capacity_mw));
      setConstraints((prev) => ({
        ...prev,
        min_stable_load_mw: Math.round(first.capacity_mw * 0.45),
        initial_load_mw: Math.round(first.capacity_mw * 0.6),
      }));
    }
  }, [units, unitCode]);

  const handleUnitChange = (code: string) => {
    setUnitCode(code);
    const u = units.find((item) => item.code === code);
    if (u) {
      setSlots(buildPeakValleyPreset(u.capacity_mw));
      setConstraints((prev) => ({
        ...prev,
        min_stable_load_mw: Math.round(u.capacity_mw * 0.45),
        initial_load_mw: Math.round(u.capacity_mw * 0.6),
      }));
      setResult(null);
    }
  };

  const updateSlot = <K extends keyof EditableSlotRow>(
    index: number,
    key: K,
    value: EditableSlotRow[K]
  ) => {
    setSlots((prev) =>
      prev.map((row, idx) => {
        if (idx !== index) return row;
        const next = { ...row, [key]: value };
        if (key === "maintenance_outage" && value === true) {
          next.dispatch_min_mw = 0;
        }
        return next;
      })
    );
  };

  const runCompare = async () => {
    if (!unitCode || !slots.length) return;
    setLoading(true);
    try {
      const resp = await api.post<EconomicScenarioCompareResponse>(
        "/dispatch/scenarios/compare",
        {
          unit_code: unitCode,
          slots: slots.map((s) => ({
            slot_id: s.slot_id,
            duration_hours: s.duration_hours,
            electricity_price_cny_mwh: s.electricity_price_cny_mwh,
            dispatch_min_mw: s.dispatch_min_mw,
            dispatch_max_mw: s.dispatch_max_mw,
            maintenance_outage: s.maintenance_outage,
          })),
          constraints,
          plan_a: slots.map((s) => ({ slot_id: s.slot_id, target_load_mw: s.plan_a_mw })),
          plan_b: slots.map((s) => ({ slot_id: s.slot_id, target_load_mw: s.plan_b_mw })),
          assumption_evidence: assumptionEvidence.trim() || "离线情景比选假设",
        }
      );
      setResult(resp.data);
      message.success("已完成电价、负荷、检修与燃料成本协同比选");
    } catch (error) {
      message.error(
        isAxiosError(error)
          ? String(error.response?.data?.detail || "情景比选失败")
          : "情景比选失败"
      );
    } finally {
      setLoading(false);
    }
  };

  const chartOption = useMemo(() => {
    if (!result) return null;
    const labels = slots.map((s) => s.slot_id);
    const prices = slots.map((s) => ({
      value: s.electricity_price_cny_mwh,
      itemStyle: { color: s.electricity_price_cny_mwh < 0 ? "#ff4d4f" : "#91caff" },
    }));
    const loadA = result.plan_a.slot_details.map((d) => d.target_load_mw);
    const loadB = result.plan_b.slot_details.map((d) => d.target_load_mw);
    return {
      tooltip: { trigger: "axis" },
      legend: { data: ["分时电价 (元/MWh)", "方案 A 出力 (MW)", "方案 B 出力 (MW)"], bottom: 0 },
      grid: { left: 55, right: 55, top: 28, bottom: 52 },
      xAxis: { type: "category", data: labels },
      yAxis: [
        { type: "value", name: "电价 (元/MWh)" },
        { type: "value", name: "出力 (MW)", min: 0 },
      ],
      series: [
        { name: "分时电价 (元/MWh)", type: "bar", yAxisIndex: 0, data: prices, barMaxWidth: 34 },
        { name: "方案 A 出力 (MW)", type: "line", yAxisIndex: 1, data: loadA, smooth: false, itemStyle: { color: "#1677ff" } },
        { name: "方案 B 出力 (MW)", type: "line", yAxisIndex: 1, data: loadB, smooth: false, itemStyle: { color: "#fa8c16" } },
      ],
    };
  }, [result, slots]);

  const renderPlanCard = (title: string, plan: DispatchPlanResult, recommended: boolean) => (
    <Card
      size="small"
      title={
        <Space>
          <span>{title}</span>
          <Tag color={plan.feasible ? "green" : "red"}>{plan.feasible ? "满足全部硬约束" : "约束违约不可行"}</Tag>
          {recommended && <Tag color="blue">本轮推荐</Tag>}
        </Space>
      }
    >
      <Row gutter={[12, 12]}>
        <Col span={8}><Statistic title="净边际贡献 (元)" value={plan.total_gross_margin_cny} precision={2} valueStyle={{ color: plan.total_gross_margin_cny >= 0 ? "#389e0d" : "#cf1322", fontSize: 18 }} /></Col>
        <Col span={8}><Statistic title="售电收入 (元)" value={plan.total_revenue_cny} precision={2} valueStyle={{ fontSize: 16 }} /></Col>
        <Col span={8}><Statistic title="燃料成本 (元)" value={plan.total_fuel_cost_cny} precision={2} valueStyle={{ fontSize: 16 }} /></Col>
        <Col span={8}><Statistic title="启停成本 (元)" value={plan.total_startup_cost_cny} precision={0} valueStyle={{ fontSize: 16 }} /></Col>
        <Col span={8}><Statistic title="加权供电煤耗" value={plan.weighted_net_coal_rate_g_kwh} suffix="g/kWh" valueStyle={{ fontSize: 16 }} /></Col>
        <Col span={8}><Statistic title="净上网电量" value={plan.total_net_energy_mwh} suffix="MWh" valueStyle={{ fontSize: 16 }} /></Col>
      </Row>
      {plan.violations.length > 0 && (
        <Alert
          type="error"
          showIcon
          style={{ marginTop: 12 }}
          message={`共拦截 ${plan.violations.length} 项约束违约`}
          description={
            <ul style={{ margin: "4px 0 0 18px", padding: 0 }}>
              {plan.violations.map((v) => <li key={v}>{v}</li>)}
            </ul>
          }
        />
      )}
    </Card>
  );

  return (
    <div style={{ padding: 16 }}>
      <Space direction="vertical" size={16} style={{ width: "100%" }}>
        <Alert
          type="info"
          showIcon
          message="只读离线经营协同情景比选（非 AGC 自动调度 / 非真实电力现货结算）"
          description="在同一机组额定容量、部分负荷热耗率惩罚曲线、爬坡速率、检修停运窗口与峰谷/负电价输入下对比方案 A 与方案 B 的可行性与净边际贡献；任何违背检修或爬坡硬约束的方案将被禁止推荐。"
        />

        <Card
          title="电价、负荷、检修与燃料成本协同参数配置"
          extra={
            <Space wrap>
              <Select
                style={{ width: 220 }}
                value={unitCode || undefined}
                onChange={handleUnitChange}
                options={units.map((u) => ({ value: u.code, label: `${u.code} ${u.name} (${u.capacity_mw}MW)` }))}
              />
              <Button
                onClick={() => {
                  if (selectedUnit) {
                    setSlots(buildPeakValleyPreset(selectedUnit.capacity_mw));
                    setResult(null);
                  }
                }}
              >
                载入负电价+检修情景
              </Button>
              <Button
                onClick={() => {
                  if (selectedUnit) {
                    setSlots(buildViolationPreset(selectedUnit.capacity_mw));
                    setResult(null);
                  }
                }}
              >
                载入违约拦截情景
              </Button>
              <Button type="primary" loading={loading} onClick={runCompare}>
                执行双方案协同比选
              </Button>
            </Space>
          }
        >
          <Row gutter={[12, 12]} style={{ marginBottom: 16 }}>
            <Col xs={12} md={4}>
              <Text type="secondary">最小稳燃出力 (MW)</Text>
              <InputNumber style={{ width: "100%", marginTop: 4 }} min={10} max={2000} value={constraints.min_stable_load_mw} onChange={(v) => setConstraints((c) => ({ ...c, min_stable_load_mw: v ?? 250 }))} />
            </Col>
            <Col xs={12} md={4}>
              <Text type="secondary">最大爬坡 (MW/h)</Text>
              <InputNumber style={{ width: "100%", marginTop: 4 }} min={10} max={2000} value={constraints.max_ramp_mw_per_hour} onChange={(v) => setConstraints((c) => ({ ...c, max_ramp_mw_per_hour: v ?? 180 }))} />
            </Col>
            <Col xs={12} md={4}>
              <Text type="secondary">标煤单价 (元/tce)</Text>
              <InputNumber style={{ width: "100%", marginTop: 4 }} min={100} max={5000} value={constraints.standard_coal_price_cny_per_tonne} onChange={(v) => setConstraints((c) => ({ ...c, standard_coal_price_cny_per_tonne: v ?? 980 }))} />
            </Col>
            <Col xs={12} md={4}>
              <Text type="secondary">单次启停成本 (元)</Text>
              <InputNumber style={{ width: "100%", marginTop: 4 }} min={0} max={5000000} step={10000} value={constraints.startup_cost_cny} onChange={(v) => setConstraints((c) => ({ ...c, startup_cost_cny: v ?? 120000 }))} />
            </Col>
            <Col xs={12} md={4}>
              <Text type="secondary">部分负荷惩罚系数</Text>
              <InputNumber style={{ width: "100%", marginTop: 4 }} min={0} max={1} step={0.02} value={constraints.part_load_heat_rate_penalty} onChange={(v) => setConstraints((c) => ({ ...c, part_load_heat_rate_penalty: v ?? 0.18 }))} />
            </Col>
            <Col xs={12} md={4}>
              <Text type="secondary">初始并网出力 (MW)</Text>
              <InputNumber style={{ width: "100%", marginTop: 4 }} min={0} max={2000} value={constraints.initial_load_mw} onChange={(v) => setConstraints((c) => ({ ...c, initial_load_mw: v ?? 360 }))} />
            </Col>
            <Col span={24}>
              <Text type="secondary">口径与价格假设说明</Text>
              <Input style={{ marginTop: 4 }} value={assumptionEvidence} onChange={(e) => setAssumptionEvidence(e.target.value)} />
            </Col>
          </Row>

          <Table
            rowKey="slot_id"
            size="small"
            pagination={false}
            dataSource={slots}
            scroll={{ x: 960 }}
            columns={[
              { title: "时段", dataIndex: "slot_id", width: 120 },
              {
                title: "时长(h)", dataIndex: "duration_hours", width: 95,
                render: (v: number, _: EditableSlotRow, idx: number) => (
                  <InputNumber size="small" min={1} max={24} value={v} onChange={(val) => updateSlot(idx, "duration_hours", val ?? 4)} />
                ),
              },
              {
                title: "分时电价(元/MWh)", dataIndex: "electricity_price_cny_mwh", width: 150,
                render: (v: number, _: EditableSlotRow, idx: number) => (
                  <Space size={4}>
                    <InputNumber size="small" min={-1000} max={10000} value={v} onChange={(val) => updateSlot(idx, "electricity_price_cny_mwh", val ?? 0)} />
                    {v < 0 && <Tag color="red">负电价</Tag>}
                  </Space>
                ),
              },
              {
                title: "检修停运", dataIndex: "maintenance_outage", width: 95,
                render: (v: boolean, _: EditableSlotRow, idx: number) => (
                  <Switch size="small" checked={v} onChange={(val) => updateSlot(idx, "maintenance_outage", val)} />
                ),
              },
              {
                title: "调度区间(MW)", width: 165,
                render: (_: unknown, row: EditableSlotRow) => `${row.dispatch_min_mw} ~ ${row.dispatch_max_mw}`,
              },
              {
                title: "方案 A 出力(MW)", dataIndex: "plan_a_mw", width: 135,
                render: (v: number, _: EditableSlotRow, idx: number) => (
                  <InputNumber size="small" min={0} max={2000} value={v} onChange={(val) => updateSlot(idx, "plan_a_mw", val ?? 0)} />
                ),
              },
              {
                title: "方案 B 出力(MW)", dataIndex: "plan_b_mw", width: 135,
                render: (v: number, _: EditableSlotRow, idx: number) => (
                  <InputNumber size="small" min={0} max={2000} value={v} onChange={(val) => updateSlot(idx, "plan_b_mw", val ?? 0)} />
                ),
              },
            ]}
          />
        </Card>

        {result && (
          <Card title="情景比选结果与财务/约束解释">
            <Space direction="vertical" size={14} style={{ width: "100%" }}>
              <Alert
                type={recommendLabel[result.recommended_plan].type}
                showIcon
                message={recommendLabel[result.recommended_plan].text}
                description={`方案 A 相对方案 B 净边际贡献差额：${result.margin_diff_cny >= 0 ? "+" : ""}${result.margin_diff_cny.toFixed(2)} 元（机组设计煤耗 ${result.unit_design_basis.design_net_coal_rate_g_kwh} g/kWh，厂用电率 ${result.unit_design_basis.design_aux_ratio_pct}%）。`}
              />

              <Row gutter={16}>
                <Col xs={24} lg={12}>{renderPlanCard("方案 A", result.plan_a, result.recommended_plan === "plan_a")}</Col>
                <Col xs={24} lg={12}>{renderPlanCard("方案 B", result.plan_b, result.recommended_plan === "plan_b")}</Col>
              </Row>

              {chartOption && (
                <Card size="small" title="分时电价（红柱为负电价）与双方案出力轨迹">
                  <ReactECharts option={chartOption} style={{ height: 280 }} />
                </Card>
              )}

              <Descriptions size="small" bordered column={1} title="假设与计算口径依据">
                {result.assumptions.map((item, idx) => (
                  <Descriptions.Item key={idx} label={`口径 ${idx + 1}`}>{item}</Descriptions.Item>
                ))}
              </Descriptions>
            </Space>
          </Card>
        )}
      </Space>
    </div>
  );
}
