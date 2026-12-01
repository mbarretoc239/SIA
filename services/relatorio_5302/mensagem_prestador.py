"""Mensagem de orientação ao prestador, montada a partir do catálogo `textos_prestadores`.

Uma entrada só: vai o texto padrão dela, inteiro e sem alteração.
Duas ou mais: mensagem curta -- saudação, abertura, um item por desvio e fechamento. Cada entrada
traz o `desvio_curto` e, quando o desvio não se explica sozinho, a `orientacao_curta`. Entradas com a
mesma orientação viram um item só, com os desvios um embaixo do outro.

Glosas de fraude nunca entram: este texto vai para a capa do processo e não deve acusar o prestador.
"""

GLOSAS_FRAUDE = {"46", "450", "463", "466"}
SUBGLOSAS_FRAUDE_438 = {"32", "33", "@", "*"}

SAUDACAO = "Caro prestador,"
ABERTURA = "Na análise do processo, identificamos os desvios abaixo."
FECHAMENTO = ("A não conformidade poderá resultar em glosas. Em casos de dúvidas, entrar em contato "
              "com a CAP, pelo telefone 4002-2722.")


def _lista(valor) -> list:
    return [parte.strip() for parte in str(valor or "").split(",") if parte.strip()]


def _subs(valor) -> set:
    """Sub-glosas de uma entrada. Aceita "5" e "476.5": o catálogo importado guarda só o número, e a
    tela de Configurações grava com o código da glosa na frente."""
    return {sub.split(".")[-1] for sub in _lista(valor)}


def e_fraude(glosa: str, sub: str) -> bool:
    return glosa in GLOSAS_FRAUDE or (glosa == "438" and sub in SUBGLOSAS_FRAUDE_438)


def _texto(valor) -> str:
    """Texto limpo; vazio e NaN (linha nova da tabela editável) viram ""."""
    return "" if valor is None or valor != valor else str(valor).strip()


def linhas_da_tabela(df) -> list:
    """(glosa, sub-glosa, procedimento) de cada linha do relatório 5302 que está na mensagem."""
    return [
        (_texto(linha["Glosa"]), _texto(linha.get("Cód. Sub-Glosa")), _texto(linha.get("Cód. Procedimento")))
        for _, linha in df.iterrows()
    ]


def _ordem(valor: str):
    return (0, int(valor)) if valor.isdigit() else (1, 0)


def entradas_da_mensagem(textos: list, linhas) -> list:
    """Entradas do catálogo que cobrem as linhas, sem repetir e na ordem glosa/sub-glosa.

    Para cada linha vale a entrada específica (que restringe por sub-glosa ou procedimento e bate com
    ela); sem uma, vale a entrada geral da glosa. Glosa sem texto cadastrado fica de fora."""
    escolhidas = {}
    ordenadas = sorted({linha for linha in linhas}, key=lambda l: (_ordem(l[0]), _ordem(l[1]), l[2]))
    for glosa, sub, procedimento in ordenadas:
        if e_fraude(glosa, sub):
            continue
        candidatas = [t for t in textos if glosa in _lista(t.get("glosas_relacionadas"))]
        especificas, gerais = [], []
        for texto in candidatas:
            subs, procs = _subs(texto.get("sub_glosas_relacionadas")), set(_lista(texto.get("procedimentos_relacionados")))
            if not subs and not procs:
                gerais.append(texto)
            elif (not subs or sub in subs) and (not procs or procedimento in procs):
                especificas.append(texto)
        for texto in especificas or gerais:
            escolhidas.setdefault(texto["id"], texto)
    return list(escolhidas.values())


def _desvio_do_titulo(texto: dict) -> str:
    """Quando a entrada ainda não tem desvio curto, usa o fim do título ("...- RX FINAL ...")."""
    titulo = str(texto.get("titulo") or texto.get("glosas_relacionadas") or "").split(" - ")[-1].strip()
    return titulo[:1].upper() + titulo[1:].lower() + "." if titulo else ""


def montar_mensagem(entradas: list) -> str:
    if not entradas:
        return ""
    if len(entradas) == 1:
        return str(entradas[0].get("texto") or "").strip()
    itens = []  # [desvios, orientação]
    por_orientacao = {}
    for entrada in entradas:
        desvio = str(entrada.get("desvio_curto") or "").strip() or _desvio_do_titulo(entrada)
        orientacao = str(entrada.get("orientacao_curta") or "").strip()
        if orientacao and orientacao in por_orientacao:
            por_orientacao[orientacao][0].append(desvio)
            continue
        item = [[desvio], orientacao]
        itens.append(item)
        if orientacao:
            por_orientacao[orientacao] = item
    linhas = []
    for numero, (desvios, orientacao) in enumerate(itens, 1):
        if len(desvios) > 1:
            linhas.append(f"{numero}. " + "\n   ".join(desvios + [orientacao]))
        else:
            linhas.append(f"{numero}. {desvios[0]}" + (f" {orientacao}" if orientacao else ""))
    return "\n\n".join([SAUDACAO, ABERTURA, *linhas, FECHAMENTO])
