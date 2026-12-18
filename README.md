# Raízes do Nordeste – Prova de Conceito de Qualidade (Checkout Multicanal)

Prova de conceito usada como evidência do Plano de Testes do Projeto Multidisciplinar
(Trilha Qualidade de Software). Implementa a feature **Checkout Multicanal (pedido + pagamento)**
em camadas (Domain / Application / Infrastructure / API) com **pagamento simulado (mock)**.

## Como executar
```bash
pip install flask pytest            # Python 3.12+
python -m pytest                    # suíte completa
python tools/executar_testes.py     # suíte + cobertura + junit.xml em evidencias/
python tools/ensaio_carga.py        # ensaio local de carga/estresse
```

## Estrutura
| Pasta | Conteúdo |
|---|---|
| `src/raizes/domain` | entidades, regras de negócio, validações |
| `src/raizes/application` | casos de uso: checkout, conta/LGPD |
| `src/raizes/infrastructure` | repositórios, mock de pagamento, segurança, auditoria |
| `src/raizes/api` | API REST (Flask) |
| `tests/unit` · `tests/integration` · `tests/system` · `tests/security` | níveis de teste |
| `perf/k6_checkout.js` | script de carga para homologação (500 VUs) |
| `evidencias/` | saídas de execução (junit, cobertura, carga) |

## Tokens do mock de pagamento
`tok_aprovado`, `tok_recusado`, `tok_timeout`, `tok_indisponivel`.

Todos os dados são sintéticos; nenhum dado pessoal real é utilizado.
