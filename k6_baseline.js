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
// PENTING soal angka yang diharapkan. Dengan 2500 VU dan think time 0,3
// detik, beban yang DITAWARKAN dibatasi aritmetika, bukan kecepatan server:
//
//   2500 / (0,3 + latency) ~= 8.200 rps
//
// Jadi nginx tidak akan pernah menunjukkan puluhan ribu rps pada profil ini,
// seberapa cepat pun ia. Yang dicari bukan angka besar, melainkan apakah ia
// MENCAPAI PLAFON yang sama seperti di mesin sehat.
//
// Cara baca:
//
//   nginx ~7.000-8.200 rps, API ~1.300  -> jalur jaringan sehat, masalahnya
//                                          benar-benar di proses API
//   nginx JUGA mentok ~1.300 rps        -> aplikasi tidak terlibat sama
//                                          sekali; yang mentok adalah mesin
//                                          atau jalur jaringannya
//
// Kemungkinan kedua itu yang paling berharga: ia mengeluarkan kode Anda dari
// daftar tersangka tanpa perlu tafsiran.
//
// Untuk mengukur KAPASITAS SEBENARNYA (bukan plafon beban), jalankan tanpa
// think time dengan VU sedikit - di situ mesin sehat memang tembus puluhan
// ribu rps dan selisih antar mesin jadi paling kentara:
//
//   VUS=200 THINK_MIN=0 THINK_MAX=0 DURATION=30s \
//     docker compose --profile baseline run --rm k6-baseline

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
