"""Validações de dados de entrada reutilizadas por todos os canais."""
import re

REGEX_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[a-zA-Z]{2,}$")


def cpf_valido(cpf: str) -> bool:
    digitos = re.sub(r"\D", "", cpf or "")
    if len(digitos) != 11 or digitos == digitos[0] * 11:
        return False
    for tamanho in (9, 10):
        soma = sum(int(digitos[i]) * (tamanho + 1 - i) for i in range(tamanho))
        dv = (soma * 10) % 11 % 10
        if dv != int(digitos[tamanho]):
            return False
    return True


def senha_forte(senha: str) -> bool:
    """Mínimo de 8 caracteres com maiúscula, minúscula, número e símbolo."""
    if not isinstance(senha, str) or len(senha) < 8:
        return False
    regras = [r"[A-Z]", r"[a-z]", r"\d", r"[^A-Za-z0-9]"]
    return all(re.search(r, senha) for r in regras)


def email_valido(email: str) -> bool:
    return isinstance(email, str) and len(email) <= 120 and bool(REGEX_EMAIL.match(email.strip()))
