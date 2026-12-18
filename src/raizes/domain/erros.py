"""Erros de domínio da Rede Raízes do Nordeste.

Cada erro carrega um código estável (usado pelos front-ends dos cinco canais
para exibir a mensagem correta) e o status HTTP correspondente, que a camada
de API apenas repassa. Assim a regra de negócio não depende do Flask.
"""


class ErroDominio(Exception):
    http_status = 400
    codigo = "ERRO_DOMINIO"

    def __init__(self, mensagem: str, codigo: str | None = None):
        super().__init__(mensagem)
        self.mensagem = mensagem
        if codigo:
            self.codigo = codigo


class ValidacaoFalhou(ErroDominio):
    http_status = 400
    codigo = "DADOS_INVALIDOS"


class NaoAutenticado(ErroDominio):
    http_status = 401
    codigo = "AUTENTICACAO_NECESSARIA"


class AcessoNegado(ErroDominio):
    http_status = 403
    codigo = "ACESSO_NEGADO"


class NaoEncontrado(ErroDominio):
    http_status = 404
    codigo = "NAO_ENCONTRADO"


class Conflito(ErroDominio):
    http_status = 409
    codigo = "CONFLITO"


class RegraNegocioViolada(ErroDominio):
    http_status = 422
    codigo = "REGRA_DE_NEGOCIO"


class MuitasTentativas(ErroDominio):
    http_status = 429
    codigo = "MUITAS_TENTATIVAS"


class PagamentoIndisponivel(ErroDominio):
    http_status = 503
    codigo = "PAGAMENTO_INDISPONIVEL"
