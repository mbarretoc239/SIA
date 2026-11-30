"""Texto com que o relato de um achado já começa: o que foi solicitado, em que dente, e a frase da glosa."""
import re

_ABERTURA = "Após análise, foi verificado que"  # como as constatações abaixo começam
# Glosas 438 (código como em achados.codigo_glosa): (achado com uma guia, com várias).
FRASES_438 = {
    "438.33": (f"{_ABERTURA} as radiografias inicial e final anexadas evidenciam um padrão de anatomia, "
               "radiopacidade e radiolucidez não usual.",) * 2,
    "438.32": (f"{_ABERTURA} a imagem anexada aparenta ter sido obtida da internet.",
               f"{_ABERTURA} as imagens anexadas aparentam ter sido obtidas da internet."),
}
# 46 e 463 são o mesmo tipo e dizem a mesma coisa. "{outras}" vira as guias com a mesma imagem.
GLOSAS_MESMA_IMAGEM = {"46", "463"}
_TAMBEM = f"{_ABERTURA} a imagem anexada também consta no histórico de {{}}{{{{outras}}}}."
_ENTRE_AS_GUIAS = f"{_ABERTURA} as mesmas imagens constam no histórico de beneficiários distintos{{outras}}."
# procedimentos que acompanham o tratamento: só são citados se não houver outro
_ACESSORIOS = ("fotografia", "consulta")
# Nestas o auditor tem que terminar a justificativa: o texto acaba em FIM_ABERTO.
# (sujeito no singular, no plural)
A_COMPLETAR = {
    "450": ("o procedimento solicitado", "os procedimentos solicitados"),
    "466": ("a imagem anexada", "as imagens anexadas"),
}
FIM_ABERTO = "uma vez que"
# Os achados se revezam entre estas aberturas, pra os slides não começarem todos iguais:
# (pedido, constatação, segunda constatação em diante)
ABERTURAS = (
    ("Prestador, {onde}, solicitou {solicitado}.", _ABERTURA, "Também foi verificado que"),
    ("{Onde}, o prestador solicitou {solicitado}.", "Na análise, constatou-se que", "Também se constatou que"),
    ("Há, {onde}, solicitação de {solicitado}.", "A análise demonstrou que", "Também ficou demonstrado que"),
)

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


# nomes da tabela de procedimentos sem acento ou na grafia antiga; só o texto do relato é corrigido
_GRAFIA = dict(par.split(":") for par in """
aco:aço acrescimo:acréscimo acrilica:acrílica amalgama:amálgama amputacao:amputação biradicular:birradicular
cefalometrico:cefalométrico ceramica:cerâmica ceromero:cerômero cirurgico:cirúrgico deciduo:decíduo
deciduos:decíduos endodontico:endodôntico espaco:espaço exerese:exérese fistulas:fístulas
fotopolimerizavel:fotopolimerizável glandula:glândula helice:hélice hemiseccao:hemissecção homologo:homólogo
ionomero:ionômero labio:lábio lingua:língua mandibula:mandíbula metalica:metálica metalico:metálico
multipla:múltipla nucleo:núcleo obturacao:obturação ortodontica:ortodôntica ortodontico:ortodôntico
ortodonticos:ortodônticos osseo:ósseo panoramica:panorâmica pericia:perícia policabonato:policarbonato
protese:prótese provisoria:provisória radiodontico:radiodôntico recimentacao:recimentação removivel:removível
restauracao:restauração retrograda:retrógrada tecnica:técnica tomografico:tomográfico tracado:traçado
uniradicular:unirradicular
""".split())
# "supra-gengival" e "sub gengival" se escrevem juntos
_PREFIXO_GENGIVAL = re.compile(r"\b(supra|sub)[- ](g)(?=engiva)", re.IGNORECASE)
_PRE_FABRICADO = re.compile(r"\b(pr)[eé] +(?=fabricad)", re.IGNORECASE)


def corrigir_grafia(texto: str) -> str:
    def palavra(achada) -> str:
        original = achada.group()
        certa = _GRAFIA.get(original.lower())
        if not certa:
            return original
        if original.isupper():
            return certa.upper()
        return certa.capitalize() if original[0].isupper() else certa

    def junta(achada) -> str:
        prefixo, g = achada.groups()
        return prefixo + (g if prefixo.isupper() else g.lower())

    def com_hifen(achada) -> str:
        return achada.group(1) + ("É-" if achada.group(1).isupper() else "é-")

    texto = _PRE_FABRICADO.sub(com_hifen, _PREFIXO_GENGIVAL.sub(junta, texto))
    return re.sub(r"[^\W\d_]+", palavra, texto)


def _acessorio(procedimento: str) -> bool:
    return procedimento.lower().startswith(_ACESSORIOS)


def citar_guias(guias: list) -> str:
    return f"{'guia' if len(guias) == 1 else 'guias'} {_enumerar(guias)}"


def _descrever_pedidos(guias: list, itens_por_guia: dict, ha_principal: bool) -> list:
    """Um trecho por procedimento, cada um citado uma vez só, com os dentes e as guias de cada dente."""
    pedidos = {}  # (procedimento, tem dente) -> {dente: [guias]}
    for guia in guias:
        for item in itens_por_guia.get(guia, []):
            if not item["procedimento"] or (ha_principal and _acessorio(item["procedimento"])):
                continue
            for local in item["locais"] or [""]:
                dente = local.removeprefix("para o dente ").removeprefix("para os dentes ")
                citadas = pedidos.setdefault((corrigir_grafia(item["procedimento"]), bool(dente)), {})
                if guia not in citadas.setdefault(dente, []):
                    citadas[dente].append(guia)
    juntos = {}  # procedimentos com os mesmos dentes nas mesmas guias saem no mesmo trecho
    for (procedimento, _), citadas in pedidos.items():
        chave = tuple(sorted((dente, tuple(g)) for dente, g in citadas.items()))
        juntos.setdefault(chave, []).append(procedimento)

    def citacao(citadas) -> str:
        # com uma guia só ela já abre o texto do slide; os parênteses servem pra separar quando são várias
        return f" ({citar_guias(list(citadas))})" if len(guias) > 1 else ""

    trechos = []
    # sem dente primeiro, pra "para o dente X" não parecer valer pra eles
    for dentes, procedimentos in sorted(juntos.items(), key=lambda par: bool(par[0][0][0])):
        nomes = _enumerar(procedimentos)
        if not dentes[0][0]:
            trechos.append(nomes + citacao(dentes[0][1]))
            continue
        varios = len(dentes) > 1 or " a " in dentes[0][0]
        onde = "para os dentes" if varios else "para o dente"
        if len({g for _, g in dentes}) == 1:  # todos nas mesmas guias: cita uma vez, no fim
            lista = _enumerar([dente for dente, _ in dentes]) + citacao(dentes[0][1])
        else:
            lista = _enumerar([dente + citacao(g) for dente, g in dentes])
        trechos.append(f"{nomes} {onde} {lista}")
    return trechos


def _mesma_imagem(guias: list, outras_guias: list) -> str:
    outras = f" ({citar_guias(outras_guias)})" if outras_guias else ""
    if len(guias) > 1:
        return _ENTRE_AS_GUIAS.format(outras=outras)
    # a guia do achado já foi citada: a comparação é dela com as de fora
    quem = "outros beneficiários" if len(outras_guias) > 1 else "outro beneficiário"
    return _TAMBEM.format(quem).format(outras=outras)


def _a_completar(codigos: list, guias: list, itens_por_guia: dict, ha_principal: bool) -> str:
    sujeitos, plural = [], len(codigos) > 1
    for codigo in codigos:
        # 450 conta procedimentos glosados; 466, guias (cada uma com a sua imagem)
        glosados = {(guia, i["procedimento"] if codigo == "450" else "", local)
                    for guia in guias for i in itens_por_guia.get(guia, [])
                    if i["glosa"] == codigo and not (ha_principal and _acessorio(i["procedimento"]))
                    for local in (i["locais"] if codigo == "450" and i["locais"] else [""])}
        sujeitos.append(A_COMPLETAR[codigo][len(glosados) > 1])
        plural = plural or len(glosados) > 1
    historico = "histórico de atendimento do beneficiário" if "450" in codigos else "histórico do beneficiário"
    verbo = "não conferem" if plural else "não confere"
    return f"{_ABERTURA} {_enumerar(sujeitos)} {verbo} com o {historico}, {FIM_ABERTO}"


def montar_relato(guias: list, itens_por_guia: dict, outras_guias: list = (), variacao: int = 0) -> str:
    """`itens_por_guia`: {guia: [{"glosa", "procedimento", "locais": [str]}]}. Vazio se não houver itens."""
    itens = [item for guia in guias for item in itens_por_guia.get(guia, [])]
    if not itens:
        return ""
    ha_principal = any(i["procedimento"] and not _acessorio(i["procedimento"]) for i in itens)
    pedido_inicial, abertura, continuacao = ABERTURAS[variacao % len(ABERTURAS)]
    pedidos = _descrever_pedidos(guias, itens_por_guia, ha_principal)
    partes = []
    if pedidos:
        # quando algum trecho já tem vírgula, o ponto e vírgula separa um do outro
        sep = ";" if any("," in pedido for pedido in pedidos) else ","
        solicitado = pedidos[0] if len(pedidos) == 1 else (
            f"{f'{sep} '.join(pedidos[:-1])}{sep} além de {pedidos[-1]}")
        # uma guia só vai pelo número: o slide não precisa de "Guia X –" na frente
        onde = f"na guia {guias[0]}" if len(guias) == 1 else "nas guias citadas"
        partes.append(pedido_inicial.format(onde=onde, Onde=onde.capitalize(), solicitado=solicitado))
    glosas = {item["glosa"] for item in itens}
    varias = len(guias) > 1
    constatacoes = [frases[varias] for codigo, frases in FRASES_438.items() if codigo in glosas]
    if glosas & GLOSAS_MESMA_IMAGEM:
        constatacoes.append(_mesma_imagem(guias, list(outras_guias)))
    abertas = [codigo for codigo in A_COMPLETAR if codigo in glosas]
    if abertas:  # por último, pra o texto terminar onde o auditor continua
        constatacoes.append(_a_completar(abertas, guias, itens_por_guia, ha_principal))
    # da segunda em diante a abertura já diz "também": o da frase da imagem repetiria
    partes += [c.replace(_ABERTURA, continuacao).replace(" também consta", " consta") if n
               else c.replace(_ABERTURA, abertura) for n, c in enumerate(constatacoes)]
    return " ".join(partes)
