"""Executa a suíte completa e mede cobertura de linhas.

O pacote `coverage` não está disponível no ambiente de execução, então a
medição usa a API nativa `sys.monitoring` (Python 3.12+): cada linha
executada do pacote `raizes` é registrada e comparada com o conjunto de
linhas executáveis obtido a partir do bytecode de cada módulo.

Uso:  python tools/executar_testes.py
Saídas: evidencias/junit.xml, evidencias/pytest_saida.txt,
        evidencias/cobertura.txt, evidencias/cobertura.json
"""
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path
from types import CodeType

RAIZ = Path(__file__).resolve().parents[1]
FONTE = RAIZ / "src" / "raizes"
EVID = RAIZ / "evidencias"
EVID.mkdir(exist_ok=True)

mon = sys.monitoring
FERRAMENTA = mon.COVERAGE_ID
executadas: dict[str, set[int]] = {}


def _na_linha(code: CodeType, linha: int):
    if code.co_filename.startswith(str(FONTE)):
        executadas.setdefault(code.co_filename, set()).add(linha)
    return mon.DISABLE


def _linhas_executaveis(caminho: Path) -> set[int]:
    raiz = compile(caminho.read_text(encoding="utf-8"), str(caminho), "exec")
    linhas, pilha = set(), [raiz]
    while pilha:
        code = pilha.pop()
        linhas.update(l for _, _, l in code.co_lines() if l is not None and l > 0)
        pilha.extend(c for c in code.co_consts if isinstance(c, CodeType))
    return linhas


def main() -> int:
    mon.use_tool_id(FERRAMENTA, "cobertura-raizes")
    mon.register_callback(FERRAMENTA, mon.events.LINE, _na_linha)
    mon.set_events(FERRAMENTA, mon.events.LINE)

    import pytest
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        codigo = pytest.main([str(RAIZ / "tests"), "-v", "-p", "no:cacheprovider", "--color=no",
                              f"--junitxml={EVID / 'junit.xml'}", "-o", "junit_family=xunit2"])
    mon.set_events(FERRAMENTA, 0)
    mon.free_tool_id(FERRAMENTA)
    saida = buffer.getvalue()
    (EVID / "pytest_saida.txt").write_text(saida, encoding="utf-8")
    print(saida)

    linhas_tabela, total_exec, total_cob, detalhes = [], 0, 0, {}
    for arquivo in sorted(FONTE.rglob("*.py")):
        if arquivo.name == "__init__.py":
            continue
        exec_ = _linhas_executaveis(arquivo)
        cob = exec_ & executadas.get(str(arquivo), set())
        faltando = sorted(exec_ - cob)
        rel = arquivo.relative_to(RAIZ / "src").as_posix()
        perc = 100 * len(cob) / len(exec_) if exec_ else 100.0
        total_exec += len(exec_)
        total_cob += len(cob)
        detalhes[rel] = {"linhas": len(exec_), "cobertas": len(cob), "percentual": round(perc, 1), "faltando": faltando}
        linhas_tabela.append(f"{rel:<45}{len(exec_):>7}{len(exec_) - len(cob):>7}{perc:>8.1f}%")

    total = 100 * total_cob / total_exec
    relatorio = "\n".join([f"{'Módulo':<45}{'Linhas':>7}{'Falta':>7}{'Cob.':>9}", "-" * 68, *linhas_tabela, "-" * 68,
                           f"{'TOTAL':<45}{total_exec:>7}{total_exec - total_cob:>7}{total:>8.1f}%"])
    (EVID / "cobertura.txt").write_text(relatorio + "\n", encoding="utf-8")
    (EVID / "cobertura.json").write_text(json.dumps({"total": round(total, 1), "modulos": detalhes}, indent=2,
                                                    ensure_ascii=False), encoding="utf-8")
    print(relatorio)
    return int(codigo)


if __name__ == "__main__":
    sys.exit(main())
