// Teste de carga do checkout – ambiente de HOMOLOGAÇÃO (planejado para a Sprint 5)
// Execução: k6 run -e BASE=https://hml.raizes.exemplo perf/k6_checkout.js
import http from 'k6/http';
import { check, sleep } from 'k6';

export const options = {
  scenarios: {
    pico_cafe_da_manha: {
      executor: 'ramping-vus',
      stages: [
        { duration: '2m', target: 100 },   // aquecimento
        { duration: '5m', target: 500 },   // RNF: 500 usuários simultâneos
        { duration: '10m', target: 500 },  // sustentação no pico
        { duration: '3m', target: 800 },   // estresse: 160% do pico esperado
        { duration: '2m', target: 0 },     // recuperação
      ],
    },
  },
  thresholds: {
    'http_req_failed': ['rate<0.01'],                            // < 1% de erro
    'http_req_duration{rota:cardapio}': ['p(95)<800'],
    'http_req_duration{rota:pedido}': ['p(95)<1500'],
    'http_req_duration{rota:pagamento}': ['p(95)<2000'],         // RQ-01
    'checks': ['rate>0.99'],
  },
};

const BASE = __ENV.BASE || 'http://localhost:5000';
const UNIDADES = ['REC-01', 'SPO-03'];
const ITENS = ['TAP-CS', 'CUS-RC', 'BOL-MX', 'CAF-CD'];

export default function () {
  const unidade = UNIDADES[Math.floor(Math.random() * UNIDADES.length)];
  const json = { headers: { 'Content-Type': 'application/json' } };

  const cardapio = http.get(`${BASE}/api/v1/unidades/${unidade}/cardapio?canal=TOTEM`, { tags: { rota: 'cardapio' } });
  check(cardapio, { 'cardápio 200': (r) => r.status === 200 });

  const item = ITENS[Math.floor(Math.random() * ITENS.length)];
  const pedido = http.post(`${BASE}/api/v1/pedidos`,
    JSON.stringify({ unidade_id: unidade, canal: 'TOTEM', itens: [{ produto: item, quantidade: 1 }] }),
    { ...json, tags: { rota: 'pedido' } });
  check(pedido, { 'pedido 201': (r) => r.status === 201 });

  if (pedido.status === 201) {
    const pag = http.post(`${BASE}/api/v1/pedidos/${pedido.json('id')}/pagamento`,
      JSON.stringify({ meio: 'PIX', token_pagamento: 'tok_aprovado' }), { ...json, tags: { rota: 'pagamento' } });
    check(pag, { 'pagamento aprovado': (r) => r.status === 200 && r.json('status') === 'PAGO' });
  }
  sleep(Math.random() * 2 + 1); // 1 a 3 s de tempo de reflexão
}
