// Kontrol: beban yang sama, tapi ke server yang jelas bukan bottleneck.
//
// Semua pengukuran sejauh ini menembak propensity_api, jadi setiap angka
// buruk selalu bisa dibantah dengan "mungkin aplikasinya". Skrip ini
// menembak nginx yang menyajikan halaman statis - tidak ada Python, tidak
// ada snapshot, tidak ada numpy. Yang tersisa hanyalah jalur jaringan
// container dan tumpukan kernel di bawahnya.
//
// Profil bebannya identik dengan k6_propensity.js supaya angkanya bisa
// disandingkan langsung.
//
//   docker compose --profile baseline up -d nginx-baseline
//   docker compose --profile baseline run --rm k6-baseline
//
// Cara baca:
//
//   nginx puluhan ribu rps, API ~1.300  -> jalur jaringan sehat, masalahnya
//                                          benar-benar di proses API
//   nginx JUGA mentok ~1.300 rps        -> aplikasi tidak terlibat sama
//                                          sekali; yang mentok adalah mesin
//                                          atau jalur jaringannya
//
// Kemungkinan kedua itu yang paling berharga: ia mengeluarkan kode Anda dari
// daftar tersangka tanpa perlu tafsiran.

import http from 'k6/http';
import { check, sleep } from 'k6';

const VUS       = parseInt(__ENV.VUS || '2500');
const RAMP_RATE = parseInt(__ENV.RAMP_RATE || '100');
const DURATION  = __ENV.DURATION || '120s';
const THINK_MIN = parseFloat(__ENV.THINK_MIN || '0.1');
const THINK_MAX = parseFloat(__ENV.THINK_MAX || '0.5');
const TARGET    = __ENV.TARGET || 'http://nginx-baseline';

export const options = {
  scenarios: {
    baseline: {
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
    // Sama seperti k6_propensity.js: ambang yang tidak mungkin dilanggar,
    // dipasang supaya pecahan waktunya ikut tercetak di summary ringkas.
    http_req_blocked: ['p(99)<3600000'],
    http_req_connecting: ['p(99)<3600000'],
    http_req_sending: ['p(99)<3600000'],
    http_req_waiting: ['p(99)<3600000'],
    http_req_receiving: ['p(99)<3600000'],
  },
};

export default function () {
  const res = http.get(TARGET + '/');
  check(res, { 'status 200': (r) => r.status === 200 });
  sleep(THINK_MIN + Math.random() * (THINK_MAX - THINK_MIN));
}
