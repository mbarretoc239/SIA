"""Texto com que o relato de um achado já começa: o que foi solicitado, em que dente, e a frase da glosa."""
import re

# Frases por glosa (código como em achados.codigo_glosa), na ordem em que entram no texto. "{outras}" vira
# as guias de outro beneficiário que o auditor informa. Glosa fora daqui começa só com o que foi solicitado.
FRASES = {
    "438.33": ("Após análise, foi verificado que as radiografias inicial e final anexadas evidenciam um padrão "
               "de anatomia, radiopacidade e radiolucidez não usual."),
    "438.32": "Após análise, foi verificado que as imagens anexadas aparentam ter sido obtidas da internet.",
    "46": "Após análise, foi verificado que a mesma imagem consta no histórico de beneficiários distintos{outras}.",
    "463": "Após análise, foi verificado que a imagem anexada consta no histórico de outro beneficiário{outras}.",
}
# Nestas o auditor tem que terminar a justificativa: o texto acaba em FIM_ABERTO.
A_COMPLETAR = {
    "450": "o procedimento solicitado não confere com o histórico de atendimento do beneficiário",
    "466": "a imagem anexada não confere com o histórico do beneficiário",
}
FIM_ABERTO = "uma vez que"
# da segunda constatação em diante, a abertura muda pra não repetir
_ABERTURA, _CONTINUACAO = "Após análise, foi verificado que", "Também foi verificado que"

# notação FDI: permanentes 11-48, decíduos 51-85
_DENTE = re.compile(r"[1-4][1-8]|[5-8][1-5]")


def local_do_dente(dentes: tuple) -> str:
    """'para o dente 36'. Boca toda, arcada ou código que não é dente ficam sem menção."""
    ini, fim = dentes
    if not (_DENTE.fullmatch(ini) and _DENTE.fullmatch(fim)):
        return ""
    if ini == fim:
        return f"para o dente {ini}"
    return f"para os dentes {ini} a {fim}" if ini[0] == fim[0] else ""


def _enumerar(partes: list) -> str:
    return partes[0] if len(partes) == 1 else f"{', '.join(partes[:-1])} e {partes[-1]}"


def citar_guias(guias: list) -> str:
    return f"{'guia' if len(guias) == 1 else 'guias'} {_enumerar(guias)}"


def montar_relato(guias: list, itens_por_guia: dict, outras_guias: list = ()) -> str:
    """`itens_por_guia`: {guia: [{"glosa", "procedimento", "locais": [str]}]}. Vazio se não houver itens."""
    itens = [item for guia in guias for item in itens_por_guia.get(guia, [])]
    if not itens:
        return ""
    por_guia = {}  # (guia, local) -> procedimentos
    for guia in guias:
        for item in itens_por_guia.get(guia, []):
            if not item["procedimento"]:
                continue
            for local in item["locais"] or [""]:
                procedimentos = por_guia.setdefault((guia, local), [])
                if item["procedimento"] not in procedimentos:
                    procedimentos.append(item["procedimento"])
    pedidos_das_guias = {}  # mesmo pedido em mais de uma guia sai uma vez só, citando todas
    for (guia, local), procedimentos in por_guia.items():
        pedidos_das_guias.setdefault(f"{_enumerar(procedimentos)} {local}".strip(), []).append(guia)
    # com uma guia só ela já abre o texto do slide; os parênteses servem pra separar quando são várias
    pedidos = [pedido if len(guias) == 1 else f"{pedido} ({citar_guias(citadas)})"
               for pedido, citadas in pedidos_das_guias.items()]
    partes = []
    if pedidos:
        solicitado = pedidos[0] if len(pedidos) == 1 else f"{', '.join(pedidos[:-1])}, além de {pedidos[-1]}"
        onde = "na guia citada" if len(guias) == 1 else "nas guias citadas"
        partes.append(f"Prestador {onde} solicitou {solicitado}.")
    glosas = {item["glosa"] for item in itens}
    outras = f" ({citar_guias(list(outras_guias))})" if outras_guias else ""
    ditas = glosas - {"463"} if "46" in glosas else glosas  # 46 e 463 dizem o mesmo: sai uma frase só
    constatacoes = [frase.format(outras=outras) for codigo, frase in FRASES.items() if codigo in ditas]
    abertas = [frase for codigo, frase in A_COMPLETAR.items() if codigo in glosas]
    if abertas:  # por último, pra o texto terminar onde o auditor continua
        constatacoes.append(f"{_ABERTURA} {_enumerar(abertas)}, {FIM_ABERTO}")
    partes += constatacoes[:1] + [c.replace(_ABERTURA, _CONTINUACAO) for c in constatacoes[1:]]
    return " ".join(partes)
