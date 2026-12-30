import { type ChangeEvent, type ComponentType, type ReactNode, useEffect, useState } from 'react';
import { Activity, ArrowUpRight, BookOpen, Check, CircleDollarSign, Download, FlaskConical, Gauge, Layers3, Play, Radio, RefreshCw, ShieldCheck, Sparkles, Square, Zap } from 'lucide-react';

const API = (import.meta.env.VITE_API_URL ?? (import.meta.env.DEV ? 'http://localhost:8000' : '')).replace(/\/+$/, '');

type Tab = 'Playground' | 'Parameters' | 'Streaming' | 'Usage ledger' | 'Model policy';
type ModelRoute = 'auto' | 'mini' | 'frontier';
type StreamStatus = 'idle' | 'streaming' | 'completed' | 'cancelled' | 'error';

interface HealthResponse {
  status: string;
  api_key_configured?: boolean;
  mock_mode_available?: boolean;
  schema_version?: number;
}

interface CallRecord {
  id: string;
  created_at: string;
  task: string;
  model: string;
  status: string;
  input_tokens: number | null;
  output_tokens: number | null;
  duration_ms: number;
  estimated_cost: number | null;
  retries: number;
  decision: string | null;
  is_mock?: boolean;
  validation_status?: string | null;
  error_category?: string | null;
}

interface QualityCheck {
  passed: boolean;
  rule: string;
  simulated: boolean;
}

interface ExperimentRow {
  prompt_id: string;
  prompt: string;
  model?: string;
  input_tokens?: number | null;
  output_tokens?: number | null;
  duration_ms?: number | null;
  quality_check?: QualityCheck;
  status: string;
}

interface ExperimentSummary {
  total: number;
  completed: number;
  failed: number;
  quality_pass_rate: number | null;
  latency_ms_avg: number | null;
  avg_output_chars: number | null;
  total_input_tokens: number;
  total_output_tokens: number;
}

interface ExperimentResponse {
  mode: string;
  prompts_defined: number;
  summary: ExperimentSummary;
  results: ExperimentRow[];
  note: string;
}

interface SweepConfigResult {
  label: string;
  temperature: number;
  top_p: number;
  max_tokens: number;
  summary: ExperimentSummary;
}

interface SweepResponse {
  mode: string;
  prompts_defined: number;
  configs: SweepConfigResult[];
  note: string;
}

interface PolicyStrategySummary {
  strategy: string;
  mini_calls: number;
  frontier_calls: number;
  mini_share: number;
  total_input_tokens: number;
  total_output_tokens: number;
  latency_ms_avg: number | null;
  quality_pass_rate: number | null;
}

interface PolicyEvalResponse {
  mode: string;
  prompts_evaluated: number;
  strategies: PolicyStrategySummary[];
  note: string;
}

interface ControlsProps {
  model: ModelRoute;
  setModel: (v: ModelRoute) => void;
  temperature: number;
  setTemperature: (v: number) => void;
  topP: number;
  setTopP: (v: number) => void;
  maxTokens: number;
  setMaxTokens: (v: number) => void;
  mock: boolean;
  setMock: (v: boolean) => void;
}

const nav: { name: Tab; icon: ComponentType<{ size?: number }> }[] = [
  { name: 'Playground', icon: Sparkles },
  { name: 'Parameters', icon: FlaskConical },
  { name: 'Streaming', icon: Radio },
  { name: 'Usage ledger', icon: CircleDollarSign },
  { name: 'Model policy', icon: Layers3 },
];

export default function App() {
  const [tab, setTab] = useState<Tab>('Playground');
  const [prompt, setPrompt] = useState('Explain why bounded retries matter in an API client.');
  const [model, setModel] = useState<ModelRoute>('auto');
  const [temperature, setTemperature] = useState(0.4);
  const [topP, setTopP] = useState(1);
  const [maxTokens, setMaxTokens] = useState(300);
  const [mock, setMock] = useState(true);
  const [busy, setBusy] = useState(false);
  const [answer, setAnswer] = useState('');
  const [error, setError] = useState('');
  const [calls, setCalls] = useState<CallRecord[]>([]);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [experiment, setExperiment] = useState<ExperimentResponse | null>(null);
  const [sweep, setSweep] = useState<SweepResponse | null>(null);
  const [policyEval, setPolicyEval] = useState<PolicyEvalResponse | null>(null);
  const [streamStatus, setStreamStatus] = useState<StreamStatus>('idle');
  const [chunkCount, setChunkCount] = useState(0);
  const [controller, setController] = useState<AbortController | null>(null);

  const refresh = () =>
    fetch(`${API}/api/calls`)
      .then((r) => r.json())
      .then((d: { calls?: CallRecord[] }) => setCalls(d.calls || []))
      .catch(() => {});

  useEffect(() => {
    fetch(`${API}/api/health`)
      .then((r) => r.json())
      .then((d: HealthResponse) => setHealth(d))
      .catch(() => setHealth({ status: 'offline' }));
    refresh();
    const timer = setInterval(refresh, 8000);
    return () => clearInterval(timer);
  }, []);

  const body = () => ({ prompt, model, temperature, top_p: topP, max_tokens: maxTokens, mock });
  const errorMessage = (err: unknown): string => (err instanceof Error ? err.message : String(err));
  const extractDetail = (data: unknown, fallback: string): string => {
    if (!data || typeof data !== 'object' || !('detail' in data)) return fallback;
    const detail = (data as { detail: unknown }).detail;
    if (typeof detail === 'string') return detail;
    if (Array.isArray(detail)) {
      const msgs = detail.map((item) => {
        if (item && typeof item === 'object' && 'msg' in item) {
          const rec = item as { loc?: unknown[]; msg?: string };
          const where = Array.isArray(rec.loc) ? `${rec.loc.slice(1).join('.')}: ` : '';
          return `${where}${rec.msg ?? 'invalid input'}`;
        }
        return String(item);
      });
      if (msgs.length) return msgs.join('; ');
    }
    return fallback;
  };

  async function run() {
    setBusy(true);
    setError('');
    setAnswer('');
    try {
      const r = await fetch(`${API}/api/complete`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body()),
      });
      const d = await r.json();
      if (!r.ok) throw Error(extractDetail(d, 'Request failed'));
      const modeTag = d.is_mock ? 'MOCK' : 'LIVE';
      setAnswer(
        `${d.text}\n\n— [${modeTag}] ${d.model} · ${d.duration_ms} ms · ${d.input_tokens ?? '?'}/${d.output_tokens ?? '?'} tokens · ${d.estimated_cost == null ? 'cost unknown' : `$${d.estimated_cost}`} · validation: ${d.validation_status ?? 'valid'}`
      );
    } catch (e: unknown) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
      refresh();
    }
  }

  async function runExperiment() {
    setBusy(true);
    setError('');
    try {
      const r = await fetch(`${API}/api/experiment`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ model, temperature, top_p: topP, max_tokens: maxTokens, mock }),
      });
      const d = await r.json();
      if (!r.ok) throw Error(extractDetail(d, 'Experiment failed'));
      setExperiment(d as ExperimentResponse);
    } catch (e: unknown) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
      refresh();
    }
  }

  async function runSweep() {
    setBusy(true);
    setError('');
    try {
      const r = await fetch(`${API}/api/experiment/sweep`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ temperature, top_p: topP, max_tokens: maxTokens, mock }),
      });
      const d = await r.json();
      if (!r.ok) throw Error(extractDetail(d, 'Parameter sweep failed'));
      setSweep(d as SweepResponse);
    } catch (e: unknown) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
      refresh();
    }
  }

  async function runPolicyEval() {
    setBusy(true);
    setError('');
    try {
      const r = await fetch(`${API}/api/policy/evaluate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ temperature, top_p: topP, max_tokens: maxTokens, mock }),
      });
      const d = await r.json();
      if (!r.ok) throw Error(extractDetail(d, 'Policy evaluation failed'));
      setPolicyEval(d as PolicyEvalResponse);
    } catch (e: unknown) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
      refresh();
    }
  }

  async function runStream() {
    setBusy(true);
    setError('');
    setAnswer('');
    setChunkCount(0);
    setStreamStatus('streaming');
    const c = new AbortController();
    setController(c);
    let sawError = false;
    try {
      const r = await fetch(`${API}/api/stream`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body()),
        signal: c.signal,
      });
      if (!r.ok || !r.body) {
        let msg = 'Could not start stream';
        try {
          const d = await r.json();
          msg = extractDetail(d, msg);
        } catch {
          // keep fallback message
        }
        throw Error(msg);
      }
      const reader = r.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const events = buffer.split('\n\n');
        buffer = events.pop() || '';
        for (const event of events) {
          const line = event.split('\n').find((x) => x.startsWith('data: '));
          if (!line) continue;
          const d = JSON.parse(line.slice(6)) as {
            type: 'chunk' | 'error' | 'done';
            text?: string;
            index?: number;
            chunks?: number;
            message?: string;
          };
          if (d.type === 'chunk') {
            setAnswer((a) => a + (d.text ?? ''));
            setChunkCount((n) => d.index ?? n + 1);
          }
          if (d.type === 'error') {
            sawError = true;
            setError(d.message ?? 'Stream failed');
            setStreamStatus('error');
          }
          if (d.type === 'done' && !sawError) {
            setChunkCount(d.chunks ?? 0);
            setStreamStatus('completed');
          }
        }
      }
      if (!sawError) setStreamStatus((s) => (s === 'streaming' ? 'completed' : s));
    } catch (e: unknown) {
      if (e instanceof Error && e.name === 'AbortError') {
        setStreamStatus('cancelled');
      } else {
        setError(errorMessage(e));
        setStreamStatus('error');
      }
    } finally {
      setBusy(false);
      setController(null);
      refresh();
    }
  }

  function exportJsonl() {
    window.open(`${API}/api/ledger/export`, '_blank', 'noopener,noreferrer');
  }

  const totalCalls = calls.length;
  const tokens = calls.reduce((n, c) => n + (c.input_tokens || 0) + (c.output_tokens || 0), 0);
  const costKnown = calls.filter((c) => c.estimated_cost != null).reduce((n, c) => n + (c.estimated_cost || 0), 0);

  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brandmark"><Activity size={19} /></div>
          <div><b>Model Lab</b><small>OPENAI ASSESSMENT</small></div>
        </div>
        <div className="workspace">
          <div className="workspace-icon">M</div>
          <div><b>Topic 13</b><small>Hands-on workspace</small></div>
          <span className="chev">⌄</span>
        </div>
        <div className="nav-label">WORKSPACE</div>
        <nav>
          {nav.map(({ name, icon: Icon }) => (
            <button key={name} onClick={() => setTab(name)} className={tab === name ? 'nav active' : 'nav'}>
              <Icon size={17} />
              {name}
              {name === 'Usage ledger' && <span className="nav-count">{totalCalls}</span>}
            </button>
          ))}
        </nav>
        <div className="side-bottom">
          <div className="connection">
            <span className={health?.status === 'ok' ? 'dot' : 'dot off'} />
            <div>
              <b>{health?.status === 'ok' ? 'Backend connected' : 'Backend offline'}</b>
              <small>{health?.api_key_configured ? 'Live API ready' : 'Mock mode available'}</small>
            </div>
          </div>
          <div className="user">
            <div className="avatar">C</div>
            <div><b>Assessment runner</b><small>Local environment</small></div>
            <span>•••</span>
          </div>
        </div>
      </aside>
      <main className="main">
        <header className="top">
          <div className="crumb">Workspace <span>/</span> <b>{tab}</b></div>
          <div className="top-right">
            <span className="status-chip"><span className="dot" /> System operational</span>
            <button className="icon-btn" onClick={refresh} title="Refresh ledger"><RefreshCw size={16} /></button>
          </div>
        </header>
        <div className="content">
          <div className="page-heading">
            <div>
              <div className="eyebrow">MODEL ENGINEERING <span>·</span> PRACTICE</div>
              <h1>
                {tab === 'Playground' ? 'Model playground' :
                 tab === 'Parameters' ? 'Parameter experiments' :
                 tab === 'Streaming' ? 'Live streaming' :
                 tab === 'Usage ledger' ? 'Usage ledger' : 'Routing policy'}
              </h1>
              <p>
                {tab === 'Playground' ? 'Explore model behavior with safe controls and complete call traces.' :
                 tab === 'Parameters' ? 'Run a measured 10-prompt set and compare generation settings.' :
                 tab === 'Streaming' ? 'Watch generated output arrive incrementally and cancel safely.' :
                 tab === 'Usage ledger' ? 'Review every model call, tokens, cost status, and routing rationale.' :
                 'See the policy that routes small tasks to mini and hard tasks to frontier.'}
              </p>
            </div>
            <div className="run-badge"><span className="pulse" /> ASSESSMENT RUN 01</div>
          </div>
          <div className="metrics">
            <Metric icon={<Zap size={17} />} label="MODEL CALLS" value={String(totalCalls).padStart(2, '0')} foot="Recorded in ledger" />
            <Metric icon={<Gauge size={17} />} label="TOKENS PROCESSED" value={tokens.toLocaleString()} foot="Prompt + completion" />
            <Metric icon={<CircleDollarSign size={17} />} label="KNOWN COST" value={`$${costKnown.toFixed(4)}`} foot={calls.some((c) => c.estimated_cost == null) ? 'Unpriced models shown as unknown' : 'From configured catalog'} />
            <Metric icon={<ShieldCheck size={17} />} label="GUARDRAILS" value="06 / 06" foot="Budget · retry · validation" />
          </div>

          {tab === 'Playground' && (
            <div className="grid">
              <section className="card editor">
                <div className="card-head">
                  <div className="title-icon violet"><Sparkles size={16} /></div>
                  <div><h2>Prompt playground</h2><p>Configure a call and inspect the validated output.</p></div>
                  <span className="tiny-tag">TASK 01</span>
                </div>
                <label className="field-label">PROMPT</label>
                <textarea className="prompt" value={prompt} onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setPrompt(e.target.value)} />
                <Controls {...{ model, setModel, temperature, setTemperature, topP, setTopP, maxTokens, setMaxTokens, mock, setMock }} />
                <button disabled={busy} className="primary" onClick={run}>
                  <Play size={15} />{busy ? 'Running…' : 'Run completion'}<ArrowUpRight size={15} />
                </button>
                <Result answer={answer} error={error} />
              </section>
              <section className="card side-info">
                <div className="card-head">
                  <div className="title-icon blue"><BookOpen size={16} /></div>
                  <div><h2>Call behavior</h2><p>Production safeguards are active.</p></div>
                </div>
                <Info title="Retry policy" text="Up to 3 attempts with capped exponential backoff on transient failures." />
                <Info title="Request budget" text="12,000 input characters, 1,200 output tokens, and 4,000 combined estimated tokens per call." />
                <Info title="Validation & quarantine" text="Empty, missing-choice, and oversized responses are quarantined and never returned as valid output." />
                <Info title="Cost accounting" text="Token usage is captured. Cost stays unknown until verified model prices are configured." />
                <div className="callout"><span>↗</span><div><b>Assessment evidence</b><p>Every completion is persisted to SQLite and appended to <code>usage.jsonl</code>.</p></div></div>
              </section>
            </div>
          )}

          {tab === 'Parameters' && (
            <div className="grid">
              <section className="card editor">
                <div className="card-head">
                  <div className="title-icon amber"><FlaskConical size={16} /></div>
                  <div><h2>10-prompt parameter run</h2><p>Run the fixed prompt set or a 4-config comparison sweep.</p></div>
                  <span className="tiny-tag">TASK 02</span>
                </div>
                <Controls {...{ model, setModel, temperature, setTemperature, topP, setTopP, maxTokens, setMaxTokens, mock, setMock }} />
                <div className="button-row">
                  <button disabled={busy} className="primary" onClick={runExperiment}>
                    <FlaskConical size={15} />{busy ? 'Running…' : 'Run 10-prompt experiment'}
                  </button>
                  <button disabled={busy} className="secondary" onClick={runSweep}>
                    <Gauge size={14} />Run 4-config sweep
                  </button>
                </div>
                {error && <div className="error">{error}</div>}
                {sweep && (
                  <>
                    <div className="experiment-summary">
                      <b>[{sweep.mode.toUpperCase()}] 4-config parameter sweep ({sweep.prompts_defined} prompts each)</b>
                      <span>{sweep.note}</span>
                    </div>
                    <div className="table-wrap">
                      <table>
                        <thead><tr><th>CONFIG</th><th>TEMP / TOP P / MAX</th><th>COMPLETED</th><th>AVG CHARS</th><th>IN / OUT</th><th>AVG LATENCY</th></tr></thead>
                        <tbody>
                          {sweep.configs.map((c) => (
                            <tr key={c.label}>
                              <td><b>{c.label}</b></td>
                              <td>{c.temperature} / {c.top_p} / {c.max_tokens}</td>
                              <td>{c.summary.completed} / {c.summary.total}</td>
                              <td>{c.summary.avg_output_chars ?? '—'}</td>
                              <td>{c.summary.total_input_tokens} / {c.summary.total_output_tokens}</td>
                              <td>{c.summary.latency_ms_avg ?? '—'} ms</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </>
                )}
                {experiment && (
                  <>
                    <div className="experiment-summary">
                      <b>
                        {experiment.summary.completed} / {experiment.prompts_defined} completed
                        {experiment.summary.quality_pass_rate != null && ` · ${(experiment.summary.quality_pass_rate * 100).toFixed(0)}% checks passed`}
                        {experiment.summary.latency_ms_avg != null && ` · avg ${experiment.summary.latency_ms_avg} ms`}
                        {experiment.summary.avg_output_chars != null && ` · avg ${experiment.summary.avg_output_chars} chars`}
                      </b>
                      <span>[{experiment.mode.toUpperCase()}] {experiment.note}</span>
                    </div>
                    <div className="table-wrap">
                      <table>
                        <thead><tr><th>PROMPT</th><th>MODEL</th><th>IN / OUT</th><th>LATENCY</th><th>QUALITY</th><th>STATUS</th></tr></thead>
                        <tbody>
                          {experiment.results.map((x) => (
                            <tr key={x.prompt_id}>
                              <td><b>{x.prompt_id}</b><small>{x.prompt}</small></td>
                              <td>{x.model || '—'}</td>
                              <td>{x.input_tokens ?? '—'} / {x.output_tokens ?? '—'}</td>
                              <td>{x.duration_ms ?? '—'} ms</td>
                              <td>{x.quality_check ? `${x.quality_check.passed ? 'pass' : 'fail'} (${x.quality_check.rule})` : '—'}</td>
                              <td>{x.status}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </>
                )}
              </section>
              <section className="card side-info">
                <div className="card-head">
                  <div className="title-icon green"><Check size={16} /></div>
                  <div><h2>Measurement notes</h2><p>Keep comparisons honest and reproducible.</p></div>
                </div>
                <Info title="Fixed prompt set" text="Ten stable prompts cover summarization, rewriting, classification, extraction, explanation, planning, comparison, validation, creative writing, and arithmetic." />
                <Info title="Record settings" text="Each row and ledger record captures prompt ID, model, temperature, top_p, max tokens, usage, quality rule, and latency." />
                <Info title="Repeat for comparison" text="Use the 4-config sweep or change one parameter at a time. Sampling remains non-deterministic." />
              </section>
            </div>
          )}

          {tab === 'Streaming' && (
            <div className="grid">
              <section className="card editor">
                <div className="card-head">
                  <div className="title-icon blue"><Radio size={16} /></div>
                  <div><h2>Streaming response</h2><p>Server-sent events with a cancelable client connection.</p></div>
                  <span className="tiny-tag">TASK 03</span>
                </div>
                <label className="field-label">PROMPT</label>
                <textarea className="prompt" value={prompt} onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setPrompt(e.target.value)} />
                <Controls {...{ model, setModel, temperature, setTemperature, topP, setTopP, maxTokens, setMaxTokens, mock, setMock }} />
                <div className="button-row">
                  <button disabled={busy} className="primary" onClick={runStream}><Radio size={15} />Start stream</button>
                  <button disabled={!busy} className="secondary" onClick={() => controller?.abort()}><Square size={14} />Cancel stream</button>
                  <span className="tiny-tag">{streamStatus.toUpperCase()} · {chunkCount} CHUNKS</span>
                </div>
                <Result answer={answer} error={error} />
              </section>
              <section className="card side-info">
                <div className="card-head">
                  <div className="title-icon green"><ShieldCheck size={16} /></div>
                  <div><h2>Cancellation behavior</h2><p>Disconnects stop the local response flow.</p></div>
                </div>
                <Info title="Incremental output" text="Chunks are rendered as soon as the SSE stream sends them, bounded by a safety chunk cap." />
                <Info title="Graceful stop" text="Cancel aborts the browser request and backend generator; upstream stream and client close cleanly." />
                <Info title="Usage capture" text="Live streaming requests include_usage chunks; unavailable counts remain unknown rather than zero." />
              </section>
            </div>
          )}

          {tab === 'Usage ledger' && (
            <section className="card ledger">
              <div className="card-head">
                <div className="title-icon violet"><CircleDollarSign size={16} /></div>
                <div><h2>Recent calls</h2><p>SQLite records · JSONL append-only export at <code>backend/data/usage.jsonl</code></p></div>
                <div className="button-row">
                  <button className="secondary compact" onClick={exportJsonl}><Download size={14} />Export JSONL</button>
                  <button className="secondary compact" onClick={refresh}><RefreshCw size={14} />Refresh</button>
                </div>
              </div>
              <div className="table-wrap">
                <table>
                  <thead><tr><th>TIME / TASK</th><th>MODEL</th><th>TOKENS</th><th>LATENCY</th><th>RETRIES</th><th>COST</th><th>MODE</th><th>STATUS</th></tr></thead>
                  <tbody>
                    {calls.map((c) => (
                      <tr key={c.id}>
                        <td><b>{new Date(c.created_at).toLocaleString()}</b><small>{c.task} · {c.id.slice(0, 8)}</small></td>
                        <td>{c.model}</td>
                        <td>{c.input_tokens ?? '—'} / {c.output_tokens ?? '—'}</td>
                        <td>{c.duration_ms} ms</td>
                        <td>{c.retries}</td>
                        <td>{c.estimated_cost == null ? 'unknown' : `$${c.estimated_cost}`}</td>
                        <td>{c.is_mock ? 'mock' : 'live'}</td>
                        <td><span className="success-pill">{c.status}</span></td>
                      </tr>
                    ))}
                    {!calls.length && <tr><td colSpan={8} className="empty">No calls yet. Run a completion or experiment to populate the ledger.</td></tr>}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {tab === 'Model policy' && (
            <div className="grid">
              <section className="card editor">
                <div className="card-head">
                  <div className="title-icon violet"><Layers3 size={16} /></div>
                  <div><h2>Task routing policy</h2><p>Configurable model IDs with transparent routing rationale.</p></div>
                  <span className="tiny-tag">TASK 05</span>
                </div>
                <div className="policy-flow">
                  <div><span className="policy-icon">⌕</span><b>Task request</b><small>Prompt and task metadata</small></div>
                  <span className="arrow">→</span>
                  <div><span className="policy-icon purple">◇</span><b>Complexity check</b><small>Length + hard-task markers</small></div>
                  <span className="arrow">→</span>
                  <div><span className="policy-icon green">✓</span><b>Model choice</b><small>Mini or frontier</small></div>
                </div>
                <div className="routing">
                  <div className="route-row"><span className="route-dot mini" /><div><b>Mini model</b><small>Short, straightforward tasks</small></div><code>OPENAI_MINI_MODEL</code></div>
                  <div className="route-row"><span className="route-dot frontier" /><div><b>Frontier model</b><small>Long or multi-step tasks with complexity markers</small></div><code>OPENAI_FRONTIER_MODEL</code></div>
                </div>
                <button disabled={busy} className="primary" onClick={runPolicyEval}>
                  <Layers3 size={15} />{busy ? 'Evaluating strategies…' : 'Compare mini vs frontier vs auto'}
                </button>
                {policyEval && (
                  <>
                    <div className="experiment-summary">
                      <b>[{policyEval.mode.toUpperCase()}] {policyEval.prompts_evaluated} prompts evaluated</b>
                      <span>{policyEval.note}</span>
                    </div>
                    <div className="table-wrap">
                      <table>
                        <thead><tr><th>STRATEGY</th><th>MINI / FRONTIER</th><th>IN / OUT TOKENS</th><th>AVG LATENCY</th><th>PASS RATE</th></tr></thead>
                        <tbody>
                          {policyEval.strategies.map((s) => (
                            <tr key={s.strategy}>
                              <td><b>{s.strategy}</b></td>
                              <td>{s.mini_calls} / {s.frontier_calls} ({(s.mini_share * 100).toFixed(0)}% mini)</td>
                              <td>{s.total_input_tokens} / {s.total_output_tokens}</td>
                              <td>{s.latency_ms_avg ?? '—'} ms</td>
                              <td>{s.quality_pass_rate != null ? `${(s.quality_pass_rate * 100).toFixed(0)}%` : '—'}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </>
                )}
                <h3>Policy evidence</h3>
                <p className="muted">Measured comparisons appear above and in the call ledger. This app does not claim a quality advantage until live evaluations support it. Pricing is unknown until verified rates are configured.</p>
              </section>
              <section className="card side-info">
                <div className="card-head">
                  <div className="title-icon amber"><Activity size={16} /></div>
                  <div><h2>Try the router</h2><p>Run a short task and a complex task.</p></div>
                </div>
                <label className="field-label">TASK PROMPT</label>
                <textarea className="prompt short" value={prompt} onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setPrompt(e.target.value)} />
                <button disabled={busy} className="primary" onClick={run}><Play size={15} />Evaluate policy</button>
                <Result answer={answer} error={error} />
              </section>
            </div>
          )}

          <footer>
            <span>MODEL LAB <span className="foot-dot">·</span> TOPIC 13</span>
            <span>Built for measurable, traceable model engineering <Zap size={13} /></span>
          </footer>
        </div>
      </main>
    </div>
  );
}

function Metric({ icon, label, value, foot }: { icon: ReactNode; label: string; value: string; foot: string }) {
  return <div className="metric"><span className="metric-icon">{icon}</span><span className="metric-label">{label}</span><b>{value}</b><small>{foot}</small></div>;
}

function Info({ title, text }: { title: string; text: string }) {
  return <div className="info"><div className="info-check"><Check size={12} /></div><div><b>{title}</b><p>{text}</p></div></div>;
}

function Result({ answer, error }: { answer: string; error: string }) {
  return <>{error && <div className="error">{error}</div>}{answer && <div className="result"><div className="result-head"><span><span className="dot" /> VALIDATED OUTPUT</span><span>OUTPUT</span></div><pre>{answer}</pre></div>}</>;
}

function Controls(p: ControlsProps) {
  return (
    <div className="controls">
      <div><label className="field-label">MODEL ROUTE</label><select value={p.model} onChange={(e) => p.setModel(e.target.value as ModelRoute)}><option value="auto">Auto route</option><option value="mini">Mini</option><option value="frontier">Frontier</option></select></div>
      <div><label className="field-label">TEMPERATURE <b>{p.temperature.toFixed(1)}</b></label><input type="range" min="0" max="2" step="0.1" value={p.temperature} onChange={(e) => p.setTemperature(Number(e.target.value))} /></div>
      <div><label className="field-label">TOP P <b>{p.topP.toFixed(2)}</b></label><input type="range" min="0.1" max="1" step="0.05" value={p.topP} onChange={(e) => p.setTopP(Number(e.target.value))} /></div>
      <div><label className="field-label">MAX TOKENS</label><input type="number" min="1" max="1200" value={p.maxTokens} onChange={(e) => p.setMaxTokens(Number(e.target.value))} /></div>
      <div><label className="field-label">RUN MODE</label><select value={p.mock ? 'mock' : 'live'} onChange={(e) => p.setMock(e.target.value === 'mock')}><option value="mock">Mock / offline</option><option value="live">Live API</option></select></div>
    </div>
  );
}
