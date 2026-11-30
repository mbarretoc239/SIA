"""CPF/CNPJ do credenciado, lido do cabeçalho da 5302 (coluna CGC/CPF ou CNPJ/CPF).

Fica separado do leitor da 5302 de propósito: o `meta` dele é gravado no Supabase pela tela da
5302, e o documento do prestador não deve ser armazenado.
"""
import csv
import io
import re

import pdfplumber

from services.relatorio_5302.parser_strategy import normalizar_chave_csv

# O nome da coluna muda entre versões da 5302: "CGC/CPF" nas antigas, "CNPJ/CPF" nas novas.
_COLUNAS_CSV = ("cgccpf", "cnpjcpf")
_CABECALHO_PDF = re.compile(r"(CGC|CNPJ)\s*/\s*CPF", re.IGNORECASE)
# processo, mês de produção, documento, nome do credenciado
_LINHA_PDF = re.compile(r"^\d+\s+\d{2}/\d{4}\s+(\d{9,14})\s+\S")


def _digito_ok(numero: str, pesos: list) -> bool:
    resto = sum(int(d) * p for d, p in zip(numero, pesos)) % 11
    return int(numero[len(pesos)]) == (0 if resto < 2 else 11 - resto)


def _cpf_valido(n: str) -> bool:
    return (len(n) == 11 and len(set(n)) > 1
            and all(_digito_ok(n, list(range(tam + 1, 1, -1))) for tam in (9, 10)))


def _cnpj_valido(n: str) -> bool:
    pesos = [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    return len(n) == 14 and len(set(n)) > 1 and all(_digito_ok(n, p) for p in (pesos[1:], pesos))


def normalizar_documento(texto: str) -> str:
    """Devolve os zeros à esquerda que a 5302 corta: 11 dígitos (CPF) ou 14 (CNPJ)."""
    digitos = re.sub(r"\D", "", str(texto or ""))
    if not digitos or len(digitos) > 14:
        return ""
    if len(digitos) <= 11:
        if _cpf_valido(digitos.zfill(11)):
            return digitos.zfill(11)
        if _cnpj_valido(digitos.zfill(14)):
            return digitos.zfill(14)
    return digitos.zfill(11 if len(digitos) <= 11 else 14)


def _do_csv(dados: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            texto = dados.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    linhas = list(csv.reader(io.StringIO(texto), delimiter=";"))
    for i, linha in enumerate(linhas[:-1]):
        chaves = [normalizar_chave_csv(c) for c in linha]
        idx = next((n for n, c in enumerate(chaves) if c in _COLUNAS_CSV), None)
        if idx is not None:
            return linhas[i + 1][idx] if len(linhas[i + 1]) > idx else ""
    return ""


def _do_pdf(dados: bytes) -> str:
    with pdfplumber.open(io.BytesIO(dados)) as pdf:
        linhas = (pdf.pages[0].extract_text() or "").split("\n") if pdf.pages else []
    for i, linha in enumerate(linhas):
        if _CABECALHO_PDF.search(linha):
            for seguinte in linhas[i + 1:i + 8]:
                achou = _LINHA_PDF.match(seguinte.strip())
                if achou:
                    return achou.group(1)
    return ""


def extrair_documento(nome_arquivo: str, dados: bytes) -> str:
    """CPF/CNPJ só com dígitos, ou "" se o arquivo não trouxer."""
    leitor = _do_csv if nome_arquivo.lower().endswith(".csv") else _do_pdf
    return normalizar_documento(leitor(dados))
