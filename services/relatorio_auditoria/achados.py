"""Das glosas lidas na 5302 para os achados do relatório. Sem Streamlit e sem banco."""
from services.relatorio_auditoria.frases import ABERTURAS, FIM_ABERTO, local_do_dente, montar_relato

# Glosas que abrem achado sozinhas. A 480 fica de fora de propósito.
GLOSAS_RELATORIO = {"46", "463", "450", "466"}
# Da 438 só entram as sub-glosas 32 (imagem da internet) e 33 (manipulação) -- as mais graves.
SUBGLOSAS_438 = ("32", "33")
# A operadora marca 32/33 só com "@"/"*"; no CSV a sub-glosa pode chegar sem número, só com a frase
# que o leitor gera (ver formatar_conectivo_subglosa em services/relatorio_5302/text_engine.py).
_FRASES_438 = {"sugere ser advinda da internet": "32", "sugere manipulação": "33"}


def codigo_glosa(glosa: dict) -> str:
    """'438.32', '463'... para uma linha devolvida por processar_pdf/processar_csv."""
    cod = str(glosa.get("Glosa") or "").strip().lstrip("0")
    if cod != "438":
        return cod
    sub = str(glosa.get("Cód. Sub-Glosa") or "").strip().lstrip("0")
    if not sub:
        justificativa = str(glosa.get("Justificativa") or "")
        sub = next((s for frase, s in _FRASES_438.items() if frase in justificativa), "")
    return f"{cod}.{sub}" if sub else cod


def entra_no_relatorio(glosa: dict) -> bool:
    cod = codigo_glosa(glosa)
    return cod in GLOSAS_RELATORIO or cod in {f"438.{s}" for s in SUBGLOSAS_438}


def agrupar_por_guia(glosas: list) -> dict:
    """{guia: [linhas]} na ordem do documento."""
    guias = {}
    for g in glosas:
        guias.setdefault(str(g.get("Guia") or "").strip(), []).append(g)
    return guias


def sugerir_achados(glosas: list) -> list:
    """Uma entrada por guia com glosa da lista: {"guia", "linhas"}. Guias com 438.32/33 vêm primeiro."""
    sugestoes = []
    for guia, linhas in agrupar_por_guia(glosas).items():
        relevantes = [g for g in linhas if entra_no_relatorio(g)]
        if relevantes:
            sugestoes.append({"guia": guia, "linhas": relevantes})
    sugestoes.sort(key=lambda s: not any(codigo_glosa(g).startswith("438.") for g in s["linhas"]))
    return sugestoes


def _e_grave(achado: dict) -> bool:
    graves = GLOSAS_RELATORIO | {f"438.{s}" for s in SUBGLOSAS_438}
    return bool(glosas_do_achado(achado) & graves)


def incluir_achado(achados: list, novo: dict) -> None:
    """Põe `novo` na lista. Glosa técnica ou administrativa entra antes do primeiro achado com glosa
    de GLOSAS_RELATORIO/438.32/33: o credenciamento pede que a reunião com o prestador não comece
    por elas. Achado sem glosa (criado à mão) vai pro fim. A ordem ainda pode ser mudada na tela."""
    posicao = len(achados)
    if glosas_do_achado(novo) and not _e_grave(novo):
        posicao = next((i for i, a in enumerate(achados) if _e_grave(a)), posicao)
    achados.insert(posicao, novo)


def aplicar_marca(imagem: dict, evento: dict) -> None:
    """Aplica na imagem o que o auditor fez no editor: marcar (destaque ou zoom), remover ou limpar."""
    tipo = evento.get("tipo")
    if tipo == "limpar":
        imagem["destaques"], imagem["zoom"] = [], None
    elif tipo == "remover":
        indice = evento["indice"]
        if indice < 0:
            imagem["zoom"] = None
        elif indice < len(imagem["destaques"]):
            imagem["destaques"].pop(indice)
    elif tipo == "marcar":
        caixa = tuple(float(v) for v in evento["caixa"])
        if evento.get("modo") == "zoom":
            imagem["zoom"] = caixa  # um zoom por imagem: o novo substitui
        else:
            imagem["destaques"].append(caixa)


def relato_editado(achado: dict) -> bool:
    """True se o auditor escreveu algo diferente do texto que o SIA pré-preencheu."""
    relato = str(achado.get("relato") or "").strip()
    return bool(relato) and relato != str(achado.get("relato_padrao") or "").strip()


def glosas_do_achado(achado: dict) -> set:
    return {item["glosa"] for guia in achado["guias"] for item in achado.get("itens", {}).get(guia, [])}


def pede_link(achado: dict) -> bool:
    """Link de origem só faz sentido pra imagem tirada da internet."""
    return "438.32" in glosas_do_achado(achado)


def pede_outras_guias(achado: dict) -> bool:
    """Imagem repetida em outro beneficiário: o auditor tem que apontar as outras guias, relacionando-as
    no achado (mesmo processo) ou digitando as de outros processos."""
    return bool(glosas_do_achado(achado) & {"46", "463"})


def guias_da_mesma_imagem(achado: dict) -> list:
    """As relacionadas no achado (quando há mais de uma) e as informadas de outros processos."""
    relacionadas = achado["guias"] if len(achado["guias"]) > 1 else []
    return list(dict.fromkeys(relacionadas + achado.get("outras_guias", [])))


def legenda_das_gtos(gtos: list) -> str:
    """Legenda pronta de uma imagem repetida: em quais GTOs ela aparece."""
    if not gtos:
        return ""
    if len(gtos) == 1:
        return f"Presente na GTO {gtos[0]}"
    return f"Presente nas GTOs {', '.join(gtos[:-1])} e {gtos[-1]}"


def link_do_achado(achado: dict) -> str:
    return str(achado.get("link") or "").strip() if pede_link(achado) else ""


def pendencias(achado: dict) -> list:
    """O que impede o achado de ir pro arquivo."""
    faltas = []
    if pede_outras_guias(achado) and not guias_da_mesma_imagem(achado):
        faltas.append("relacione outra guia da lista ou informe a guia de outro processo com a mesma imagem")
    if str(achado.get("relato") or "").rstrip(" .,:;…").lower().endswith(FIM_ABERTO):
        faltas.append(f"termine a justificativa depois de \"{FIM_ABERTO}\"")
    return faltas


def guias_nao_citadas(achado: dict) -> list:
    """Guias de outro beneficiário que ficaram fora de um relato escrito à mão."""
    if not pede_outras_guias(achado):
        return []
    return [g for g in achado.get("outras_guias", []) if g not in str(achado.get("relato") or "")]


def tem_conteudo(achado: dict) -> bool:
    """Só vai pro arquivo o achado em que o auditor mexeu: relato editado, imagem, link, slide
    complementar ou guias da mesma imagem."""
    extras = any(str(e.get("texto") or "").strip() for e in achado.get("extras", []))
    return bool(relato_editado(achado) or achado.get("imagens") or link_do_achado(achado) or extras
                or (pede_outras_guias(achado) and guias_da_mesma_imagem(achado)))


def _padrao(achado: dict) -> str:
    return montar_relato(achado["guias"], achado.get("itens", {}), guias_da_mesma_imagem(achado),
                         achado.get("variacao", 0))


def atualizar_padrao(achado: dict) -> bool:
    """Refaz o texto padrão para as guias atuais. Só troca o relato se ele ainda era o padrão."""
    intocado = str(achado.get("relato") or "").strip() == str(achado.get("relato_padrao") or "").strip()
    antes = achado.get("relato")
    achado["relato_padrao"] = _padrao(achado)
    if intocado:
        achado["relato"] = achado["relato_padrao"]
    return achado.get("relato") != antes


def variar_aberturas(achados: list) -> None:
    """Reveza a abertura do texto padrão conforme a posição do achado entre os que vão pro arquivo.
    Relato escrito pelo auditor não muda."""
    anteriores = 0
    for achado in achados:
        variacao = anteriores % len(ABERTURAS)
        if achado.get("variacao", 0) != variacao:
            achado["variacao"] = variacao
            if atualizar_padrao(achado):
                achado["revisao"] = achado.get("revisao", 0) + 1  # o campo do relato precisa refletir
        anteriores += tem_conteudo(achado)


def descrever_itens(linhas: list, itens: list) -> list:
    """Cruza as glosas de uma guia com os itens da 5302, pro texto citar procedimento e dente."""
    descritos = []
    for linha in linhas:
        codigo = codigo_glosa(linha)
        base = codigo.split(".")[0]
        procedimento = str(linha.get("Procedimento") or "").strip()
        if procedimento.upper() == "N/A":
            procedimento = ""  # a glosa continua valendo pro texto
        do_procedimento = [i for i in itens if i["guia"] == str(linha.get("Guia"))
                           and i["proc_cod"] == str(linha.get("Cód. Procedimento")).lstrip("0")]
        # o mesmo procedimento pode estar em dois dentes e só um ter a glosa
        glosados = [i for i in do_procedimento if base in i["codigos"]] or do_procedimento
        locais = list(dict.fromkeys(filter(None, (local_do_dente(i["dentes"]) for i in glosados))))
        item = {"glosa": codigo, "procedimento": procedimento, "locais": locais}
        if item not in descritos:
            descritos.append(item)
    return descritos


def relacionar(destino: dict, outro: dict) -> None:
    """Junta `outro` em `destino`: as guias passam a sair no mesmo slide."""
    escritos = [a["relato"] for a in (destino, outro) if relato_editado(a)]
    destino["guias"] += [g for g in outro["guias"] if g not in destino["guias"]]
    destino["referencias"] = {**outro.get("referencias", {}), **destino.get("referencias", {})}
    destino["itens"] = {**outro.get("itens", {}), **destino.get("itens", {})}
    destino["outras_guias"] = list(dict.fromkeys(destino.get("outras_guias", []) + outro.get("outras_guias", [])))
    destino["relato_padrao"] = _padrao(destino)
    destino["relato"] = "\n".join(escritos) if escritos else destino["relato_padrao"]
    destino["imagens"] += outro["imagens"]
    destino["extras"] = destino.get("extras", []) + outro.get("extras", [])
    destino["link"] = destino["link"] or outro["link"]
    destino["imagens_separadas"] = bool(destino.get("imagens_separadas") or outro.get("imagens_separadas"))


def separar(achado: dict, guia: str) -> dict:
    """Tira `guia` do achado e devolve o que vai pro novo (relato e imagens ficam no original)."""
    achado["guias"] = [g for g in achado["guias"] if g != guia]
    solta = {"guias": [guia]}
    for campo in ("referencias", "itens"):
        valores = achado.get(campo, {})
        solta[campo] = {guia: valores.pop(guia)} if guia in valores else {}
    atualizar_padrao(achado)
    return solta


def resumo_linhas(linhas: list) -> str:
    """Texto de consulta para o auditor (não vai pro slide)."""
    vistos = []
    for g in linhas:
        item = f"{codigo_glosa(g)} · {g.get('Procedimento') or 'procedimento não identificado'}"
        if item not in vistos:
            vistos.append(item)
    return "; ".join(vistos)
