import hashlib
import re
import uuid

import pandas as pd
import streamlit as st

from core import marca
from core.settings import ROLES_RELATORIO_AUDITORIA
from services.relatorio_5302.parser_strategy import processar_csv, processar_pdf
from services.relatorio_auditoria.achados import (
    agrupar_por_guia,
    aplicar_marca,
    atualizar_padrao,
    descrever_itens,
    guias_nao_citadas,
    incluir_achado,
    legenda_das_gtos,
    link_do_achado,
    pede_link,
    pede_outras_guias,
    pendencias,
    relacionar,
    relato_editado,
    resumo_linhas,
    separar,
    sugerir_achados,
    tem_conteudo,
    variar_aberturas,
)
from services.relatorio_auditoria.cache_imagens import cache_de_imagens, imagens_do_rascunho
from services.relatorio_auditoria.componentes import imagens_coladas, marcar_imagem, registrar
from services.relatorio_auditoria.documento import extrair_documento
from services.relatorio_auditoria.imagens import transformar_imagem
from services.relatorio_auditoria.itens import ler_itens
from services.relatorio_auditoria.pdf import pptx_para_pdf
from services.relatorio_auditoria.rascunho import ids_das_imagens, restaurar, serializar
from services.relatorio_auditoria.slides import (
    MODELO,
    gerar_pptx,
    paginas_do_achado,
    preparar_imagem,
    textos_extras,
    rotulo_documento,
    titulo_achado,
)
from shared.database import DatabaseManager

st.set_page_config(page_title="Relatório de Auditoria", page_icon=marca.ICONE, layout="wide")

if not st.session_state.get("logado", False):
    st.warning("Você precisa fazer login na página inicial para acessar esta ferramenta.")
    st.stop()

if st.session_state.get("role_interno") not in ROLES_RELATORIO_AUDITORIA:
    st.error("Você não tem permissão para acessar este módulo.")
    st.stop()

if "db" not in st.session_state:
    st.session_state.db = DatabaseManager()

estado = st.session_state
CAMPOS_CAPA = ("mes", "prestador", "documento", "cidade", "uf")


def _usuario() -> str:
    return str(estado.get("usuario_id") or "")


def _limpar_estado():
    versao = estado.get("ra_versao_upload", 0) + 1
    for chave in [k for k in estado.keys() if str(k).startswith("ra_")]:
        del estado[chave]
    estado.ra_versao_upload = versao  # key nova: senão o uploader traria os arquivos antigos de volta


def _apagar_rascunho():
    estado.db.apagar_rascunho_relatorio(_usuario())
    cache_de_imagens().esquecer(_usuario())
    estado.rascunho_assinatura, estado.rascunho_imagens = None, set()


def _reiniciar():
    if _usuario() and estado.get("rascunho_usuario") == _usuario():
        try:
            _apagar_rascunho()
        except Exception as erro:
            st.error(f"Não foi possível apagar o rascunho salvo: {erro}")
            return
    _limpar_estado()


def _carregar_rascunho():
    """Uma vez por sessão e por usuário. Enquanto não conseguir ler, também não grava: gravar por cima
    apagaria o rascunho que está no banco."""
    usuario = _usuario()
    dono = estado.get("rascunho_usuario")
    if not usuario or dono == usuario:
        return
    if dono:  # outro login na mesma sessão do navegador
        _limpar_estado()
        _iniciar_estado()
        del estado["rascunho_usuario"]
    aviso = "O rascunho está indisponível: o que você fizer agora não será salvo."
    if estado.ra_achados or estado.ra_arquivos:
        st.warning(aviso + " Recarregue a página para tentar de novo.")
        return
    try:
        salvo = estado.db.carregar_rascunho_relatorio(usuario)
        gravadas, imagens = [], {}
        if salvo:
            gravadas = estado.db.listar_ids_imagens_rascunho(usuario)
            usadas = [i for i in ids_das_imagens(salvo[0]) if i in set(gravadas)]
            imagens = imagens_do_rascunho(estado.db, usuario, usadas, cache_de_imagens())
        valores, perdidas = restaurar(salvo[0], imagens) if salvo else ({}, 0)
    except Exception as erro:
        st.warning(f"{aviso} ({erro})")
        return
    for chave, valor in valores.items():
        estado[chave] = valor
    for achado in estado.ra_achados:
        atualizar_padrao(achado)  # texto padrão que ninguém editou acompanha a redação atual
    estado.rascunho_usuario = usuario
    estado.rascunho_imagens = set(gravadas)  # inclui as órfãs, que o próximo salvamento apaga
    # None = não há nada no banco; "" = há, e ainda não foi comparado com a tela
    estado.rascunho_assinatura = "" if salvo else None
    if salvo:
        quando = pd.Timestamp(salvo[1]).tz_convert("America/Sao_Paulo").strftime("%d/%m às %H:%M")
        st.info(f"Rascunho de {quando} restaurado. Para começar do zero, use \"Novo relatório\".")
    if perdidas:
        st.warning(f"{perdidas} imagem(ns) do rascunho não foram encontradas: anexe de novo.")


def _salvar_rascunho():
    usuario = _usuario()
    if not usuario or estado.get("rascunho_usuario") != usuario:
        return
    try:
        if not (estado.ra_achados or estado.ra_arquivos):
            if estado.rascunho_assinatura is not None:
                _apagar_rascunho()
            return
        texto, imagens = serializar(estado, CAMPOS_CAPA)
        assinatura = hashlib.md5(texto.encode("utf-8")).hexdigest()
        if assinatura == estado.rascunho_assinatura:
            return
        estado.db.salvar_rascunho_relatorio(usuario, texto)
        for imagem_id in set(imagens) - estado.rascunho_imagens:
            estado.db.salvar_imagem_rascunho(usuario, imagem_id, imagens[imagem_id])
            cache_de_imagens().guardar(usuario, imagem_id, imagens[imagem_id])  # já está aqui: não baixar
            estado.rascunho_imagens.add(imagem_id)
        for imagem_id in estado.rascunho_imagens - set(imagens):
            estado.db.apagar_imagem_rascunho(usuario, imagem_id)
            cache_de_imagens().esquecer(usuario, imagem_id)
            estado.rascunho_imagens.discard(imagem_id)
        estado.rascunho_assinatura = assinatura
    except Exception as erro:
        st.warning(f"O rascunho não foi salvo: {erro}")


def _iniciar_estado():
    estado.setdefault("ra_achados", [])
    estado.setdefault("ra_arquivos", {})   # hash do arquivo -> {nome, meta, glosas}
    estado.setdefault("ra_selecionado", None)
    estado.setdefault("ra_versao_lista", 0)
    estado.setdefault("ra_versao_upload", 0)
    estado.setdefault("ra_capa_mes", pd.Timestamp.now(tz="America/Sao_Paulo").strftime("%m/%Y"))
    for campo in CAMPOS_CAPA:
        # reatribuir impede o Streamlit de descartar o valor ao trocar de tela
        estado[f"ra_capa_{campo}"] = estado.get(f"ra_capa_{campo}", "")


def _novo_achado(processo="", producao="", guias=None, referencias=None, itens=None):
    achado = {
        "id": uuid.uuid4().hex[:8], "processo": processo, "producao": producao, "guias": guias or [],
        "relato": "", "relato_padrao": "", "link": "", "imagens": [], "outras_guias": [], "extras": [],
        "referencias": referencias or {}, "itens": itens or {},
    }
    atualizar_padrao(achado)
    return achado


def _achado_da_guia(dados, guia, linhas):
    """Achado já com o relato padrão, a partir das glosas da guia num arquivo importado."""
    return _novo_achado(
        dados["processo"], dados["producao"], [guia], {guia: resumo_linhas(linhas)},
        {guia: descrever_itens(linhas, dados["itens"])})


def _separar_guias(texto: str) -> list:
    return [g for g in re.split(r"[,;\s]+", texto) if g]


def _sincronizar_editor():
    """Copia o que acabou de ser digitado antes de desenhar a lista (senão ela anda um passo atrás)."""
    achado = next((a for a in estado.ra_achados if a["id"] == estado.ra_selecionado), None)
    if achado is None:
        return
    aid = achado["id"]
    chaves = {
        "processo": f"ra_proc_{aid}", "producao": f"ra_prod_{aid}",
        "relato": f"ra_relato_{aid}_{achado.get('revisao', 0)}",
        "link": f"ra_link_{aid}_{achado.get('revisao', 0)}",
    }
    for campo, chave in chaves.items():
        if chave in estado:
            achado[campo] = estado[chave]
    for extra in achado.get("extras", []):
        chave = f"ra_extra_{extra['id']}"
        if chave in estado:
            extra["texto"] = estado[chave]
    # sem isto, digitar a legenda e clicar direto em "Novo achado" apagava o texto
    for imagem in achado["imagens"]:
        chave = f"ra_leg_{imagem['id']}_{imagem.get('versao_legenda', 0)}"
        if chave in estado:
            imagem["legenda"] = estado[chave]
    listas = {
        "guias": f"ra_guias_{aid}_{len(achado['guias'])}_{achado.get('revisao', 0)}",
        "outras_guias": f"ra_outrasg_{aid}_{achado.get('revisao', 0)}",
    }
    mudou = False
    for campo, chave in listas.items():
        if chave in estado and _separar_guias(estado[chave]) != achado[campo]:
            achado[campo] = _separar_guias(estado[chave])
            mudou = True
    if mudou and atualizar_padrao(achado):
        achado["revisao"] = achado.get("revisao", 0) + 1  # o campo do relato precisa refletir


def _carregar_modelo():
    """Modelo guardado no Supabase, lido uma vez por sessão. Sem ele, usa o arquivo local (desenvolvimento)."""
    # sem o prefixo ra_: "Novo relatório" não precisa baixar de novo
    if "modelo_relatorio" not in estado:
        try:
            dados = estado.db.carregar_modelo_relatorio()
        except Exception as erro:
            st.error(f"Não foi possível ler o modelo do relatório: {erro}")
            return MODELO.read_bytes() if MODELO.exists() else None
        estado.modelo_relatorio = dados or (MODELO.read_bytes() if MODELO.exists() else None)
    return estado.modelo_relatorio


def _anexar_imagem(achado, nome, dados) -> bool:
    try:
        dados_img, _, _ = preparar_imagem(dados)
    except Exception:
        st.error(f"{nome} não é uma imagem válida.")
        return False
    achado["imagens"].append({
        "id": uuid.uuid4().hex[:8], "nome": nome, "dados": dados_img,
        "legenda": "", "destaques": [], "zoom": None,
    })
    return True


def _legendar_pelas_gtos(imagem: dict, chave: str):
    imagem["gtos"] = estado[chave]
    imagem["legenda"] = legenda_das_gtos(imagem["gtos"])
    imagem["versao_legenda"] = imagem.get("versao_legenda", 0) + 1  # key nova: o campo mostra o texto novo


def _evento_novo(numero) -> bool:
    """Cada ação dos componentes vale uma vez só, mesmo que reapareça num rerun."""
    vistos = estado.setdefault("ra_eventos", [])
    if numero in vistos:
        return False
    estado.ra_eventos = (vistos + [numero])[-50:]
    return True


def _selecionar(achado_id):
    """Muda o achado em edição e zera a seleção da tabela (senão ela venceria a escolha)."""
    estado.ra_selecionado = achado_id
    estado.ra_versao_lista += 1


def _local_pela_5201(processo: str):
    try:
        registro = estado.db.buscar_status_processo(processo)
    except Exception:
        return None
    if not registro:
        return None
    return {c: str(registro.get(c.upper()) or "").strip() for c in ("cidade", "uf", "prestador")}


def _importar_5302(arquivo):
    chave = hashlib.md5(arquivo.getvalue()).hexdigest()
    if chave in estado.ra_arquivos:
        return
    leitor = processar_csv if arquivo.name.lower().endswith(".csv") else processar_pdf
    try:
        glosas, meta = leitor(arquivo)
    except Exception as erro:
        st.error(f"Não foi possível ler {arquivo.name}: {erro}")
        return

    processo = str(meta.get("processo") or "").strip()
    processo = "" if processo == "Desconhecido" else processo
    producao = str(meta.get("producao") or "").strip()
    producao = "" if producao == "Desconhecida" else producao
    prestador = str(meta.get("prestador") or "").strip()
    prestador = "" if prestador == "Desconhecido" else prestador
    local = _local_pela_5201(processo) if processo else None
    try:
        documento = extrair_documento(arquivo.name, arquivo.getvalue())
    except Exception:
        documento = ""
    try:
        itens = ler_itens(arquivo.name, arquivo.getvalue())
    except Exception:
        itens = []  # sem os itens o relato começa sem o dente

    estado.ra_arquivos[chave] = {
        "nome": arquivo.name, "processo": processo, "producao": producao, "prestador": prestador,
        "glosas": glosas, "itens": itens, "na_5201": bool(local),
    }
    # só preenche o que está vazio: o que o auditor digitou não é sobrescrito
    preencher = {"prestador": prestador or (local or {}).get("prestador", ""), "documento": documento,
                 "cidade": (local or {}).get("cidade", ""), "uf": (local or {}).get("uf", "")}
    for campo, valor in preencher.items():
        if valor and not estado[f"ra_capa_{campo}"].strip():
            estado[f"ra_capa_{campo}"] = valor

    existentes = {(a["processo"], g) for a in estado.ra_achados for g in a["guias"]}
    for sugestao in sugerir_achados(glosas):
        if (processo, sugestao["guia"]) not in existentes:
            incluir_achado(estado.ra_achados, _achado_da_guia(
                estado.ra_arquivos[chave], sugestao["guia"], sugestao["linhas"]))
    if estado.ra_achados and not estado.ra_selecionado:
        estado.ra_selecionado = estado.ra_achados[0]["id"]


_iniciar_estado()
registrar()

col_titulo, col_novo = st.columns([5, 1], vertical_alignment="bottom")
with col_titulo:
    st.title("Relatório de auditoria")
    st.caption(
        "Envie a 5302, escreva o relato, anexe as imagens e baixe o PowerPoint ou o PDF. "
        "O rascunho é salvo automaticamente."
    )
with col_novo:
    with st.popover("Novo relatório", use_container_width=True):
        st.caption("Apaga tudo o que foi preenchido nesta tela.")
        st.button("Apagar e recomeçar", on_click=_reiniciar, use_container_width=True)

_carregar_rascunho()

# --- 1. 5302 ---------------------------------------------------------------
st.markdown("### 1. Relatório 5302")
arquivos = st.file_uploader(
    "5302 (.pdf ou .csv), um ou mais processos", type=["pdf", "csv"], accept_multiple_files=True,
    key=f"ra_upload_{estado.ra_versao_upload}",
)
if arquivos:
    with st.spinner("Lendo a 5302..."):
        for arquivo in arquivos:
            _importar_5302(arquivo)

for dados in estado.ra_arquivos.values():
    qtd = len(sugerir_achados(dados["glosas"]))
    st.success(
        f"{dados['nome']} — processo **{dados['processo'] or 'não identificado'}**, produção "
        f"**{dados['producao'] or 'não identificada'}**: {qtd} guia(s) com glosa do relatório."
    )
    if dados["processo"] and not dados["na_5201"]:
        st.caption(f"Processo {dados['processo']} não encontrado na 5201: preencha cidade/UF na capa.")
prestadores = sorted({d["prestador"] for d in estado.ra_arquivos.values() if d["prestador"]})
if len(prestadores) > 1:
    st.warning("Os arquivos são de prestadores diferentes: " + "; ".join(prestadores))

# --- 2. Capa ---------------------------------------------------------------
st.markdown("### 2. Capa")
c1, c2, c3 = st.columns([4, 2, 1])
c1.text_input("Prestador", key="ra_capa_prestador")
c2.text_input(
    f"{rotulo_documento(estado.ra_capa_documento)} (só o número)", key="ra_capa_documento",
    help="Preenchido pela 5302; confira antes de gerar.")
c3.text_input("Mês", key="ra_capa_mes")
c4, c5, _ = st.columns([4, 1, 2])
c4.text_input("Cidade", key="ra_capa_cidade")
c5.text_input("UF", key="ra_capa_uf", max_chars=2)

# --- 3. Achados ------------------------------------------------------------
st.markdown("### 3. Achados")
col_lista, col_form = st.columns([2, 3], gap="large")

with col_lista:
    _sincronizar_editor()
    achados = estado.ra_achados
    variar_aberturas(achados)
    if achados:
        st.caption("Só vai pro arquivo o achado em que você mexer (relato, imagem ou campo da glosa). "
                   "Guias relacionadas aparecem juntas, com \"+\".")
        tabela = pd.DataFrame([{
            "#": i + 1,
            "Vai": "sim" if tem_conteudo(a) else "não",
            "Guias": " + ".join(a["guias"]) or "(sem guia)",
            "Processo": a["processo"],
            "Relato": "editado" if relato_editado(a) else ("padrão" if a["relato"].strip() else "falta"),
            "Imagens": len(a["imagens"]),
        } for i, a in enumerate(achados)])
        evento = st.dataframe(
            tabela, use_container_width=True, hide_index=True, on_select="rerun",
            selection_mode="single-row", key=f"ra_lista_{estado.ra_versao_lista}",
        )
        linhas = evento.selection.rows
        if linhas and linhas[0] < len(achados):
            estado.ra_selecionado = achados[linhas[0]]["id"]
    else:
        st.info("Nenhum achado ainda. Envie a 5302 ou crie um.")

    if st.button("Novo achado", use_container_width=True):
        ultimo = list(estado.ra_arquivos.values())[-1] if estado.ra_arquivos else {}
        novo = _novo_achado(ultimo.get("processo", ""), ultimo.get("producao", ""))
        estado.ra_achados.append(novo)
        _selecionar(novo["id"])
        st.rerun()

    ja_incluidas = {(a["processo"], g) for a in estado.ra_achados for g in a["guias"]}
    opcoes = {}
    for dados in estado.ra_arquivos.values():
        for guia, linhas_guia in agrupar_por_guia(dados["glosas"]).items():
            if (dados["processo"], guia) not in ja_incluidas:
                opcoes[f"{guia} — {resumo_linhas(linhas_guia)}"] = (dados, guia, linhas_guia)
    if opcoes:
        with st.expander(f"Incluir outras glosas ({len(opcoes)} guia(s))"):
            escolhidas = st.multiselect(
                "Guias", list(opcoes), key=f"ra_outras_{estado.ra_versao_lista}", placeholder="Escolha as guias")
            if st.button("Incluir", disabled=not escolhidas, use_container_width=True):
                for rotulo in escolhidas:
                    dados, guia, linhas_guia = opcoes[rotulo]
                    novo = _achado_da_guia(dados, guia, linhas_guia)
                    incluir_achado(estado.ra_achados, novo)
                _selecionar(novo["id"])
                st.rerun()

achado = next((a for a in estado.ra_achados if a["id"] == estado.ra_selecionado), None)

with col_form:
    if achado is None:
        st.caption("Selecione um achado na lista para editar.")
    else:
        aid = achado["id"]
        posicao = estado.ra_achados.index(achado)
        st.markdown(f"**Editando o achado {posicao + 1}**")
        referencias = [f"{g}: {achado['referencias'][g]}" for g in achado["guias"] if g in achado["referencias"]]
        if referencias:
            st.caption("Na 5302 (só consulta, não vai pro slide) — " + " | ".join(referencias))

        f1, f2 = st.columns(2)
        achado["processo"] = f1.text_input("Processo", achado["processo"], key=f"ra_proc_{aid}")
        achado["producao"] = f2.text_input("Produção", achado["producao"], key=f"ra_prod_{aid}")
        # a key leva o conteúdo: juntar achados muda a lista e o campo precisa refletir
        guias_atual = ", ".join(achado["guias"])
        guias_txt = st.text_input(
            "Guias (separadas por vírgula)", guias_atual,
            key=f"ra_guias_{aid}_{len(achado['guias'])}_{achado.get('revisao', 0)}")
        achado["guias"] = _separar_guias(guias_txt)

        outros = {
            f"{' + '.join(o['guias']) or '(sem guia)'} · achado {n + 1}": o
            for n, o in enumerate(estado.ra_achados) if o["id"] != aid and o["processo"] == achado["processo"]
        }
        if outros:
            r1, r2 = st.columns([4, 1], vertical_alignment="bottom")
            juntar = r1.multiselect(
                "Relacionar com outras guias da lista (mesmo processo)", list(outros),
                key=f"ra_juntar_{aid}_{estado.ra_versao_lista}", placeholder="Escolha uma ou mais guias")
            if r2.button("Relacionar", key=f"ra_btn_juntar_{aid}", disabled=not juntar, use_container_width=True):
                for rotulo in juntar:
                    relacionar(achado, outros[rotulo])
                    estado.ra_achados.remove(outros[rotulo])
                achado["revisao"] = achado.get("revisao", 0) + 1
                _selecionar(aid)
                st.rerun()
        if len(achado["guias"]) > 1:
            s1, s2 = st.columns([4, 1], vertical_alignment="bottom")
            tirar = s1.selectbox(
                "Desfazer relação", achado["guias"], index=None, placeholder="Escolha a guia a separar",
                key=f"ra_separar_{aid}_{estado.ra_versao_lista}")
            if s2.button("Separar", key=f"ra_btn_separar_{aid}", disabled=not tirar, use_container_width=True):
                solta = separar(achado, tirar)
                estado.ra_achados.insert(posicao + 1, _novo_achado(
                    achado["processo"], achado["producao"], solta["guias"], solta["referencias"], solta["itens"]))
                achado["revisao"] = achado.get("revisao", 0) + 1
                _selecionar(aid)
                st.rerun()

        if pede_outras_guias(achado):
            outras_txt = st.text_input(
                "Guias de outros processos com a mesma imagem"
                + (" (opcional)" if len(achado["guias"]) > 1 else " (obrigatório se não relacionar acima)"),
                ", ".join(achado["outras_guias"]), key=f"ra_outrasg_{aid}_{achado.get('revisao', 0)}",
                placeholder="Números das guias, separados por vírgula",
                help="As guias deste processo você relaciona acima; aqui entram as que não estão na lista.")
            achado["outras_guias"] = _separar_guias(outras_txt)

        achado["relato"] = st.text_area(
            "Relato", achado["relato"], height=130, key=f"ra_relato_{aid}_{achado.get('revisao', 0)}",
            placeholder="Prestador solicitou ..., porém, ...",
        )
        if pede_link(achado):
            achado["link"] = st.text_input(
                "Link da imagem encontrada na internet", achado["link"],
                key=f"ra_link_{aid}_{achado.get('revisao', 0)}")

        colagem = imagens_coladas(f"ra_colar_{aid}")
        if colagem and _evento_novo(colagem[0]):
            for numero, dados_colados in enumerate(colagem[1], len(achado["imagens"]) + 1):
                _anexar_imagem(achado, f"colada {numero}", dados_colados)
            st.rerun()

        novas = st.file_uploader(
            "Ou escolha arquivos de imagem", type=["png", "jpg", "jpeg", "webp", "bmp"], accept_multiple_files=True,
            key=f"ra_img_{aid}_{estado.ra_versao_upload}",
        )
        if novas:
            validas = [_anexar_imagem(achado, a.name, a.getvalue()) for a in novas]
            # troca a key pro uploader esvaziar; sem isso a imagem removida voltaria
            estado.ra_versao_upload += 1
            if all(validas):
                st.rerun()

        if achado["imagens"]:
            achado["imagens_separadas"] = st.toggle(
                "Imagens em slide separado do texto", achado.get("imagens_separadas", False),
                key=f"ra_sep_{aid}_{achado.get('revisao', 0)}",
                help="O primeiro slide leva o relato; as imagens vão no slide seguinte.")

        for i, imagem in enumerate(achado["imagens"]):
            iid = imagem["id"]
            with st.container(border=True):
                evento = marcar_imagem(imagem, f"ra_marca_{iid}")
                if evento and _evento_novo(evento["n"]):
                    aplicar_marca(imagem, evento)
                    st.rerun()
                if pede_outras_guias(achado):
                    gtos = list(dict.fromkeys(achado["guias"] + achado["outras_guias"]))
                    chave_gtos = f"ra_gtos_{iid}_{'_'.join(gtos)}"  # lista nova, campo novo
                    st.multiselect(
                        "GTOs em que esta imagem aparece (preenche a legenda)", gtos,
                        default=[g for g in imagem.get("gtos", []) if g in gtos], key=chave_gtos,
                        placeholder="Escolha as GTOs", on_change=_legendar_pelas_gtos, args=(imagem, chave_gtos))
                col_legenda, b1, b2 = st.columns([3, 1, 1], vertical_alignment="bottom")
                imagem["legenda"] = col_legenda.text_input(
                    f"Legenda da imagem {i + 1}", imagem["legenda"],
                    key=f"ra_leg_{iid}_{imagem.get('versao_legenda', 0)}")
                if b1.button("Subir imagem", key=f"ra_sobe_{iid}", disabled=i == 0, use_container_width=True):
                    achado["imagens"].insert(i - 1, achado["imagens"].pop(i))
                    st.rerun()
                if b2.button("Remover", key=f"ra_rem_{iid}", use_container_width=True):
                    achado["imagens"].pop(i)
                    st.rerun()
                g1, g2, _ = st.columns([1, 1, 3])
                for coluna, operacao, rotulo in ((g1, "girar", "Girar 90°"), (g2, "espelhar", "Espelhar")):
                    if coluna.button(rotulo, key=f"ra_{operacao}_{iid}", use_container_width=True):
                        transformar_imagem(imagem, operacao)
                        st.rerun()

        extras = achado.setdefault("extras", [])
        for i, extra in enumerate(extras):
            e1, e2 = st.columns([4, 1], vertical_alignment="bottom")
            extra["texto"] = e1.text_area(
                f"Slide complementar {i + 1}", extra["texto"], height=100, key=f"ra_extra_{extra['id']}",
                placeholder="O que mais precisa ser dito sobre este achado")
            if e2.button("Remover slide", key=f"ra_rem_extra_{extra['id']}", use_container_width=True):
                extras.pop(i)
                st.rerun()
        if st.button("Adicionar slide complementar", key=f"ra_add_extra_{aid}",
                     help="Slide só de texto, logo depois dos slides deste achado."):
            extras.append({"id": uuid.uuid4().hex[:8], "texto": ""})
            st.rerun()

        st.divider()
        a1, a2, a3 = st.columns(3)
        if a1.button("Subir", key=f"ra_up_{aid}", disabled=posicao == 0, use_container_width=True):
            estado.ra_achados.insert(posicao - 1, estado.ra_achados.pop(posicao))
            _selecionar(aid)
            st.rerun()
        if a2.button("Descer", key=f"ra_down_{aid}", disabled=posicao == len(estado.ra_achados) - 1,
                     use_container_width=True):
            estado.ra_achados.insert(posicao + 1, estado.ra_achados.pop(posicao))
            _selecionar(aid)
            st.rerun()
        if a3.button("Excluir achado", key=f"ra_del_{aid}", use_container_width=True):
            estado.ra_achados.pop(posicao)
            vizinho = estado.ra_achados[min(posicao, len(estado.ra_achados) - 1)]["id"] if estado.ra_achados else None
            _selecionar(vizinho)
            st.rerun()

# --- 4. Geração ------------------------------------------------------------
st.markdown("### 4. Gerar")
capa = {campo: estado[f"ra_capa_{campo}"] for campo in CAMPOS_CAPA}

avisos = []
if not capa["prestador"].strip():
    avisos.append("Capa sem prestador.")
if capa["documento"].strip() and rotulo_documento(capa["documento"]) == "CPF/CNPJ":
    avisos.append("O documento da capa não tem 11 (CPF) nem 14 (CNPJ) dígitos.")
for campo, nome in (("documento", "CPF/CNPJ"), ("cidade", "cidade"), ("uf", "UF")):
    if not capa[campo].strip():
        avisos.append(f"Capa sem {nome}.")
# o link de um achado que deixou de ser 438.32 (guia separada) não vai pro slide
incluidos = [{**a, "link": link_do_achado(a)} for a in estado.ra_achados if tem_conteudo(a)]
em_branco = len(estado.ra_achados) - len(incluidos)
bloqueios = []
for n, a in enumerate(estado.ra_achados, 1):
    if not tem_conteudo(a):
        continue
    bloqueios += [f"Achado {n}: {falta}." for falta in pendencias(a)]
    if guias_nao_citadas(a):
        avisos.append(f"Achado {n}: o relato não cita a(s) guia(s) {', '.join(guias_nao_citadas(a))}.")
    faltas = [rotulo for rotulo, ok in (
        ("processo", a["processo"].strip()), ("produção", a["producao"].strip()), ("guia", a["guias"]),
        ("relato", a["relato"].strip()), ("imagem", a["imagens"]),
    ) if not ok]
    if faltas:
        avisos.append(f"Achado {n}: sem {', '.join(faltas)}.")
    if len(a["relato"]) > 900:
        avisos.append(f"Achado {n}: relato longo, confira se coube no slide.")

if avisos:
    with st.expander(f"{len(avisos)} ponto(s) para conferir (não impedem a geração)", expanded=len(avisos) <= 6):
        st.markdown("\n".join(f"- {a}" for a in avisos))

if em_branco:
    st.info(f"{em_branco} achado(s) sem alteração (texto padrão, sem imagem) ficam fora do arquivo.")
if bloqueios:
    st.error("Falta preencher antes de gerar:\n\n" + "\n".join(f"- {b}" for b in bloqueios))
total_slides = 2 + sum(len(paginas_do_achado(a)) + len(textos_extras(a)) for a in incluidos)
if incluidos:
    st.caption(f"{total_slides} slides: capa, {total_slides - 2} de achados e fechamento. "
               f"Primeiro título: {titulo_achado(incluidos[0])}")

modelo = _carregar_modelo()
if modelo is None:
    st.warning("O modelo do relatório não foi encontrado. Um Admin ou Gestor envia em Configurações.")
sem_modelo = modelo is None

# assinatura do conteúdo: depois de qualquer edição, o arquivo antigo some e precisa gerar de novo
assinatura = hashlib.md5(repr((capa, hashlib.md5(modelo or b"").hexdigest(), [
    {**{k: v for k, v in a.items() if k != "imagens"},
     "imagens": [{k: v for k, v in i.items() if k != "dados"} for i in a["imagens"]]}
    for a in estado.ra_achados
])).encode("utf-8")).hexdigest()

if st.button("Gerar relatório", type="primary", disabled=sem_modelo or not incluidos or bool(bloqueios)):
    try:
        with st.spinner("Montando os slides..."):
            pptx = gerar_pptx(capa, incluidos, modelo)
            estado.ra_arquivo_gerado = (assinatura, pptx, None)
            estado.ra_arquivo_gerado = (assinatura, pptx, pptx_para_pdf(pptx))
    except Exception as erro:
        # se só o PDF falhar, o .pptx continua disponível
        st.error(f"Não foi possível gerar o arquivo: {erro}")

gerado = estado.get("ra_arquivo_gerado")
if gerado and gerado[0] == assinatura and not bloqueios:
    nome_limpo = re.sub(r'[\\/:*?"<>|]+', " ", capa["prestador"]).strip() or "PRESTADOR"
    d1, d2, _ = st.columns([1, 1, 3])
    d1.download_button(
        "Baixar .pptx", gerado[1], file_name=f"RELATÓRIO - {nome_limpo}.pptx",
        mime="application/vnd.openxmlformats-officedocument.presentationml.presentation", use_container_width=True,
    )
    if gerado[2]:
        d2.download_button(
            "Baixar PDF", gerado[2], file_name=f"RELATÓRIO - {nome_limpo}.pdf", mime="application/pdf",
            use_container_width=True,
        )

_salvar_rascunho()
