// Streaming chat completions against the gateway or straight at the fake provider.
//
// The same script measures every path, so client behaviour is identical:
//   gateway, OpenAI upstream:      TARGET_URL=http://gateway:8080/v1/chat/completions MODEL=fake API_KEY=...
//   gateway, Anthropic upstream:   ... MODEL=fake-claude (the gateway translates)
//   direct, OpenAI format:         TARGET_URL=http://fake-provider:8000/v1/chat/completions MODEL=fake-chat
//   direct, Anthropic format:      TARGET_URL=http://fake-provider:8000/v1/messages MODEL=fake-claude FORMAT=anthropic
//
// Load model (EXECUTOR):
//   constant-vus (default)         VUS streams open at all times (closed model)
//   constant-arrival-rate          RATE new streams per second, whatever is in flight
//                                  (open model, for the capacity search)
//
// Metrics (milliseconds; k6 has no sub-millisecond clock, so values are whole ms):
//   ttft_ms     request start → first SSE event carrying content
//   stream_ms   request start → end of stream ([DONE] or message_stop)
//   failed      share of recorded requests that did not complete cleanly
//   completed   recorded requests that completed cleanly
//   req_ms      (RECORD=1 only) one sample per request (TTFT, or time to failure), tagged
//               with its start and end times and outcome, for the chaos test's windows
// Iterations that start during WARMUP_S are run but not recorded.
import sse from 'k6/x/sse';
import exec from 'k6/execution';
import { sleep } from 'k6';
import { Counter, Rate, Trend } from 'k6/metrics';

const TARGET_URL = __ENV.TARGET_URL;
const MODEL = __ENV.MODEL;
const FORMAT = __ENV.FORMAT || 'openai';
const API_KEY = __ENV.API_KEY || '';
const EXECUTOR = __ENV.EXECUTOR || 'constant-vus';
const VUS = parseInt(__ENV.VUS || '50', 10);
const RATE = parseInt(__ENV.RATE || '0', 10);
const WARMUP_S = parseInt(__ENV.WARMUP_S || '30', 10);
const DURATION_S = parseInt(__ENV.DURATION_S || '180', 10);
const PROMPT_TOKENS = parseInt(__ENV.PROMPT_TOKENS || '500', 10);
const MAX_TOKENS = parseInt(__ENV.MAX_TOKENS || '256', 10);
const FAIL_SLEEP_S = parseFloat(__ENV.FAIL_SLEEP_S || '0');
const RECORD = __ENV.RECORD === '1';
const THRESHOLDS = __ENV.THRESHOLDS === '1';
const SUMMARY_PATH = __ENV.SUMMARY_PATH || '/results/k6-summary.json';

const ttft = new Trend('ttft_ms');
const streamTime = new Trend('stream_ms');
const failed = new Rate('failed');
const completed = new Counter('completed');
const perRequest = new Trend('req_ms');

function scenario() {
  const duration = `${WARMUP_S + DURATION_S}s`;
  if (EXECUTOR === 'constant-arrival-rate') {
    // A stream lasts about 2.3 s with the bench profile; leave room for slow ones.
    return {
      executor: 'constant-arrival-rate',
      rate: RATE,
      timeUnit: '1s',
      duration,
      preAllocatedVUs: parseInt(__ENV.PREALLOCATED_VUS || `${RATE * 4}`, 10),
      maxVUs: parseInt(__ENV.MAX_VUS || `${RATE * 10}`, 10),
      gracefulStop: '30s',
    };
  }
  return { executor: 'constant-vus', vus: VUS, duration, gracefulStop: '30s' };
}

export const options = {
  scenarios: { streams: scenario() },
  summaryTrendStats: ['avg', 'min', 'med', 'p(90)', 'p(95)', 'p(99)', 'max', 'count'],
  // The CI smoke test gates on correctness only: CI runners are too noisy for latency.
  thresholds: THRESHOLDS ? { failed: ['rate==0'], completed: ['count>0'] } : {},
};
// Note: xk6-sse opens a fresh HTTP transport per call, so every stream uses a new TCP
// connection. The direct baseline pays the same cost, so it cancels out of the comparison.

// About 4 bytes per token of English-like filler; the unique suffix defeats caching.
const FILLER = 'The quick brown fox jumps over the lazy dog while the gateway routes it. '.repeat(
  Math.ceil((PROMPT_TOKENS * 4) / 72),
).slice(0, PROMPT_TOKENS * 4);

// Cheap string checks instead of JSON.parse per chunk: k6's JS runtime would otherwise
// become the bottleneck at 500 streams.
const WIRE = {
  openai: {
    hasContent: (data) => data.indexOf('"content":"') !== -1 && data.indexOf('"content":""') === -1,
    isEnd: (data) => data === '[DONE]',
    isError: (data) => data.indexOf('"error"') !== -1,
    headers: () => (API_KEY ? { authorization: `Bearer ${API_KEY}` } : {}),
    body: (content) => ({
      model: MODEL,
      stream: true,
      stream_options: { include_usage: true },
      max_tokens: MAX_TOKENS,
      messages: [{ role: 'user', content }],
    }),
  },
  anthropic: {
    hasContent: (data) => data.indexOf('"text_delta"') !== -1,
    isEnd: (data) => data.indexOf('"type":"message_stop"') !== -1,
    isError: (data) => data.indexOf('"type":"error"') !== -1,
    headers: () => ({ 'x-api-key': API_KEY || 'unused', 'anthropic-version': '2026-10-21' }),
    body: (content) => ({
      model: MODEL,
      stream: true,
      max_tokens: MAX_TOKENS,
      messages: [{ role: 'user', content }],
    }),
  },
}[FORMAT];

export function setup() {
  if (!WIRE) throw new Error(`unknown FORMAT ${FORMAT}`);
  return { startedAt: Date.now() };
}

export default function (data) {
  const start = Date.now();
  const recording = start >= data.startedAt + WARMUP_S * 1000;
  const content = `${FILLER} [vu ${exec.vu.idInTest} iter ${exec.vu.iterationInScenario} t ${start}]`;
  const body = JSON.stringify(WIRE.body(content));
  const headers = { 'content-type': 'application/json', ...WIRE.headers() };

  let first = null;
  let done = false;
  let errored = false;
  let response = null;
  try {
    response = sse.open(TARGET_URL, { method: 'POST', body, headers, timeout: '120s' }, (client) => {
      client.on('event', (event) => {
        if (WIRE.isEnd(event.data)) {
          done = true;
          client.close();
          return;
        }
        if (first === null && WIRE.hasContent(event.data)) {
          first = Date.now();
        } else if (WIRE.isError(event.data)) {
          errored = true;
        }
      });
      client.on('error', () => {
        errored = true;
      });
    });
  } catch (e) {
    errored = true; // a refused connection (the chaos test kills the upstream)
  }

  const end = Date.now();
  const ok = response !== null && response.status === 200 && done && !errored && first !== null;
  if (recording) {
    failed.add(!ok);
    if (ok) {
      completed.add(1);
      ttft.add(first - start);
      streamTime.add(end - start);
    }
    if (RECORD) {
      const status = response === null ? 0 : response.status;
      perRequest.add(ok ? first - start : end - start, { ok: ok ? '1' : '0', t0: `${start}`, t1: `${end}`, code: `${status}` });
    }
  }
  // A real client backs off after an error (the OpenAI SDKs wait 0.5 s or more); without
  // this, VUs whose requests fail in a millisecond would flood the gateway.
  if (!ok && FAIL_SLEEP_S > 0) sleep(FAIL_SLEEP_S);
}

export function handleSummary(data) {
  const out = { [SUMMARY_PATH]: JSON.stringify(data, null, 2) };
  if (THRESHOLDS) {
    const count = (name, field) => ((data.metrics[name] || {}).values || {})[field] || 0;
    out.stdout =
      `smoke: ${count('completed', 'count')} streams completed, ${count('failed', 'passes')} failed, ` +
      `TTFT p95 ${Math.round(count('ttft_ms', 'p(95)'))} ms\n`;
  }
  return out;
}
