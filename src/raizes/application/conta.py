"""Conta do cliente: cadastro, login e direitos do titular (LGPD)."""
from __future__ import annotations

import uuid
from datetime import date

from raizes.domain.erros import Conflito, MuitasTentativas, NaoAutenticado, ValidacaoFalhou
from raizes.domain.modelos import Cliente, Consentimento, faixa_etaria
from raizes.domain.validacoes import cpf_valido, email_valido, senha_forte
from raizes.infrastructure.seguranca import conferir_senha, gerar_token, hash_senha

VERSAO_POLITICA = "v1.2"
FINALIDADES = {
    "FIDELIDADE": "Acumular e resgatar pontos do programa Raízes+",
    "MARKETING": "Receber ofertas e novidades por e-mail e notificação",
    "PERSONALIZACAO": "Receber ofertas de acordo com meu perfil e frequência de consumo",
}
FINALIDADES_RESTRITAS_MENORES = {"MARKETING", "PERSONALIZACAO"}


class ContaService:
    def __init__(self, clientes, pedidos, auditoria, relogio, limitador, segredo_token: str):
        self.clientes = clientes
        self.pedidos = pedidos
        self.auditoria = auditoria
        self.relogio = relogio
        self.limitador = limitador
        self.segredo = segredo_token

    def _iso(self) -> str:
        return self.relogio.agora().isoformat(timespec="seconds")

    # -------------------------------------------------------------- cadastro
    def cadastrar(self, dados: dict, canal: str = "APP") -> Cliente:
        nome = str(dados.get("nome") or "").strip()
        email = str(dados.get("email") or "").strip().lower()
        senha = dados.get("senha")
        if not 2 <= len(nome) <= 80:
            raise ValidacaoFalhou("Informe seu nome (2 a 80 caracteres).", "NOME_INVALIDO")
        if not email_valido(email):
            raise ValidacaoFalhou("Informe um e-mail válido.", "EMAIL_INVALIDO")
        if not senha_forte(senha):
            raise ValidacaoFalhou(
                "A senha deve ter ao menos 8 caracteres, com letra maiúscula, minúscula, número e símbolo.",
                "SENHA_FRACA")
        if dados.get("aceite_politica") is not True or dados.get("versao_politica") != VERSAO_POLITICA:
            raise ValidacaoFalhou("Para criar a conta, leia e aceite a Política de Privacidade.",
                                  "ACEITE_POLITICA_OBRIGATORIO")
        try:
            nascimento = date.fromisoformat(str(dados.get("data_nascimento")))
        except ValueError:
            raise ValidacaoFalhou("Data de nascimento inválida.", "DATA_NASCIMENTO_INVALIDA") from None
        hoje = self.relogio.agora().date()
        if nascimento > hoje:
            raise ValidacaoFalhou("Data de nascimento inválida.", "DATA_NASCIMENTO_INVALIDA")
        faixa = faixa_etaria(nascimento, hoje)  # a data completa é descartada aqui (minimização)

        cpf = dados.get("cpf")
        if cpf not in (None, ""):
            if not cpf_valido(str(cpf)):
                raise ValidacaoFalhou("CPF inválido.", "CPF_INVALIDO")
        else:
            cpf = None

        escolhas = dados.get("consentimentos") or {}
        if not isinstance(escolhas, dict) or any(f not in FINALIDADES for f in escolhas):
            raise ValidacaoFalhou("Finalidade de consentimento desconhecida.", "CONSENTIMENTO_INVALIDO")
        if faixa == "MENOR_DE_18" and any(escolhas.get(f) is True for f in FINALIDADES_RESTRITAS_MENORES):
            raise ValidacaoFalhou("Clientes menores de 18 anos não podem ativar ofertas de marketing ou personalizadas.",
                                  "CONSENTIMENTO_NAO_PERMITIDO")
        if self.clientes.por_email(email):
            raise Conflito("Não foi possível concluir o cadastro com estes dados.", "CADASTRO_NAO_CONCLUIDO")

        consentimentos = {
            f: Consentimento(f, escolhas.get(f) is True, VERSAO_POLITICA, canal, self._iso())  # padrão: NÃO
            for f in FINALIDADES
        }
        cliente = Cliente(f"cli-{uuid.uuid4().hex[:10]}", nome, email, hash_senha(senha), faixa, cpf=cpf,
                          consentimentos=consentimentos)
        self.clientes.salvar(cliente)
        self.auditoria.registrar("CADASTRO", cliente.id, self._iso(), email=email,
                                 consentimentos={f: c.concedido for f, c in consentimentos.items()})
        return cliente

    # ----------------------------------------------------------------- login
    def login(self, email, senha) -> str:
        agora = self.relogio.agora()
        chave = str(email or "").strip().lower()
        if self.limitador.bloqueado(chave, agora):
            raise MuitasTentativas("Muitas tentativas de acesso. Aguarde 15 minutos ou redefina sua senha.")
        cliente = self.clientes.por_email(chave)
        if cliente is None or cliente.anonimizado or not conferir_senha(str(senha or ""), cliente.senha_hash):
            self.limitador.registrar_falha(chave, agora)
            self.auditoria.registrar("LOGIN_FALHA", "anonimo", self._iso(), email=chave)
            raise NaoAutenticado("E-mail ou senha inválidos.", "CREDENCIAIS_INVALIDAS")
        self.limitador.limpar(chave)
        return gerar_token(cliente.id, cliente.papel.value, self.segredo, agora)

    # ------------------------------------------------- direitos do titular
    def atualizar_consentimento(self, cliente_id: str, finalidade: str, concedido, canal: str = "APP") -> Cliente:
        if finalidade not in FINALIDADES or not isinstance(concedido, bool):
            raise ValidacaoFalhou("Finalidade ou valor de consentimento inválido.", "CONSENTIMENTO_INVALIDO")
        cliente = self.clientes.obter(cliente_id)
        if concedido and finalidade in FINALIDADES_RESTRITAS_MENORES and cliente.faixa_etaria == "MENOR_DE_18":
            raise ValidacaoFalhou("Clientes menores de 18 anos não podem ativar ofertas de marketing ou personalizadas.",
                                  "CONSENTIMENTO_NAO_PERMITIDO")
        cliente.consentimentos[finalidade] = Consentimento(finalidade, concedido, VERSAO_POLITICA, canal, self._iso())
        acao = "CONSENTIMENTO_CONCEDIDO" if concedido else "CONSENTIMENTO_REVOGADO"
        self.auditoria.registrar(acao, cliente.id, self._iso(), finalidade=finalidade)
        return cliente

    def exportar_dados(self, cliente_id: str) -> dict:
        """Art. 18, II e V – acesso e portabilidade em formato estruturado."""
        c = self.clientes.obter(cliente_id)
        self.auditoria.registrar("EXPORTACAO_DADOS", c.id, self._iso())
        return {
            "nome": c.nome, "email": c.email, "cpf": c.cpf, "faixa_etaria": c.faixa_etaria, "pontos": c.pontos,
            "consentimentos": [vars(x) for x in c.consentimentos.values()],
            "pedidos": [{"id": p.id, "data": p.criado_em.isoformat(timespec="minutes"), "total": f"{p.total:.2f}",
                         "status": p.status.value} for p in self.pedidos.do_cliente(c.id)],
            "gerado_em": self._iso(),
        }

    def anonimizar(self, cliente_id: str) -> None:
        """Art. 18, VI – eliminação. Pedidos ficam (obrigação fiscal, art. 16, I),
        mas ligados apenas a um identificador sem dado pessoal."""
        c = self.clientes.obter(cliente_id)
        c.nome = c.email = c.cpf = c.senha_hash = None
        c.faixa_etaria = None
        c.pontos = 0
        c.anonimizado = True
        for f in list(c.consentimentos):
            c.consentimentos[f] = Consentimento(f, False, VERSAO_POLITICA, "SISTEMA", self._iso())
        self.auditoria.registrar("ANONIMIZACAO", c.id, self._iso())
