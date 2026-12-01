"""Rascunho do relatório: o que está na tela, em texto, com as imagens à parte (cada uma é gravada uma
vez só, e o texto a cada alteração). Quem cifra e grava é o shared/database.py."""
import json

CHAVES = ("ra_achados", "ra_arquivos", "ra_selecionado")


def _para_json(valor):
    if isinstance(valor, (set, tuple)):
        return list(valor)
    return valor.item() if hasattr(valor, "item") else str(valor)


def serializar(estado, campos_capa) -> tuple:
    """(texto, {id da imagem: bytes})."""
    imagens = {i["id"]: i["dados"] for a in estado["ra_achados"] for i in a["imagens"]}
    dados = {chave: estado[chave] for chave in CHAVES}
    dados.update({f"ra_capa_{c}": estado[f"ra_capa_{c}"] for c in campos_capa})
    dados["ra_achados"] = [
        {**a, "imagens": [{k: v for k, v in i.items() if k != "dados"} for i in a["imagens"]]}
        for a in dados["ra_achados"]
    ]
    return json.dumps(dados, ensure_ascii=False, default=_para_json), imagens


def ids_das_imagens(texto: str) -> list:
    """Imagens que o rascunho usa -- só essas precisam ser baixadas."""
    return [i["id"] for a in json.loads(texto)["ra_achados"] for i in a["imagens"]]


def restaurar(texto: str, imagens: dict) -> tuple:
    """(valores a pôr no estado, quantas imagens não foram encontradas)."""
    dados = json.loads(texto)
    perdidas = 0
    for achado in dados["ra_achados"]:
        achadas = [{**i, "dados": imagens[i["id"]]} for i in achado["imagens"] if i["id"] in imagens]
        perdidas += len(achado["imagens"]) - len(achadas)
        achado["imagens"] = achadas
    return dados, perdidas
