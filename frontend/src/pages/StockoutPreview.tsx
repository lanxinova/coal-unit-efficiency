import { useRef, useState } from "react";
import { Alert, Button, Card, Form, Input } from "antd";
import { api } from "../api/client";

interface Batch { stockin_id: string; stockin_no: string; quantity_tonnes: string }
interface Mapping { measurement: string; evidence: string }
const conditionsExample = {
  ts: "", load_mw: 560, main_steam_temp: 538, main_steam_press: 16.7,
  reheat_steam_temp: 538, feedwater_temp: 275, flue_gas_temp: 125, flue_o2: 3.6,
  fly_ash_carbon: 2.5, slag_carbon: 5, condenser_vacuum: 4.8, ambient_temp: 20,
  coal_flow_tph: 240, aux_power_mw: 30,
};

export default function StockoutPreview() {
  const [yardText, setYardText] = useState("");
  const [rows, setRows] = useState<Batch[]>([]);
  const [error, setError] = useState("");
  const [result, setResult] = useState("");
  const [busy, setBusy] = useState(false);
  const ids = useRef(new Map<string, string>());
  function requestId(payload: object) {
    const key = JSON.stringify(payload);
    if (!ids.current.has(key)) ids.current.set(key, crypto.randomUUID());
    return ids.current.get(key);
  }
  function selectYard(text: string) {
    setYardText(text);
    setResult("");
    setError("");
    try {
      const yard = JSON.parse(text);
      if (yard.contract_version !== "yard-accounting/v1" || !Array.isArray(yard.fifo) || !yard.fifo.length ||
          !yard.fifo.every((row: Batch) => row && typeof row.stockin_id === "string" &&
            typeof row.stockin_no === "string" && typeof row.quantity_tonnes === "string")) throw Error();
      setRows(yard.fifo);
    } catch {
      setRows([]);
      if (text) setError("请输入完整的煤场出场依据 JSON");
    }
  }
  async function preview(values: { unit: string; start: string; end: string; basis: string; conditions: string; links: Mapping[] }) {
    setBusy(true); setError(""); setResult("");
    try {
      const conditions = JSON.parse(values.conditions);
      const measurements = values.links.map(link => JSON.parse(link.measurement));
      const payload = { yard_accounting: JSON.parse(yardText), unit_mapping: {
        unit_code: values.unit, bunker_window_from: values.start, bunker_window_to: values.end,
        mapping_basis: "operator_declared_bunker_delivery", mapping_evidence: values.basis,
      }};
      const saved = await api.post("/integration/yard-consumption-evidences", {...payload, request_id: requestId(payload)});
      const batchMeasurements = [];
      for (const [i, row] of rows.entries()) {
        const {measurement, time_provenance} = measurements[i];
        const item = {measurement, time_provenance};
        const response = await api.post("/integration/coal-quality-measurements", {...item, request_id: requestId(item)});
        batchMeasurements.push({yard_stockin_id: row.stockin_id, yard_stockin_no: row.stockin_no,
          measurement_evidence_id: response.data.id, batch_mapping_evidence: values.links[i].evidence});
      }
      const response = await api.post("/integration/coal-quality-preview/from-stockout", {
        consumption_evidence_id: saved.data.id, batch_measurements: batchMeasurements, conditions,
      });
      setResult(JSON.stringify(response.data, null, 2));
    } catch (err: any) {
      setError(JSON.stringify(err?.response?.data?.detail ?? err?.message ?? "试算失败"));
    } finally { setBusy(false); }
  }
  const required = [{required:true, whitespace:true}];
  return <Card title="出场煤能效试算">
    <label>煤场出场依据 JSON<Input.TextArea rows={4} value={yardText} onChange={e => selectYard(e.target.value)}/></label>
    <Form key={yardText} layout="vertical" initialValues={{conditions: JSON.stringify(conditionsExample,null,2)}} onFinish={preview} onValuesChange={() => setResult("")}>
      <Form.Item label="机组编码" name="unit" rules={required}><Input/></Form.Item>
      <Form.Item label="供煤窗口起点（含时区）" name="start" rules={required}><Input/></Form.Item>
      <Form.Item label="供煤窗口终点（含时区）" name="end" rules={required}><Input/></Form.Item>
      <Form.Item label="出场单与机组关联依据" name="basis" rules={required}><Input/></Form.Item>
      {rows.map((row,i) => <Card key={row.stockin_id} title={row.stockin_no+" · "+row.quantity_tonnes+" 吨"}>
        <Form.Item label="化验依据 JSON" name={["links",i,"measurement"]} rules={required}><Input.TextArea rows={3}/></Form.Item>
        <Form.Item label="批次关联依据" name={["links",i,"evidence"]} rules={required}><Input/></Form.Item>
      </Card>)}
      <Form.Item label="试算工况 JSON（按实际场景填写时间和参数）" name="conditions" rules={required}><Input.TextArea rows={6}/></Form.Item>
      <Button htmlType="submit" type="primary" loading={busy} disabled={!rows.length}>保存依据并试算</Button>
    </Form>
    {error && <Alert type="error" message={error}/>}
    {result && <Input.TextArea aria-label="试算结果" readOnly rows={12} value={result}/>}
  </Card>;
}
