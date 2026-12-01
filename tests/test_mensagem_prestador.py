"""Mensagem ao prestador: escolha das entradas do catálogo e montagem (uma glosa x várias). Dados fictícios."""
import pandas as pd

from services.relatorio_5302.mensagem_prestador import (
    ABERTURA, FECHAMENTO, SAUDACAO, entradas_da_mensagem, linhas_da_tabela, montar_mensagem)


def _t(id_, glosas, texto="TEXTO PADRÃO", subs="", procs="", desvio="", orientacao="", titulo=""):
    return {"id": id_, "glosas_relacionadas": glosas, "texto": texto, "sub_glosas_relacionadas": subs,
            "procedimentos_relacionados": procs, "desvio_curto": desvio, "orientacao_curta": orientacao,
            "titulo": titulo}


CATALOGO = [
    _t("g405", "405", "PADRÃO 405", desvio="Falta da data de atendimento."),
    _t("g410", "410", "PADRÃO 410", desvio="Ausência de radiografia."),
    _t("g420", "420, 430", "PADRÃO 420", desvio="Ausência da radiografia inicial e/ou final."),
    _t("g447", "447", "PADRÃO 447", desvio="Conduto subobturado.", orientacao="Não é recomendada a cobrança nessa condição."),
    _t("g448", "448", "PADRÃO 448", subs="5", desvio="Desvio de trajeto.", orientacao="Não é recomendada a cobrança nessa condição."),
    _t("g476", "476", "PADRÃO 476 GERAL", desvio="Imagem inadequada."),
    _t("g476_5", "476", "PADRÃO 476.5", subs="5", desvio="A radiografia inicial não permite a análise."),
    _t("g438_9", "438", "PADRÃO 438.9", subs="438.9", desvio="Procedimento anterior com falhas."),
    _t("g438", "438", "PADRÃO 438 GERAL", desvio="Inconsistências com os critérios técnicos."),
    _t("g46", "46", "PADRÃO 46", desvio="Imagem em outro beneficiário."),
]


def _msg(*linhas):
    return montar_mensagem(entradas_da_mensagem(CATALOGO, list(linhas)))


def test_uma_entrada_vai_o_texto_padrao_inteiro():
    assert _msg(("405", "", "100")) == "PADRÃO 405"
    assert _msg(("405", "", "100"), ("405", "", "200")) == "PADRÃO 405"


def test_varias_entradas_viram_mensagem_curta():
    msg = _msg(("410", "", "1"), ("405", "", "1"))
    assert msg == "\n\n".join([SAUDACAO, ABERTURA, "1. Falta da data de atendimento.",
                               "2. Ausência de radiografia.", FECHAMENTO])


def test_sub_glosa_escolhe_a_entrada_especifica_nos_dois_formatos():
    # "5" (catálogo importado) e "438.9" (gravado pela tela) casam com a sub-glosa lida do relatório
    assert _msg(("476", "5", "1")) == "PADRÃO 476.5"
    assert _msg(("438", "9", "1")) == "PADRÃO 438.9"


def test_sub_glosa_sem_entrada_propria_usa_a_geral():
    assert _msg(("476", "9", "1")) == "PADRÃO 476 GERAL"
    assert _msg(("476", "", "1")) == "PADRÃO 476 GERAL"


def test_entrada_de_duas_glosas_nao_se_repete():
    assert _msg(("420", "", "1"), ("430", "", "1")) == "PADRÃO 420"


def test_glosa_de_fraude_e_sem_texto_ficam_de_fora():
    assert _msg(("46", "", "1")) == ""
    assert _msg(("999", "", "1")) == ""
    assert _msg(("463", "", "1"), ("438", "33", "1")) == ""
    assert _msg(("438", "32", "1"), ("405", "", "1")) == "PADRÃO 405"
    assert _msg(("438", "3", "1"), ("405", "", "1")).count("\n1. ") == 1  # a 438 geral entra, a 438.33 não


def test_mesma_orientacao_junta_os_desvios_em_um_item():
    msg = _msg(("447", "", "1"), ("448", "5", "1"), ("405", "", "1"))
    assert "1. Falta da data de atendimento." in msg
    assert ("2. Conduto subobturado.\n   Desvio de trajeto.\n   "
            "Não é recomendada a cobrança nessa condição.") in msg


def test_entrada_sem_desvio_curto_usa_o_titulo():
    catalogo = [_t("a", "1", titulo="X - FALTA DE ASSINATURA"), _t("b", "2", desvio="Outro.")]
    msg = montar_mensagem(entradas_da_mensagem(catalogo, [("1", "", ""), ("2", "", "")]))
    assert "1. Falta de assinatura." in msg and "2. Outro." in msg


def test_procedimento_restringe_a_entrada():
    catalogo = [_t("geral", "10", "GERAL"), _t("so_731", "10", "SÓ 731", procs="731")]
    assert montar_mensagem(entradas_da_mensagem(catalogo, [("10", "", "731")])) == "SÓ 731"
    assert montar_mensagem(entradas_da_mensagem(catalogo, [("10", "", "100")])) == "GERAL"


def test_linhas_da_tabela():
    df = pd.DataFrame([{"Glosa": "476", "Cód. Sub-Glosa": "5", "Cód. Procedimento": "260"},
                       {"Glosa": "405", "Cód. Sub-Glosa": None, "Cód. Procedimento": "100"}])
    assert linhas_da_tabela(df) == [("476", "5", "260"), ("405", "", "100")]


def test_dados_do_texto_so_levam_a_versao_curta_quando_informada():
    from shared.database import DatabaseManager
    db = DatabaseManager.__new__(DatabaseManager)
    sem = db._dados_texto_prestador("t", "1", "x", "u", "", "", None, None)
    assert "desvio_curto" not in sem and "orientacao_curta" not in sem
    com = db._dados_texto_prestador("t", "1", "x", "u", "", "", "Desvio.", "")
    assert com["desvio_curto"] == "Desvio." and com["orientacao_curta"] == ""
