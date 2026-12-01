import {
  Alert,
  Button,
  Card,
  Col,
  Descriptions,
  Form,
  Input,
  InputNumber,
  Modal,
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
import dayjs from "dayjs";
import { useEffect, useState } from "react";
import { api } from "../api/client";
import { useUnits } from "../api/hooks";
import type {
  OperatingSnapshotSummary,
  Optimization as Opt,
  OptimizationOutcomeRecord,
  PolicyFeedbackSummary,
} from "../api/types";

const statusColor: Record<string, string> = { PENDING: "blue", ADOPTED: "green", REJECTED: "default" };
const reasonLabel: Record<string, string> = {
  NO_HISTORY: "未使用历史样本", HISTORY_DISABLED: "已选择经验规则", INSUFFICIENT_HISTORY: "有效历史不足24条",
  RANK_DEFICIENT: "样本缺少独立变化，无法可靠拟合", FIT_FAILED: "模型计算未通过检查",
  VALIDATION_FAILED: "留出验证未达到误差或基线要求", VALIDATED: "已通过留出验证",
  OUTSIDE_TRAINING_RANGE: "当前工况或建议氧量超出训练范围",
};

const verdictMeta: Record<string, { color: string; label: string }> = {
  EFFECTIVE_CONFIRMED: { color: "green", label: "确认有效降耗" },
  UNDERPERFORMED: { color: "orange", label: "低于预期需关注" },
  DEGRADED_REVIEW_REQUIRED: { color: "red", label: "实测劣化须复盘" },
  CONFOUNDED_INCONCLUSIVE: { color: "gold", label: "存在工况干扰（归因置零）" },
};

const confoundingLabel: Record<string, string> = {
  VALID_COMPARABLE: "负荷与煤质稳定，具备可比性",
  CONFOUNDED_LOAD_SHIFT: "负荷漂移超限，存在干扰",
  CONFOUNDED_COAL_LHV_SHIFT: "入炉煤热值漂移超限，存在干扰",
  CONFOUNDED_LOAD_AND_COAL: "负荷与煤质热值双漂移超限，存在干扰",
};

const policyActionMeta: Record<
  PolicyFeedbackSummary["policy_feedback_action"],
  { type: "info" | "warning" | "success"; title: string; desc: string }
> = {
  INSUFFICIENT_COMPARABLE_OUTCOMES: {
    type: "info",
    title: "可比归因样本不足（少于 3 条）",
    desc: "当前尚未累积足够负荷与煤质稳定的执行后评估样本，暂不对优化器灵敏度参数下重校准结论。",
  },
  RECALIBRATE_SENSITIVITY_OVERESTIMATING: {
    type: "warning",
    title: "触发策略重校准提示：预测降耗偏高或出现负收益劣化样本",
    desc: "请结合下方失败复盘清单检查氧量灵敏度与飞灰含碳修正系数，人工复核后再更新优化策略。",
  },
  POLICY_TRACKING_ACCEPTABLE: {
    type: "success",
    title: "策略跟踪正常：可比样本实测与预测偏差在可控范围内",
    desc: "预测收益与归因实测收益继续分列统计，持续追踪负荷与煤质漂移干扰。",
  },
};

function generateRequestUuid(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = Math.floor(Math.random() * 16);
    const v = c === "x" ? r : (r & 0x3) | 0x8;
    return v.toString(16);
  });
}

export default function Optimization() {
  const units = useUnits();
  const [unitId, setUnitId] = useState<number | null>(null);
  const [rows, setRows] = useState<Opt[]>([]);
  const [snapshots, setSnapshots] = useState<OperatingSnapshotSummary[]>([]);
  const [feedback, setFeedback] = useState<PolicyFeedbackSummary | null>(null);
  const [useHistory, setUseHistory] = useState(true);
  const [generating, setGenerating] = useState(false);

  // PP-090 / PP-139 执行效果归因弹窗状态
  const [activeSugg, setActiveSugg] = useState<Opt | null>(null);
  const [outcomeRecord, setOutcomeRecord] = useState<OptimizationOutcomeRecord | null>(null);
  const [outcomeModalOpen, setOutcomeModalOpen] = useState(false);
  const [outcomeLoading, setOutcomeLoading] = useState(false);
  const [submittingOutcome, setSubmittingOutcome] = useState(false);
  const [pendingRequestId, setPendingRequestId] = useState<string>("");
  const [form] = Form.useForm();

  useEffect(() => {
    if (units.length && unitId === null) setUnitId(units[0].id);
  }, [units, unitId]);

  const loadAll = async (id: number) => {
    const [optRes, fbRes, snapRes] = await Promise.all([
      api.get<Opt[]>(`/optimization?unit_id=${id}`),
      api.get<PolicyFeedbackSummary>(`/optimization/feedback-summary?unit_id=${id}`),
      api.get<OperatingSnapshotSummary[]>(`/snapshots?unit_id=${id}&limit=50`),
    ]);
    setRows(optRes.data);
    setFeedback(fbRes.data);
    setSnapshots(snapRes.data);
  };

  useEffect(() => {
    if (unitId !== null) {
      loadAll(unitId).catch(() => undefined);
    }
  }, [unitId]);

  const generate = async () => {
    if (unitId === null) return;
    setGenerating(true);
    try {
      await api.post("/optimization/generate", { unit_id: unitId, use_history: useHistory });
      await loadAll(unitId);
      message.success("已生成建议及评估依据");
    } catch (error) {
      message.error(isAxiosError(error) ? error.response?.data?.detail || "生成失败" : "生成失败");
    } finally {
      setGenerating(false);
    }
  };

  const setStatus = async (id: number, status: string) => {
    await api.patch(`/optimization/${id}`, { status });
    if (unitId !== null) await loadAll(unitId);
  };

  const openOutcomeModal = async (sugg: Opt) => {
    setActiveSugg(sugg);
    setOutcomeRecord(null);
    setOutcomeModalOpen(true);
    setOutcomeLoading(true);
    try {
      const resp = await api.get<OptimizationOutcomeRecord>(`/optimization/${sugg.id}/outcome`);
      setOutcomeRecord(resp.data);
    } catch (error) {
      if (isAxiosError(error) && error.response?.status === 404) {
        setOutcomeRecord(null);
        setPendingRequestId(generateRequestUuid());
        const sortedSnaps = [...snapshots].sort((a, b) => Date.parse(a.ts) - Date.parse(b.ts));
        const defaultBase = sortedSnaps.length >= 2 ? sortedSnaps[sortedSnaps.length - 2] : sortedSnaps[0];
        const defaultPost = sortedSnaps.length >= 2 ? sortedSnaps[sortedSnaps.length - 1] : undefined;
        form.setFieldsValue({
          baseline_snapshot_id: defaultBase?.id,
          post_snapshot_id: defaultPost?.id,
          executed_action: `参照建议 ${sugg.code}，将二次风氧量目标由 ${sugg.current_o2}% 调整至 ${sugg.recommended_o2}%`,
          executed_at: dayjs().toISOString(),
          max_load_drift_pct: 5.0,
          max_coal_lhv_drift_pct: 3.0,
          review_notes: "",
        });
      } else {
        message.error("读取执行效果归因失败");
      }
    } finally {
      setOutcomeLoading(false);
    }
  };

  const submitOutcomeVerification = async () => {
    if (!activeSugg || unitId === null) return;
    try {
      const values = await form.validateFields();
      setSubmittingOutcome(true);
      const resp = await api.post<OptimizationOutcomeRecord>(
        `/optimization/${activeSugg.id}/verify-outcome`,
        {
          request_id: pendingRequestId,
          baseline_snapshot_id: values.baseline_snapshot_id,
          post_snapshot_id: values.post_snapshot_id,
          executed_action: values.executed_action,
          executed_at: values.executed_at,
          max_load_drift_pct: values.max_load_drift_pct,
          max_coal_lhv_drift_pct: values.max_coal_lhv_drift_pct,
          review_notes: values.review_notes || "",
        }
      );
      setOutcomeRecord(resp.data);
      await loadAll(unitId);
      message.success("已完成执行效果归因与干扰控制验证");
    } catch (error) {
      if (isAxiosError(error)) {
        message.error(String(error.response?.data?.detail || "执行效果登记失败"));
      }
    } finally {
      setSubmittingOutcome(false);
    }
  };

  const columns = [
    { title: "编号", dataIndex: "code" },
    { title: "时间", dataIndex: "ts", render: (v: string) => dayjs(v).format("MM-DD HH:mm") },
    { title: "负荷(MW)", dataIndex: "load_mw" },
    { title: "当前氧量(%)", dataIndex: "current_o2" },
    {
      title: "建议氧量(%)",
      dataIndex: "recommended_o2",
      render: (v: number, r: Opt) => <span style={{ color: v < r.current_o2 ? "#0e7490" : undefined }}>{v}</span>,
    },
    { title: "预期降煤耗(g/kWh)", dataIndex: "predicted_coal_rate_drop", render: (v: number) => <b style={{ color: "#389e0d" }}>{v}</b> },
    { title: "预期日省(元/仅预测)", dataIndex: "predicted_saving_yuan_day" },
    {
      title: "建议依据",
      render: (_: unknown, r: Opt) => (
        <Tag color={r.evaluation?.mode === "REGRESSION" ? "green" : "orange"}>
          {r.evaluation?.mode === "REGRESSION" ? "验证模型" : r.evaluation ? "经验规则" : "旧记录：未评估"}
        </Tag>
      ),
    },
    { title: "验证评分（非概率）", dataIndex: "confidence", render: (v: number, r: Opt) => r.evaluation?.mode === "REGRESSION" ? v.toFixed(2) : "未验证" },
    { title: "状态", dataIndex: "status", render: (v: string) => <Tag color={statusColor[v]}>{v}</Tag> },
    {
      title: "操作",
      render: (_: unknown, r: Opt) =>
        r.status === "PENDING" ? (
          <Space>
            <Button size="small" type="link" onClick={() => setStatus(r.id, "ADOPTED")}>采纳</Button>
            <Button size="small" type="link" danger onClick={() => setStatus(r.id, "REJECTED")}>驳回</Button>
          </Space>
        ) : r.status === "ADOPTED" ? (
          <Button size="small" type="link" onClick={() => openOutcomeModal(r)}>效果归因 / 复盘</Button>
        ) : null,
    },
  ];

  const policyMeta = feedback ? policyActionMeta[feedback.policy_feedback_action] : null;

  return (
    <div style={{ padding: 16 }}>
      <Space direction="vertical" size={16} style={{ width: "100%" }}>
        {feedback && policyMeta && (
          <Card title="执行效果归因与策略反馈闭环（预测收益 vs 实测归因收益严格分列）">
            <Space direction="vertical" size={12} style={{ width: "100%" }}>
              <Alert type={policyMeta.type} showIcon message={policyMeta.title} description={policyMeta.desc} />
              <Row gutter={[12, 12]}>
                <Col xs={12} md={4}><Statistic title="已验证总数" value={feedback.total_verified_outcomes} /></Col>
                <Col xs={12} md={4}><Statistic title="可比有效样本" value={feedback.comparable_count} valueStyle={{ color: "#1677ff" }} /></Col>
                <Col xs={12} md={4}><Statistic title="干扰剔除(归因置零)" value={feedback.confounded_excluded_count} valueStyle={{ color: "#d48806" }} /></Col>
                <Col xs={12} md={4}><Statistic title="劣化复盘数" value={feedback.degraded_count} valueStyle={{ color: feedback.degraded_count > 0 ? "#cf1322" : undefined }} /></Col>
                <Col xs={12} md={4}>
                  <Statistic
                    title="可比预测日省汇总(元)"
                    value={feedback.predicted_vs_measured_comparable.total_predicted_saving_yuan_day}
                    precision={2}
                  />
                </Col>
                <Col xs={12} md={4}>
                  <Statistic
                    title="可比实测归因日省(元)"
                    value={feedback.predicted_vs_measured_comparable.total_attributed_measured_saving_yuan_day}
                    precision={2}
                    valueStyle={{
                      color: feedback.predicted_vs_measured_comparable.total_attributed_measured_saving_yuan_day >= 0 ? "#389e0d" : "#cf1322",
                    }}
                  />
                </Col>
              </Row>

              {feedback.retrospective_failures.length > 0 && (
                <Table
                  size="small"
                  rowKey="suggestion_id"
                  pagination={false}
                  title={() => <Typography.Text strong>失败与未达标复盘清单（retrospective_failures）</Typography.Text>}
                  dataSource={feedback.retrospective_failures}
                  columns={[
                    { title: "建议编号", dataIndex: "suggestion_code", width: 120 },
                    {
                      title: "判定", dataIndex: "verdict", width: 150,
                      render: (v: string) => <Tag color={verdictMeta[v]?.color || "default"}>{verdictMeta[v]?.label || v}</Tag>,
                    },
                    { title: "预测降耗(g/kWh)", dataIndex: "predicted_drop_g_kwh", width: 130 },
                    { title: "实测降耗(g/kWh)", dataIndex: "measured_drop_g_kwh", width: 130 },
                    { title: "预测误差(g/kWh)", dataIndex: "prediction_error_g_kwh", width: 130 },
                    { title: "复盘备注", dataIndex: "review_notes" },
                  ]}
                />
              )}
            </Space>
          </Card>
        )}

        <Card
          title="燃烧优化建议与模型评估"
          extra={
            <span>
              <Select
                style={{ width: 220, marginRight: 8 }}
                value={unitId ?? undefined}
                onChange={setUnitId}
                options={units.map((u) => ({ value: u.id, label: `${u.code} ${u.name}` }))}
              />
              <Space>
                <Switch checked={useHistory} onChange={setUseHistory} checkedChildren="使用历史" unCheckedChildren="经验规则" />
                <Button type="primary" onClick={generate} loading={generating}>生成建议</Button>
              </Space>
            </span>
          }
        >
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 16 }}
            message="历史模型需先通过按时间留出的样本验证；不足或越界时自动使用经验规则。"
            description="误差以 g/kWh 表示，评分不是成功概率。预期节煤与金额仅为估算，采纳记录不代表已实现收益；需通过已采纳行的“效果归因 / 复盘”登记执行前后对照快照并排除负荷/煤质漂移干扰。"
          />
          <Table
            rowKey="id"
            dataSource={rows}
            columns={columns}
            size="small"
            pagination={false}
            expandable={{
              expandedRowRender: (r) => (
                <div style={{ lineHeight: 1.9 }}>
                  {r.evaluation && (
                    <Descriptions size="small" bordered column={3} style={{ marginBottom: 12 }}>
                      <Descriptions.Item label="评估结果">{reasonLabel[r.evaluation.reason] || r.evaluation.reason}</Descriptions.Item>
                      <Descriptions.Item label="有效/排除样本">{r.evaluation.valid_samples} / {r.evaluation.rejected_samples}</Descriptions.Item>
                      <Descriptions.Item label="训练/验证样本">{r.evaluation.train_samples} / {r.evaluation.validation_samples}</Descriptions.Item>
                      <Descriptions.Item label="验证 MAE (g/kWh)">{r.evaluation.validation_mae?.toFixed(3) ?? "无"}</Descriptions.Item>
                      <Descriptions.Item label="均值基线 MAE (g/kWh)">{r.evaluation.baseline_mae?.toFixed(3) ?? "无"}</Descriptions.Item>
                      <Descriptions.Item label="来源工况 ID">{r.evaluation.snapshot_id ?? "无"}</Descriptions.Item>
                      <Descriptions.Item label="计算时容量 (MW)">{r.evaluation.input_snapshot?.capacity_mw ?? "无"}</Descriptions.Item>
                      <Descriptions.Item label="计算时标煤价 (元/吨)">{r.evaluation.input_snapshot?.standard_coal_price ?? "无"}</Descriptions.Item>
                      <Descriptions.Item label="输入指纹"><Typography.Text copyable={!!r.evaluation.input_sha256}>{r.evaluation.input_sha256 || "无"}</Typography.Text></Descriptions.Item>
                      <Descriptions.Item label="历史时间范围" span={3}>{r.evaluation.history_start || "无"} ～ {r.evaluation.history_end || "无"}</Descriptions.Item>
                      <Descriptions.Item label="数据指纹" span={3}>
                        <Typography.Text copyable={!!r.evaluation.dataset_sha256}>
                          {r.evaluation.dataset_sha256 || "未使用历史数据"}
                        </Typography.Text>
                      </Descriptions.Item>
                    </Descriptions>
                  )}
                  <div><b>寻优依据：</b>{r.rationale}（模型 {r.model_version}）</div>
                  <div><b>配风建议：</b>{r.recommended_secondary_air}</div>
                  <div><b>磨煤机组合：</b>{r.recommended_mill_combo}</div>
                </div>
              ),
            }}
          />
        </Card>
      </Space>

      <Modal
        open={outcomeModalOpen}
        width={760}
        title={activeSugg ? `执行效果归因与干扰控制：${activeSugg.code}` : "执行效果归因"}
        onCancel={() => setOutcomeModalOpen(false)}
        footer={
          outcomeRecord ? (
            <Button type="primary" onClick={() => setOutcomeModalOpen(false)}>关闭</Button>
          ) : (
            <Space>
              <Button onClick={() => setOutcomeModalOpen(false)}>取消</Button>
              <Button type="primary" loading={submittingOutcome} onClick={submitOutcomeVerification}>
                提交归因验证（幂等）
              </Button>
            </Space>
          )
        }
      >
        {outcomeLoading ? (
          <Typography.Paragraph>正在加载执行归因记录...</Typography.Paragraph>
        ) : outcomeRecord ? (
          <Space direction="vertical" size={14} style={{ width: "100%" }}>
            <Alert
              type={
                outcomeRecord.verdict === "EFFECTIVE_CONFIRMED"
                  ? "success"
                  : outcomeRecord.verdict === "DEGRADED_REVIEW_REQUIRED"
                    ? "error"
                    : "warning"
              }
              showIcon
              message={
                <Space>
                  <Tag color={verdictMeta[outcomeRecord.verdict]?.color}>
                    {verdictMeta[outcomeRecord.verdict]?.label || outcomeRecord.verdict}
                  </Tag>
                  <span>{confoundingLabel[outcomeRecord.confounding_control.status] || outcomeRecord.confounding_control.status}</span>
                </Space>
              }
              description={`执行动作：${outcomeRecord.executed_action}`}
            />
            <Row gutter={12}>
              <Col span={12}>
                <Card size="small" title="建议阶段预测口径（Predicted）">
                  <Statistic title="预测降煤耗 (g/kWh)" value={outcomeRecord.predicted.coal_rate_drop_g_kwh} />
                  <Statistic style={{ marginTop: 8 }} title="预测折合日省 (元/日)" value={outcomeRecord.predicted.saving_yuan_day} precision={2} />
                </Card>
              </Col>
              <Col span={12}>
                <Card size="small" title="执行后正平衡实测与归因（Measured）">
                  <Statistic
                    title="实测煤耗降幅 (g/kWh)"
                    value={outcomeRecord.measured.coal_rate_drop_g_kwh}
                    valueStyle={{ color: outcomeRecord.measured.coal_rate_drop_g_kwh >= 0 ? "#389e0d" : "#cf1322" }}
                  />
                  <Statistic
                    style={{ marginTop: 8 }}
                    title="归因实测日省 (元/日，干扰超限强制置 0)"
                    value={outcomeRecord.measured.attributed_saving_yuan_day}
                    precision={2}
                  />
                </Card>
              </Col>
            </Row>
            <Descriptions size="small" bordered column={2}>
              <Descriptions.Item label="负荷漂移率">{outcomeRecord.confounding_control.load_drift_pct}%</Descriptions.Item>
              <Descriptions.Item label="入炉热值漂移率">{outcomeRecord.confounding_control.coal_lhv_drift_pct}%</Descriptions.Item>
              <Descriptions.Item label="实测氧量变化">{outcomeRecord.confounding_control.o2_actual_delta}%</Descriptions.Item>
              <Descriptions.Item label="预测误差 (实测-预测)">{outcomeRecord.measured.prediction_error_g_kwh} g/kWh</Descriptions.Item>
              <Descriptions.Item label="未剔除干扰毛收益">{outcomeRecord.evidence.unadjusted_raw_saving_yuan_day} 元/日</Descriptions.Item>
              <Descriptions.Item label="登记人与请求幂等号">{outcomeRecord.created_by} / {outcomeRecord.request_id.slice(0, 8)}...</Descriptions.Item>
              <Descriptions.Item label="复盘备注" span={2}>{outcomeRecord.review_notes || "无"}</Descriptions.Item>
            </Descriptions>
          </Space>
        ) : (
          <Form form={form} layout="vertical">
            <Alert
              type="info"
              showIcon
              style={{ marginBottom: 12 }}
              message="请选择同一机组执行前、后两条单调递增工况快照；若负荷或煤质热值漂移超出容差，归因实测收益将自动置 0。"
            />
            <Row gutter={12}>
              <Col span={12}>
                <Form.Item name="baseline_snapshot_id" label="执行前基准快照" rules={[{ required: true, message: "请选择执行前快照" }]}>
                  <Select
                    options={snapshots.map((s) => ({
                      value: s.id,
                      label: `#${s.id} | ${dayjs(s.ts).format("MM-DD HH:mm")} | ${s.load_mw}MW | O2 ${s.flue_o2}% | LHV ${s.coal_lhv}`,
                    }))}
                  />
                </Form.Item>
              </Col>
              <Col span={12}>
                <Form.Item name="post_snapshot_id" label="执行后对照快照" rules={[{ required: true, message: "请选择执行后快照" }]}>
                  <Select
                    options={snapshots.map((s) => ({
                      value: s.id,
                      label: `#${s.id} | ${dayjs(s.ts).format("MM-DD HH:mm")} | ${s.load_mw}MW | O2 ${s.flue_o2}% | LHV ${s.coal_lhv}`,
                    }))}
                  />
                </Form.Item>
              </Col>
            </Row>
            <Form.Item name="executed_action" label="实际执行操作说明" rules={[{ required: true, message: "请填写实际执行操作" }]}>
              <Input.TextArea rows={2} maxLength={300} />
            </Form.Item>
            <Row gutter={12}>
              <Col span={8}>
                <Form.Item name="executed_at" label="执行时间 (ISO UTC)" rules={[{ required: true }]}>
                  <Input />
                </Form.Item>
              </Col>
              <Col span={8}>
                <Form.Item name="max_load_drift_pct" label="负荷漂移容差 (%)" rules={[{ required: true }]}>
                  <InputNumber min={0.5} max={20} step={0.5} style={{ width: "100%" }} />
                </Form.Item>
              </Col>
              <Col span={8}>
                <Form.Item name="max_coal_lhv_drift_pct" label="热值漂移容差 (%)" rules={[{ required: true }]}>
                  <InputNumber min={0.5} max={20} step={0.5} style={{ width: "100%" }} />
                </Form.Item>
              </Col>
            </Row>
            <Form.Item name="review_notes" label="复盘备注">
              <Input.TextArea rows={2} maxLength={500} placeholder="记录工况波动、配风执行情况或劣化复盘结论" />
            </Form.Item>
          </Form>
        )}
      </Modal>
    </div>
  );
}
