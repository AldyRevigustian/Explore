// Cross-check for the locust run: same load profile, generated in Go.
//
// Locust is the reference measurement. This exists because locust spends
// roughly a millisecond of Python per request - more than the API spends
// answering it - so on a single machine the generator saturates before the
// service does and its round-trip times absorb its own scheduling delay.
// Running the identical profile from a cheaper generator shows how much of a
// client-side percentile belongs to the API and how much to the harness.

import http from 'k6/http';
import { check, sleep } from 'k6';

const MAX_CUST_ID = parseInt(__ENV.MAX_CUST_ID || '10000000');
const PAYLOAD     = parseInt(__ENV.PAYLOAD || '10');
const PYGROUP_IDS = (__ENV.PYGROUP_IDS || '1,2,3').split(',').map(Number);
const VUS         = parseInt(__ENV.VUS || '2500');
const RAMP_RATE   = parseInt(__ENV.RAMP_RATE || '100');   // users per second
const DURATION    = __ENV.DURATION || '120s';

export const options = {
  scenarios: {
    propensity: {
      executor: 'ramping-vus',
      startVUs: 0,
      stages: [
        { duration: `${Math.ceil(VUS / RAMP_RATE)}s`, target: VUS },
        { duration: DURATION, target: VUS },
      ],
      gracefulRampDown: '0s',
    },
  },
  thresholds: {
    http_req_duration: ['p(95)<100', 'p(99)<100'],
    http_req_failed: ['rate<0.01'],
  },
};

function custNo() {
  // 11 digits, zero padded - the same key shape the loader wrote.
  const n = 1 + Math.floor(Math.random() * MAX_CUST_ID);
  return String(n).padStart(11, '0');
}

export default function () {
  const cust = new Array(PAYLOAD);
  for (let i = 0; i < PAYLOAD; i++) cust[i] = custNo();

  const res = http.post(
    `${__ENV.TARGET || 'http://api:8000'}/propensity`,
    JSON.stringify({
      cust_no: cust,
      pygroup_id: PYGROUP_IDS[Math.floor(Math.random() * PYGROUP_IDS.length)],
    }),
    { headers: { 'Content-Type': 'application/json' } },
  );

  // 503 is deliberate load shedding, not a fault; keep it distinguishable.
  check(res, {
    'status 200': (r) => r.status === 200,
    'not shed':   (r) => r.status !== 503,
  });

  // Matches locust's wait_time = between(0.1, 0.5).
  sleep(0.1 + Math.random() * 0.4);
}
