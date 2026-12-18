"""Ensaio local de carga e estresse da POC (fluxo crítico de checkout).

Sobe a API em um processo separado (servidor WSGI multithread) com o mock de
pagamento respondendo entre 40 e 120 ms, e dispara usuários virtuais (VUs)
que executam o fluxo: consultar cardápio -> criar pedido -> pagar.

ATENÇÃO: é um ensaio de fumaça em notebook/contêiner de 2 vCPUs, útil para
validar o roteiro e comparar versões. A aprovação do RNF de desempenho
(500 usuários simultâneos) é feita com k6 no ambiente de homologação
(ver perf/k6_checkout.js).

Uso: python tools/ensaio_carga.py   ->  evidencias/carga.json e carga.txt
"""
import http.client
import json
import random
import socket
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
EVID = RAIZ / "evidencias"
PORTA = 5055
ETAPAS = [("Carga nominal", 25, 15), ("Pico (horário do café)", 75, 15), ("Estresse", 150, 15)]

SERVIDOR = f"""
import logging, sys
sys.path.insert(0, {str(RAIZ / 'src')!r})
logging.getLogger('werkzeug').setLevel(logging.ERROR)
from werkzeug.serving import make_server
from raizes.api.app import create_app
from raizes.infrastructure.pagamento_mock import GatewayPagamentoMock
app = create_app({{"GATEWAY": GatewayPagamentoMock(latencia_ms=(40, 120)), "ESTOQUE_PADRAO": 10**9}})
make_server("127.0.0.1", {PORTA}, app, threaded=True).serve_forever()
"""


def requisicao(metodo, caminho, corpo=None, token=None):
    conn = http.client.HTTPConnection("127.0.0.1", PORTA, timeout=10)
    cab = {"Content-Type": "application/json"}
    if token:
        cab["Authorization"] = f"Bearer {token}"
    inicio = time.perf_counter()
    try:
        conn.request(metodo, caminho, body=json.dumps(corpo) if corpo is not None else None, headers=cab)
        resp = conn.getresponse()
        dados = resp.read()
        return resp.status, (time.perf_counter() - inicio) * 1000, dados
    except (OSError, http.client.HTTPException):
        return 0, (time.perf_counter() - inicio) * 1000, b""
    finally:
        conn.close()


def usuario_virtual(fim, token, rnd, coleta, lock):
    while time.time() < fim:
        app = rnd.random() < 0.3
        canal = "APP" if app else "TOTEM"
        medidas = []
        s, ms, _ = requisicao("GET", f"/api/v1/unidades/REC-01/cardapio?canal={canal}")
        medidas.append(("GET cardápio", s, ms, 200))
        itens = [{"produto": rnd.choice(["TAP-CS", "CUS-RC", "BOL-MX", "CAF-CD"]), "quantidade": rnd.randint(1, 3)}]
        s, ms, dados = requisicao("POST", "/api/v1/pedidos", {"unidade_id": "REC-01", "canal": canal, "itens": itens},
                                  token if app else None)
        medidas.append(("POST pedido", s, ms, 201))
        if s == 201:
            pedido = json.loads(dados)["id"]
            s, ms, _ = requisicao("POST", f"/api/v1/pedidos/{pedido}/pagamento",
                                  {"meio": "PIX", "token_pagamento": "tok_aprovado"}, token if app else None)
            medidas.append(("POST pagamento", s, ms, 200))
        with lock:
            coleta.extend(medidas)
        time.sleep(rnd.uniform(0.1, 0.3))  # tempo de "pensar" do usuário


def percentil(valores, p):
    valores = sorted(valores)
    k = max(0, min(len(valores) - 1, round(p / 100 * len(valores) + 0.5) - 1))
    return valores[k]


def main():
    proc = subprocess.Popen([sys.executable, "-c", SERVIDOR])
    try:
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", PORTA), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        _, _, dados = requisicao("POST", "/api/v1/auth/login", {"email": "maria@exemplo.com", "senha": "Raizes@2026"})
        token = json.loads(dados)["token"]

        resultados = []
        for nome, vus, duracao in ETAPAS:
            coleta, lock = [], threading.Lock()
            fim = time.time() + duracao
            threads = [threading.Thread(target=usuario_virtual, args=(fim, token, random.Random(i), coleta, lock))
                       for i in range(vus)]
            t0 = time.time()
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            decorrido = time.time() - t0
            todas = [m[2] for m in coleta]
            erros = sum(1 for m in coleta if m[1] != m[3])
            por_endpoint = {}
            for ep in ("GET cardápio", "POST pedido", "POST pagamento"):
                ms = [m[2] for m in coleta if m[0] == ep]
                por_endpoint[ep] = {"n": len(ms), "p50": round(percentil(ms, 50), 1), "p95": round(percentil(ms, 95), 1)}
            resultados.append({
                "etapa": nome, "vus": vus, "duracao_s": round(decorrido, 1), "requisicoes": len(coleta),
                "throughput_rps": round(len(coleta) / decorrido, 1),
                "p50_ms": round(percentil(todas, 50), 1), "p95_ms": round(percentil(todas, 95), 1),
                "p99_ms": round(percentil(todas, 99), 1), "media_ms": round(statistics.mean(todas), 1),
                "erros": erros, "taxa_erro_pct": round(100 * erros / len(coleta), 2), "por_endpoint": por_endpoint,
            })
            r = resultados[-1]
            print(f"{nome:<24} VUs={vus:<4} req={r['requisicoes']:<6} {r['throughput_rps']:>7} req/s  "
                  f"p50={r['p50_ms']:>7} ms  p95={r['p95_ms']:>7} ms  p99={r['p99_ms']:>7} ms  erros={r['taxa_erro_pct']}%")
            time.sleep(2)
    finally:
        proc.terminate()
        proc.wait(timeout=5)

    (EVID / "carga.json").write_text(json.dumps(resultados, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
