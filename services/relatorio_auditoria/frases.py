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
# com várias guias são várias imagens
FRASES_PLURAL = {
    "46": "Após análise, foi verificado que as mesmas imagens constam no histórico de beneficiários distintos{outras}.",
    "463": "Após análise, foi verificado que as imagens anexadas constam no histórico de outro beneficiário{outras}.",
}
# procedimentos que acompanham o tratamento: só são citados se não houver outro
_ACESSORIOS = ("fotografia", "consulta")
# Nestas o auditor tem que terminar a justificativa: o texto acaba em FIM_ABERTO.
A_COMPLETAR = {
    "450": "o procedimento solicitado não confere com o histórico de atendimento do beneficiário",
    "466": "a imagem anexada não confere com o histórico do beneficiário",
}
A_COMPLETAR_PLURAL = {
    "450": "os procedimentos solicitados não conferem com o histórico de atendimento do beneficiário",
    "466": "as imagens anexadas não conferem com o histórico do beneficiário",
}
FIM_ABERTO = "uma vez que"
_ABERTURA = "Após análise, foi verificado que"  # como as frases acima começam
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

    return re.sub(r"[^\W\d_]+", palavra, _PREFIXO_GENGIVAL.sub(junta, texto))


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
        onde = "na guia citada" if len(guias) == 1 else "nas guias citadas"
        partes.append(pedido_inicial.format(onde=onde, Onde=onde.capitalize(), solicitado=solicitado))
    glosas = {item["glosa"] for item in itens}
    outras = f" ({citar_guias(list(outras_guias))})" if outras_guias else ""
    ditas = glosas - {"463"} if "46" in glosas else glosas  # 46 e 463 dizem o mesmo: sai uma frase só
    plural = FRASES_PLURAL if len(outras_guias) > 1 else {}
    constatacoes = [plural.get(codigo, frase).format(outras=outras)
                    for codigo, frase in FRASES.items() if codigo in ditas]
    abertas = []
    for codigo, frase in A_COMPLETAR.items():
        if codigo not in glosas:
            continue
        # 450 conta procedimentos glosados; 466, guias (cada uma com a sua imagem)
        glosados = {(guia, i["procedimento"] if codigo == "450" else "", local)
                    for guia in guias for i in itens_por_guia.get(guia, [])
                    if i["glosa"] == codigo and not (ha_principal and _acessorio(i["procedimento"]))
                    for local in (i["locais"] if codigo == "450" and i["locais"] else [""])}
        abertas.append(A_COMPLETAR_PLURAL[codigo] if len(glosados) > 1 else frase)
    if abertas:  # por último, pra o texto terminar onde o auditor continua
        constatacoes.append(f"{_ABERTURA} {_enumerar(abertas)}, {FIM_ABERTO}")
    partes += [c.replace(_ABERTURA, continuacao if n else abertura) for n, c in enumerate(constatacoes)]
    return " ".join(partes)
