"""Itens da 5302 com o dente (colunas D.ini e D.Fim), que o leitor da 5302 não devolve.

Cada item: {"guia", "proc_cod", "dentes": (ini, fim), "codigos": {glosas do item, sem sub-glosa}}.
Fica separado do leitor porque a tabela dele é editada e gravada pela tela da 5302.
"""
import csv
import io
import re

import pdfplumber

_GUIA_CSV = re.compile(r"\d{7,9}")
_ITEM_CSV = re.compile(r"(\d{3,10})\s*-")
_GLOSA_CSV = re.compile(r"(\d{1,3})\s*-")
# no PDF as colunas vêm coladas: "1 4160COROA TOTAL26 26 1 ****** ..."
_GUIA_PDF = re.compile(r"^(\d{7,9})\s+\d")
_ITEM_PDF = re.compile(r"^\d{1,3}\s+(\d{3,5})(?=\D).*?(\d{2})\s+(\d{2})\s+\d{1,3}\s+(?:\*+|[\d.,]+)(.*)$")
_GLOSA_PDF = re.compile(r"(?<![\d.,])(\d{2,3})\s*-?\s*(?=[A-ZÀ-Ú]{3})")


def _item(guia, proc_cod, ini, fim):
    return {"guia": guia, "proc_cod": proc_cod.lstrip("0"), "dentes": (ini.strip(), fim.strip()), "codigos": set()}


def _do_csv(dados: bytes) -> list:
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            texto = dados.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    itens, guia, atual = [], "", None
    for linha in csv.reader(io.StringIO(texto), delimiter=";"):
        campos = [c.strip() for c in linha]
        if not any(campos):
            continue
        if _GUIA_CSV.fullmatch(campos[0]):
            guia, atual = campos[0], None
        elif guia and len(campos) > 3 and campos[0].isdigit() and _ITEM_CSV.match(campos[1]):
            atual = _item(guia, _ITEM_CSV.match(campos[1]).group(1), campos[2], campos[3])
            itens.append(atual)
        elif atual and len(campos) > 10 and _GLOSA_CSV.match(campos[10]):
            atual["codigos"].add(_GLOSA_CSV.match(campos[10]).group(1).lstrip("0"))
    return itens


def _do_pdf(dados: bytes) -> list:
    with pdfplumber.open(io.BytesIO(dados)) as pdf:
        linhas = [linha for pagina in pdf.pages for linha in (pagina.extract_text() or "").split("\n")]
    itens, guia, atual = [], "", None
    for linha in (texto.strip() for texto in linhas):
        achou_guia, achou_item = _GUIA_PDF.match(linha), _ITEM_PDF.match(linha)
        if achou_guia:
            guia, atual = achou_guia.group(1), None
            continue
        if guia and achou_item:
            atual = _item(guia, *achou_item.group(1, 2, 3))
            itens.append(atual)
            linha = achou_item.group(4)
        elif not (atual and _GLOSA_PDF.match(linha)):
            continue
        atual["codigos"].update(c.lstrip("0") for c in _GLOSA_PDF.findall(linha))
    return itens


def ler_itens(nome_arquivo: str, dados: bytes) -> list:
    return (_do_csv if nome_arquivo.lower().endswith(".csv") else _do_pdf)(dados)
