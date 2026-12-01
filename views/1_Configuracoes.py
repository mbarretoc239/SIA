from datetime import date

import streamlit as st
from core import marca
import pandas as pd
import io
from shared.database import DatabaseManager, TursoIndisponivelError

from core.amostragem import (
    buscar_analise_integral_cache,
    listar_processos_par_cache,
    buscar_glosas_5310_por_processo_cache,
    buscar_guias_ia_por_processo_cache,
    buscar_guias_liberadas_ia_por_processo_cache,
    buscar_imagem_por_guias_cache,
    buscar_status_processo_cache,
    carregar_processos_turso,
    preparar_registros_base_ia,
    preparar_registros_imagem,
    preparar_registros_5310,
)
from core.cluster_municipios import preparar_registros_cluster, carregar_mapa_cluster
from core.farol_mensal import carregar_glosas_5310, carregar_processos_ia
from core.fila_operacional import aplicar_relatorio_5201
from core.relatorio_5201 import carregar_dados_atuais, ler_relatorio_5201, montar_registros, _norm
from core.settings import (
    carregar_alinhamentos_cache,
    carregar_excecoes_modulos_cache,
    carregar_meus_links_cache,
    carregar_permissoes_modulos_cache,
    carregar_textos_prestador_cache,
    limpar_caches_alinhamentos,
    listar_links_padrao_cache,
    listar_usuarios_cache,
)
from services.relatorio_5302.glosa_matcher import carregar_mapa_subglosas, carregar_mapa_procedimentos
from services.relatorio_auditoria.slides import gerar_pptx
from shared.ui import alerta_turso_indisponivel, estilizar_botoes_exclusao

st.set_page_config(page_title="Configurações", page_icon=marca.ICONE, layout="wide")
estilizar_botoes_exclusao()

if not st.session_state.get("logado", False):
    st.warning("Você precisa fazer login na página inicial para acessar as configurações.")
    st.stop()

if "db" not in st.session_state:
    st.session_state.db = DatabaseManager()
db = st.session_state.db

def _flash(mensagem: str, tipo: str = "success"):
    """Guarda uma mensagem pra mostrar na PRÓXIMA execução do script (depois
    de um st.rerun()). Chamar st.success()/st.error() direto antes de
    st.rerun() só deixa a mensagem visível por uma fração de segundo -- o
    rerun troca a tela inteira antes do navegador conseguir renderizar por
    tempo suficiente pro usuário ler, dando a impressão de que a ação não
    funcionou. Usar isso + st.rerun() no lugar faz a mensagem sobreviver até
    a próxima execução, onde _renderizar_flash_mensagens() exibe e limpa."""
    st.session_state.setdefault("_flash_mensagens", []).append((tipo, mensagem))


def _renderizar_flash_mensagens():
    """Mostra e descarta as mensagens guardadas por _flash() -- chamado uma
    vez no topo da página, antes de qualquer nova ação poder disparar outro
    st.rerun()."""
    mensagens = st.session_state.pop("_flash_mensagens", [])
    for tipo, mensagem in mensagens:
        getattr(st, tipo)(mensagem)


role = st.session_state.get("role_interno", "Contas")
nome = st.session_state.get("auditor_nome", "Usuário")

st.title("Configurações")
st.caption("Gerencie seu perfil e, conforme seu nível de acesso, as regras e cadastros do sistema.")
_renderizar_flash_mensagens()

# Define quais abas o usuário tem acesso. Cada aba tem um id interno
# estável (nunca muda) separado do rótulo exibido (pode ser reescrito à
# vontade) — as seções abaixo se referenciam pelo id, nunca pelo texto,
# então renomear um rótulo nunca mais derruba a seção correspondente.
abas_definidas = []  # [(id_aba, rotulo_exibido)]
abas_definidas.append(("meu_perfil", "Meu Perfil"))
abas_definidas.append(("meus_links", "Meus Links Úteis"))

if role == "Admin":
    abas_definidas.append(("aprovacao_equipe", "Aprovação da Equipe"))

if role in ["Admin", "Gestor"]:
    abas_definidas.append(("permissoes", "Permissões de Acesso"))
    abas_definidas.append(("regras_amostragem", "Regras de Amostragem"))
    abas_definidas.append(("textos_prestadores", "Textos para Prestadores"))
    abas_definidas.append(("links_home", "Links Home"))
    abas_definidas.append(("tabelas_base", "Tabelas Base e Glosas"))
    abas_definidas.append(("importar_planilhas", "Importação de Planilhas"))
    abas_definidas.append(("modelo_relatorio", "Modelo do Relatório"))

if role == "Admin":
    abas_definidas.append(("debug_testes", "Debug/Testes"))

nomes_abas = [rotulo for _, rotulo in abas_definidas]
abas_por_id = dict(abas_definidas)

# st.tabs() perde a aba selecionada a cada rerun disparado por um widget de
# fora dele (upload de arquivo, clique em "Importar") -- qualquer ação
# dentro de uma aba jogava a tela de volta pra "Meu Perfil" (limitação
# conhecida do Streamlit: st.tabs não guarda estado entre reruns).
# segmented_control é um widget normal, guarda a seleção sozinho via `key`.
if st.session_state.get("config_aba_ativa") not in nomes_abas:
    st.session_state["config_aba_ativa"] = nomes_abas[0]
aba_selecionada = st.segmented_control(
    "Seção", nomes_abas, key="config_aba_ativa", label_visibility="collapsed",
)
if aba_selecionada is None:
    # Só acontece se clicar de novo na aba já ativa (desmarca) -- volta pra
    # primeira em vez de deixar a tela sem nenhuma seção visível.
    aba_selecionada = st.session_state["config_aba_ativa"] = nomes_abas[0]

# ==========================================
# ABA 1: MEU PERFIL (TODOS)
# ==========================================
if aba_selecionada == "Meu Perfil":
    st.subheader("Informações da Conta")
    st.info(f"**Nome:** {nome}\n\n**Equipe:** {st.session_state.get('equipe', 'N/A')}\n\n**Nível de Acesso (Role):** {role}")

# ==========================================
# ABA 2: LINKS ÚTEIS (TODOS)
# ==========================================
if "meus_links" in abas_por_id:
    if aba_selecionada == abas_por_id["meus_links"]:
        st.subheader("Meus Links")
        st.markdown("Cadastre aqui os links que você mais usa. Eles aparecerão na barra lateral para acesso rápido!")
        
        col_head_1, col_head_2 = st.columns([1, 3])
        with col_head_1:
            st.write("")
            if st.button("Adicionar Novo Link", type="primary", use_container_width=True, key="btn_add_meu_link"):
                st.session_state["meu_link_em_edicao"] = "NOVO"

        em_edicao = st.session_state.get("meu_link_em_edicao", None)
        if em_edicao:
            st.divider()
            st.subheader("Novo Link")
            with st.container(border=True):
                c1, c2 = st.columns([2, 3])
                with c1:
                    link_titulo = st.text_input("Título do Link", placeholder="Ex: Portal TUSS", key="ml_titulo")
                with c2:
                    link_url = st.text_input("URL (Endereço)", placeholder="Ex: https://...", key="ml_url")
                
                b1, b2, b3 = st.columns([2, 2, 8])
                if b1.button("Salvar", type="primary", use_container_width=True, key="ml_salvar"):
                    if link_titulo and link_url:
                        if db.inserir_link_util(st.session_state.get("usuario_id", ""), link_titulo, link_url):
                            _flash("Link salvo com sucesso!")
                            st.session_state["meu_link_em_edicao"] = None
                            carregar_meus_links_cache.clear()
                            st.rerun()
                        else:
                            st.error("Erro ao salvar link.")
                    else:
                        st.warning("Preencha o título e a URL.")
                if b2.button("Cancelar", use_container_width=True, key="ml_cancelar"):
                    st.session_state["meu_link_em_edicao"] = None
                    st.rerun()
                    
        st.divider()
        st.markdown("### Links Cadastrados")
        
        meus_links = carregar_meus_links_cache(st.session_state.get("usuario_id", ""))
        
        em_edicao_id = st.session_state.get("meu_link_editando_id", None)
        if em_edicao_id:
            link_alvo = next((l for l in meus_links if l.get('id') == em_edicao_id), None)
            if link_alvo:
                st.divider()
                st.subheader("Editar Título do Link")
                with st.container(border=True):
                    novo_tit = st.text_input("Novo Título", value=link_alvo.get("titulo", ""), key="ml_edit_tit")
                    c1, c2 = st.columns(2)
                    if c1.button("Salvar", type="primary", use_container_width=True):
                        if novo_tit:
                            if db.atualizar_titulo_link_util(link_alvo.get("id"), novo_tit):
                                st.session_state["meu_link_editando_id"] = None
                                carregar_meus_links_cache.clear()
                                st.rerun()
                    if c2.button("Cancelar", use_container_width=True):
                        st.session_state["meu_link_editando_id"] = None
                        st.rerun()
                st.divider()

        if not meus_links:
            st.info("Você ainda não possui links cadastrados.")
        else:
            for link in meus_links:
                with st.container(border=True):
                    col_btn, col_edit, col_del = st.columns([5, 1, 1])
                    with col_btn:
                        st.markdown(f"**{link.get('titulo')}** — [Acessar]({link.get('url')})")
                    with col_edit:
                        if st.button("Editar", key=f"edit_link_{link.get('id')}", use_container_width=True):
                            st.session_state["meu_link_editando_id"] = link.get('id')
                            st.rerun()
                    with col_del:
                        if st.button("Excluir", key=f"btn_excluir_link_{link.get('id')}", use_container_width=True):
                            if db.deletar_link_util(link.get('id')):
                                carregar_meus_links_cache.clear()
                                st.rerun()

# ==========================================
# ABA 3: APROVAÇÃO DE EQUIPE (ADMIN)
# ==========================================
if "aprovacao_equipe" in abas_por_id:
    if aba_selecionada == abas_por_id["aprovacao_equipe"]:
        st.subheader("Fila de Moderação de Cadastros")
        
        usuarios = listar_usuarios_cache()
        if not usuarios:
            st.warning("Nenhum usuário cadastrado no banco de dados ainda.")
        else:
            # Filtra apenas quem não é o próprio admin logado
            df_users = pd.DataFrame(usuarios)
            pendentes = df_users[df_users["status"] == "Pendente"]
            ativos = df_users[df_users["status"] == "Ativo"]
            
            st.markdown(f"**Cadastros Pendentes ({len(pendentes)})**")
            if pendentes.empty:
                st.success("A fila de aprovação está vazia!")
            else:
                for _, row in pendentes.iterrows():
                    with st.expander(f"⏳ {row['nome_completo']} ({row['usuario_sigo']})"):
                        c1, c2, c3 = st.columns(3)
                        with c1:
                            novo_status = st.selectbox("Status", ["Pendente", "Ativo", "Bloqueado"], key=f"s_{row['id']}", width=300)
                        with c2:
                            EQUIPES_CADASTRO = ["Contas", "Auditoria", "CISO", "Gestor"]
                            idx_equipe = EQUIPES_CADASTRO.index(row['equipe']) if row['equipe'] in EQUIPES_CADASTRO else 0
                            nova_equipe = st.selectbox("Equipe", EQUIPES_CADASTRO, index=idx_equipe, key=f"e_{row['id']}", width=300)
                        with c3:
                            ROLES_CADASTRO = ["Contas", "Auditor", "CISO", "Gestor", "Admin"]
                            idx_role = ROLES_CADASTRO.index(row['role_interno']) if row['role_interno'] in ROLES_CADASTRO else 0
                            novo_role = st.selectbox("Role do Sistema", ROLES_CADASTRO, index=idx_role, key=f"r_{row['id']}", width=300)
                        
                        col_save, col_del = st.columns(2)
                        with col_save:
                            if st.button("Salvar Alteração", key=f"btn_{row['id']}", type="primary", use_container_width=True):
                                if db.atualizar_usuario_admin(row['id'], novo_status, novo_role, nova_equipe):
                                    listar_usuarios_cache.clear()
                                    _flash("Usuário atualizado com sucesso!")
                                    st.rerun()
                                else:
                                    st.error("Erro ao atualizar usuário no Supabase.")
                        with col_del:
                            if st.button("Excluir", key=f"btn_excluir_pendente_{row['id']}", use_container_width=True):
                                if db.excluir_usuario(row['id'], role):
                                    listar_usuarios_cache.clear()
                                    _flash("Usuário excluído.")
                                    st.rerun()
                                else:
                                    st.error("Erro ao excluir usuário no Supabase.")
                                
            st.divider()
            st.markdown(f"**Usuários Ativos e Bloqueados ({len(ativos) + len(df_users[df_users['status'] == 'Bloqueado'])})**")
            st.dataframe(df_users[df_users["status"] != "Pendente"][["usuario_sigo", "nome_completo", "equipe", "role_interno", "status", "created_at"]], use_container_width=True, hide_index=True)

            st.divider()
            st.markdown("**Excluir Usuário**")
            st.caption("Remove permanentemente o cadastro de um usuário.")
            df_del = df_users[df_users["status"] != "Pendente"].copy()
            if df_del.empty:
                st.info("Nenhum usuário ativo/bloqueado disponível para exclusão.")
            else:
                opcoes_del = {
                    f"{r['nome_completo']} ({r['usuario_sigo']})": r["id"]
                    for _, r in df_del.iterrows()
                }
                col_u_del, col_b_del = st.columns([3, 1])
                with col_u_del:
                    label_del = st.selectbox("Selecione o Usuário", list(opcoes_del.keys()), key="del_alvo_usuario", width=300)
                with col_b_del:
                    st.write("")
                    st.write("")
                    
                    @st.dialog("Confirmar Exclusão")
                    def modal_confirmar_exclusao(uid, user_name):
                        st.warning(f"Você está prestes a excluir permanentemente o usuário **{user_name}**.")
                        st.markdown("Esta ação não pode ser desfeita.")
                        if st.button("Sim, excluir permanentemente", key="btn_excluir_usuario_confirmar", type="primary", use_container_width=True):
                            if db.excluir_usuario(uid, role):
                                listar_usuarios_cache.clear()
                                _flash("Usuário excluído com sucesso.")
                                st.rerun()
                            else:
                                st.error("Não foi possível excluir o usuário. Verifique se você é Admin.")
                        if st.button("Cancelar", use_container_width=True):
                            st.rerun()

                    if st.button("Excluir Usuário", key="btn_excluir_usuario_abrir", type="primary", use_container_width=True):
                        alvo_id = opcoes_del[label_del]
                        modal_confirmar_exclusao(alvo_id, label_del)

            st.divider()
            st.markdown("**Redefinir senha de usuário**")
            st.caption("Define uma senha temporária. No próximo login, o usuário será obrigado a criar uma senha própria.")

            df_reset = df_users[df_users["status"] != "Pendente"].copy()
            if df_reset.empty:
                st.info("Nenhum usuário ativo disponível para reset.")
            else:
                opcoes_reset = {
                    f"{r['nome_completo']} ({r['usuario_sigo']})": r["id"]
                    for _, r in df_reset.iterrows()
                }
                col_u, col_s = st.columns([2, 2])
                with col_u:
                    label_alvo = st.selectbox("Usuário", list(opcoes_reset.keys()), key="reset_alvo", width=300)
                with col_s:
                    senha_temp = st.text_input(
                        "Senha temporária",
                        type="password",
                        key="reset_senha_temp",
                        help="Mínimo 6 chars, 1 Maiúscula, 1 Número, 1 Especial",
                    )

                if st.button("Redefinir senha", key="btn_reset_senha", type="primary"):
                    import re
                    if not senha_temp:
                        st.warning("Digite a senha temporária.")
                    elif len(senha_temp) < 6 or not re.search(r"[A-Z]", senha_temp) or not re.search(r"[0-9]", senha_temp) or not re.search(r"[!@#$%^&*()_+\-=\[\]{};':\"\\|,.<>\/?]", senha_temp):
                        st.error("A senha temporária não atende aos requisitos mínimos (6 chars, 1 Maiúscula, 1 Número, 1 Especial).")
                    else:
                        alvo_id = opcoes_reset[label_alvo]
                        if db.resetar_senha(alvo_id, senha_temp, atuante_role=role):
                            st.success(f"Senha redefinida. Passe a senha temporária para o usuário — ele será obrigado a trocá-la no próximo login.")
                        else:
                            st.error("Não foi possível redefinir a senha. Verifique se você é Admin e se a service_role está configurada.")

# ==========================================
# ABA: DEBUG/TESTES (ADMIN)
# ==========================================
if "debug_testes" in abas_por_id:
    if aba_selecionada == abas_por_id["debug_testes"]:
        st.subheader("Ferramentas de Teste")
        st.caption("Disponível apenas para Admin. Use para validar alinhamentos, popups de ciência e notificações ao vivo.")

        usuario_id_admin = st.session_state.get("usuario_id")

        # --- 1. Registrar alinhamento de teste ---
        st.markdown("### 1. Registrar Alinhamento de Teste")
        st.caption("Cria um alinhamento com prefixo [TESTE] — fácil de identificar e remover depois.")
        with st.form("form_alinhamento_teste", clear_on_submit=True):
            t_titulo = st.text_input("Título", value="Alinhamento de teste")
            t_conteudo = st.text_area("Conteúdo", value="Conteúdo de teste para validar o fluxo de notificação.", height=80)
            col_t1, col_t2 = st.columns(2)
            with col_t1:
                t_categoria = st.selectbox("Categoria", ["Geral", "Técnico", "Administrativo", "CAP"], key="debug_categoria", width=300)
            with col_t2:
                t_nivel = st.selectbox("Nível mínimo", ["Contas", "Auditor", "CISO", "Gestor"], index=0, key="debug_nivel", width=300)

            if st.form_submit_button("Registrar Alinhamento de Teste", type="primary"):
                titulo_final = f"[TESTE] {t_titulo}" if not t_titulo.startswith("[TESTE]") else t_titulo
                if db.inserir_alinhamento(titulo_final, t_conteudo, t_categoria, t_nivel, usuario_id_admin):
                    limpar_caches_alinhamentos()
                    _flash("Alinhamento de teste registrado!")
                    st.rerun()
                else:
                    st.error("Erro ao registrar alinhamento de teste.")

        st.divider()

        # --- 2. Testar notificação (popup "Estou Ciente") ---
        st.markdown("### 2. Testar Notificação ao Vivo")
        st.caption("Remove sua confirmação de ciência de um alinhamento, fazendo o popup \"Estou Ciente\" reaparecer na próxima interação.")

        todos_alinhamentos = carregar_alinhamentos_cache()
        if not todos_alinhamentos:
            st.info("Nenhum alinhamento cadastrado.")
        else:
            opcoes = {f"[{a.get('categoria', 'Geral')}] {a.get('titulo', '')}": a["id"] for a in todos_alinhamentos}
            escolha = st.selectbox("Alinhamento", list(opcoes.keys()), key="debug_notif_select", width=300)
            if st.button("Resetar minha ciência e forçar popup", type="primary"):
                aid_escolhido = opcoes[escolha]
                if db.remover_leitura_alinhamento(aid_escolhido, usuario_id_admin):
                    limpar_caches_alinhamentos()
                    st.session_state.pop("_dialog_alinhamento_id", None)
                    st.session_state.pop("alinhamentos_pendentes", None)
                    st.success("Ciência removida! O popup deve aparecer na próxima interação.")
                else:
                    st.error("Erro ao remover a confirmação de ciência.")

        st.divider()

        # --- 3. Limpar alinhamentos de teste ---
        st.markdown("### 3. Limpar Alinhamentos de Teste")
        st.caption("Remove permanentemente os alinhamentos com prefixo [TESTE] (e suas confirmações de ciência associadas).")

        teste_alinhamentos = [a for a in todos_alinhamentos if a.get("titulo", "").startswith("[TESTE]")]
        if not teste_alinhamentos:
            st.info("Nenhum alinhamento de teste encontrado.")
        else:
            for a in teste_alinhamentos:
                with st.container(border=True):
                    col_info, col_del = st.columns([5, 1])
                    with col_info:
                        st.markdown(f"**{a.get('titulo')}** — {a.get('categoria', 'Geral')} — {a.get('nivel_minimo', 'Auditor')}")
                    with col_del:
                        if st.button("Excluir", key=f"btn_excluir_teste_{a['id']}", use_container_width=True):
                            if db.excluir_alinhamento(a["id"]):
                                limpar_caches_alinhamentos()
                                st.rerun()
                            else:
                                st.error("Erro ao excluir.")

# ==========================================
# ABA 3: TABELAS BASE E GLOSAS (ADMIN/GESTOR)
# ==========================================
if "tabelas_base" in abas_por_id:
    if aba_selecionada == abas_por_id["tabelas_base"]:
        st.subheader("Base de Conhecimento do Sistema")
        
        tab_interna1, tab_interna2, tab_interna3 = st.tabs(["Procedimentos", "Classificação de Glosas", "Edição de Glosas"])
        
        with tab_interna1:
            st.markdown("Suba o arquivo TUSS para alimentar a tabela de procedimentos e valores.")
            arquivo_procedimentos = st.file_uploader("Arraste o CSV de Procedimentos (TUSS)", type=["csv"], key="csv_procs")
            if arquivo_procedimentos is not None:
                try:
                    df_proc = pd.read_csv(arquivo_procedimentos, sep=';', encoding='utf-8')
                    st.dataframe(df_proc.head(), use_container_width=True, hide_index=True)
                    if role == "Admin":
                        if st.button("Subir TUSS para o Supabase", type="primary"):
                            with st.spinner("Enviando para o banco..."):
                                # row é uma Series (vem de .iterrows()), não tem .columns —
                                # a checagem de coluna extra precisa olhar o DataFrame, não a linha.
                                tem_valor_unitario = 'valor_unitario' in df_proc.columns
                                tem_terceira_coluna = len(df_proc.columns) > 2
                                sucesso, erros = 0, 0
                                for _, row in df_proc.iterrows():
                                    cod = str(row.get('codigo_tuss', row.iloc[0]))
                                    desc = str(row.get('descricao', row.iloc[1]))
                                    if tem_valor_unitario:
                                        val = float(row['valor_unitario'])
                                    elif tem_terceira_coluna:
                                        val = float(row.iloc[2])
                                    else:
                                        val = 0.0
                                    if db.inserir_procedimento(cod, desc, val): sucesso += 1
                                    else: erros += 1
                                if erros == 0: st.success(f" {sucesso} procedimentos salvos!")
                                else: st.warning(f"{sucesso} salvos, {erros} falharam (duplicados?).")
                    else:
                        st.info("Apenas Administradores podem substituir a base inteira no banco de dados.")
                except Exception as e:
                    st.error(f"Erro ao ler CSV: {e}")
                    
        with tab_interna2:
            st.markdown("Navegue pelas glosas cadastradas no banco de dados.")
            rows = db._get("glosas_padrao?select=codigo,descricao,tipo_glosa,nivel,sub_glosa,descricao_sub_glosa&order=codigo")
            df_glosas = pd.DataFrame(rows)

            if not df_glosas.empty:
                filtro_tipo = st.selectbox("Filtrar por Tipo:", ["Todos"] + list(df_glosas["tipo_glosa"].dropna().unique()), width=300)
                if filtro_tipo != "Todos":
                    df_glosas = df_glosas[df_glosas["tipo_glosa"] == filtro_tipo]

            if not df_glosas.empty:
                st.dataframe(df_glosas, use_container_width=True, hide_index=True)
            else:
                st.info("Nenhuma glosa cadastrada.")
                
        with tab_interna3:
            st.markdown("Pesquise glosas existentes para editar sua classificação, ou adicione novas.")
            
            # 1. Carrega todas as glosas (Base + Customizadas)
            rows = db._get("glosas_padrao?select=codigo,descricao,tipo_glosa,nivel,sub_glosa,descricao_sub_glosa")
            df_base = pd.DataFrame(rows).fillna("")
            
            criticas_base = {'438', '450', '463', '480'} # Fallback mínimo
            
            # Monta dicionário master
            dict_glosas = {}
            for _, row in df_base.iterrows():
                cod = str(row.get('codigo', "")).strip()
                desc = str(row.get('descricao', "")).strip()
                tipo = str(row.get('tipo_glosa', "Técnica")).strip()
                dict_glosas[cod] = {"codigo": cod, "descricao": desc, "tipo": tipo, "is_critica": (cod in criticas_base), "origem": "Base"}
                
            # Sobrepõe customizadas
            customizadas = db.carregar_glosas_customizadas()
            for cust in customizadas:
                cod = str(cust['codigo_glosa']).strip()
                dict_glosas[cod] = {
                    "codigo": cod,
                    "descricao": cust['descricao'],
                    "tipo": cust['tipo'],
                    "is_critica": bool(cust['is_critica']),
                    "origem": "Customizada"
                }
                
            # Controles Superiores
            col_head_1, col_head_2 = st.columns([1, 2])
            with col_head_1:
                st.write("")
                if st.button("Adicionar Nova Glosa", type="primary", use_container_width=True):
                    st.session_state["glosa_em_edicao"] = "NOVA"
                    st.rerun()
            with col_head_2:
                busca = st.text_input("Pesquisar (Código ou Descrição):", placeholder="Ex: 438 ou 'procedimento não corresponde'")
                    
            # Filtro
            resultados = list(dict_glosas.values())
            if busca:
                b_low = busca.lower()
                resultados = [g for g in resultados if b_low in g['codigo'].lower() or b_low in g['descricao'].lower()]
                
            # Formulário de Edição/Adição (Modo Expander Flutuante)
            em_edicao = st.session_state.get("glosa_em_edicao", None)
            if em_edicao:
                st.divider()
                st.subheader("Editor de Glosa" if em_edicao != "NOVA" else "Nova Glosa")
                
                with st.container(border=True):
                    g_alvo = dict_glosas.get(em_edicao, {"codigo": "", "descricao": "", "tipo": "Técnica", "is_critica": False}) if em_edicao != "NOVA" else {"codigo": "", "descricao": "", "tipo": "Técnica", "is_critica": False}
                    
                    form_c1, form_c2 = st.columns([1, 4])
                    with form_c1:
                        f_cod = st.text_input("Código (Ex: 1001.1)", value=g_alvo["codigo"], disabled=(em_edicao != "NOVA"))
                    with form_c2:
                        f_desc = st.text_input("Descrição Oficial", value=g_alvo["descricao"])
                        
                    form_c3, form_c4 = st.columns([1, 1])
                    with form_c3:
                        f_tipo = st.selectbox("Tipo", ["Técnica", "Administrativa"], index=0 if g_alvo["tipo"]=="Técnica" else 1, width=300)
                    with form_c4:
                        st.write("")
                        st.write("")
                        f_crit = st.checkbox("Glosa de Risco (Crítica)", value=g_alvo["is_critica"])
                        
                    b1, b2, b3 = st.columns([2, 2, 8])
                    if b1.button("Salvar", type="primary", use_container_width=True):
                        if f_cod and f_desc:
                            db.upsert_glosa_customizada(f_cod, f_desc, f_crit, f_tipo, nome)
                            _flash("Glosa salva com sucesso na nuvem!")
                            st.session_state["glosa_em_edicao"] = None
                            st.rerun()
                        else:
                            st.error("Preencha o código e a descrição.")
                    if b2.button("Cancelar", use_container_width=True):
                        st.session_state["glosa_em_edicao"] = None
                        st.rerun()

            # Sub-glosas (somente ao editar uma glosa existente)
            if em_edicao != "NOVA":
                codigo_pai = em_edicao

                # Sub-glosas do banco (linhas com sub_glosa preenchido)
                rows = db._get("glosas_padrao?select=codigo,sub_glosa,descricao_sub_glosa")
                df_todas = pd.DataFrame(rows).fillna("")

                subs_csv = df_todas[
                    (df_todas["codigo"].astype(str).str.strip() == str(codigo_pai)) &
                    (df_todas["sub_glosa"].astype(str).str.strip() != "")
                ][["sub_glosa", "descricao_sub_glosa"]].copy()

                # Sub-glosas customizadas do Supabase (código "438.X")
                subs_custom = sorted(
                    [g for g in dict_glosas.values()
                     if g['codigo'].startswith(f"{codigo_pai}.") and g['origem'] == "Customizada"],
                    key=lambda x: x['codigo']
                )

                st.markdown("**Sub-Glosas**")

                if not subs_csv.empty:
                    st.caption("Da base (CSV)")
                    for _, sg_row in subs_csv.iterrows():
                        num  = str(sg_row["sub_glosa"]).strip()
                        desc = str(sg_row["descricao_sub_glosa"]).strip()
                        sg_c1, sg_c2 = st.columns([1, 6])
                        sg_c1.markdown(f"Sub **{num}**")
                        sg_c2.markdown(desc if desc else "*sem descrição*")

                if subs_custom:
                    st.caption("Customizadas (Supabase)")
                    for sg in subs_custom:
                        sub_num = sg['codigo'].split('.')[-1]
                        sg_c1, sg_c2, sg_c3, sg_c4 = st.columns([1, 4, 2, 1])
                        sg_c1.markdown(f"Sub **{sub_num}**")
                        sg_c2.markdown(sg['descricao'])
                        badge = " Risco" if sg['is_critica'] else " Padrão"
                        sg_c3.markdown(f"{sg['tipo']} | {badge}")
                        if sg_c4.button("Editar", key=f"btn_edit_sub_{sg['codigo']}"):
                            st.session_state["glosa_em_edicao"] = sg['codigo']
                            st.rerun()

                if subs_csv.empty and not subs_custom:
                    st.caption("Nenhuma sub-glosa cadastrada.")

                with st.expander("Adicionar Sub-Glosa Customizada"):
                    sg_c1, sg_c2, sg_c3 = st.columns([1, 1, 4])
                    with sg_c1:
                        st.text_input("Glosa", value=codigo_pai, disabled=True, key="nova_sg_pai")
                    with sg_c2:
                        sg_sub_num = st.text_input("Nº Sub Glosa", placeholder="Ex: 33", key="nova_sg_num")
                    with sg_c3:
                        sg_desc = st.text_input("Descrição", key="nova_sg_desc")
                    sg_cod = f"{codigo_pai}.{sg_sub_num.strip()}" if sg_sub_num.strip() else ""
                    sg_c4, sg_c5 = st.columns([2, 1])
                    with sg_c4:
                        sg_tipo = st.selectbox("Tipo", ["Técnica", "Administrativa"], key="nova_sg_tipo", width=300)
                    with sg_c5:
                        st.write("")
                        sg_crit = st.checkbox("Crítica", key="nova_sg_crit")
                    if st.button("Salvar Sub-Glosa", key="btn_salvar_nova_sg", type="primary"):
                        if sg_cod and sg_desc:
                            db.upsert_glosa_customizada(sg_cod, sg_desc, sg_crit, sg_tipo, nome)
                            _flash(f"Glosa {codigo_pai} | Sub {sg_sub_num.strip()} salva!")
                            st.rerun()
                        else:
                            st.error("Preencha o Nº da sub-glosa e a descrição.")

            st.divider()

            # Lista de Resultados
            st.markdown(f"**Resultados ({len(resultados)}):**")
            
            # Paginação simples para não travar a UI (mostra max 50)
            max_mostrar = 50
            for g in resultados[:max_mostrar]:
                with st.container(border=True):
                    rc1, rc2, rc3, rc4 = st.columns([1, 4, 2, 1])
                    rc1.markdown(f"**{g['codigo']}**")
                    rc2.markdown(g['descricao'])
                    badge_risco = " Risco" if g['is_critica'] else " Padrão"
                    rc3.markdown(f"{g['tipo']} | {badge_risco} | *{g['origem']}*")
                    if rc4.button("Editar", key=f"btn_edit_{g['codigo']}", use_container_width=True):
                        st.session_state["glosa_em_edicao"] = g['codigo']
                        st.rerun()
            
            if len(resultados) > max_mostrar:
                st.info(f"Mostrando 50 de {len(resultados)} resultados. Use a barra de pesquisa para refinar.")
            st.divider()
            st.markdown("#### Manutenção do Banco de Dados (Supabase)")
            st.markdown("Para não lotar seu banco de dados, apague históricos antigos de auditoria.")
            col_meses, col_btn = st.columns([2, 1])
            with col_meses:
                meses_retencao = st.number_input("Tempo de retenção (meses):", min_value=1, max_value=60, value=6, step=1)
            with col_btn:
                st.write("")
                st.write("")
                if st.button("Limpar Histórico Antigo", type="secondary", use_container_width=True):
                    with st.spinner(f"Limpando registros mais antigos que {meses_retencao} meses..."):
                        import requests
                        from datetime import datetime, timedelta
                        
                        url = st.secrets["supabase"]["url"].rstrip("/")
                        key = st.secrets["supabase"]["key"]
                        headers = {"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"}
                        data_limite = (datetime.now() - timedelta(days=meses_retencao*30)).isoformat()
                        
                        try:
                            response = requests.delete(f"{url}/rest/v1/analises_auditoria?criado_em=lt.{data_limite}", headers=headers)
                            if response.status_code == 403:
                                st.error("Sem permissão de exclusão. Adicione uma política de DELETE para a role anon.")
                            else:
                                response.raise_for_status()
                                st.success(f"Limpeza concluída! Registros anteriores a {meses_retencao} meses foram apagados.")
                        except Exception as e:
                            st.error(f"Erro ao realizar a limpeza: {e}")

# ==========================================
# ABA 4: TEXTOS DOS PRESTADORES (GESTOR/ADMIN)
# ==========================================
if "textos_prestadores" in abas_por_id:
    if aba_selecionada == abas_por_id["textos_prestadores"]:
        st.subheader("Textos para os Prestadores")
        st.markdown("Cadastre os textos descritivos que aparecerão para as glosas no final do relatório.")
        
        # Carrega textos da base (não tem mais a gambiarra do link, mas por segurança filtramos)
        textos_brutos = carregar_textos_prestador_cache()
        textos = [t for t in textos_brutos if t.get("glosas_relacionadas") != "__LINK__"]
        
        # Controles Superiores
        col_head_1, col_head_2 = st.columns([1, 2])
        with col_head_1:
            st.write("")
            if st.button("Adicionar Novo Texto", type="primary", use_container_width=True, key="btn_add_txt"):
                st.session_state["texto_em_edicao"] = "NOVO"
        with col_head_2:
            busca_txt = st.text_input("Pesquisar (Título ou Glosa):", placeholder="Ex: 480 ou Falta Imagem...")
                
        # Filtro
        resultados_txt = textos
        if busca_txt:
            b_low = busca_txt.lower()
            resultados_txt = [t for t in textos if b_low in str(t.get('titulo', '')).lower() or b_low in str(t.get('glosas_relacionadas', '')).lower()]
            
        # Formulário de Edição/Adição
        em_edicao = st.session_state.get("texto_em_edicao", None)
        if em_edicao:
            st.divider()
            st.subheader("Editor de Texto" if em_edicao != "NOVO" else "Novo Texto")
            
            with st.container(border=True):
                # Encontra o texto se estiver editando
                t_alvo = {"id": None, "titulo": "", "glosas_relacionadas": "", "texto": "", "sub_glosas_relacionadas": "", "procedimentos_relacionados": ""}
                if em_edicao != "NOVO":
                    for t in textos:
                        if t['id'] == em_edicao:
                            t_alvo = t
                            break
                            
                f_tit = st.text_input("Título (Identificador Interno)", value=t_alvo["titulo"])
                f_glo = st.text_input("Glosas Relacionadas (ex: 438, 450)", value=t_alvo["glosas_relacionadas"])

                # Filtros avançados: só carregam (3 chamadas REST) quando solicitado
                tem_filtros_salvos = bool(
                    str(t_alvo.get("sub_glosas_relacionadas") or "").strip() or
                    str(t_alvo.get("procedimentos_relacionados") or "").strip()
                )
                usar_filtros = st.checkbox(
                    "Restringir por sub-glosa ou procedimento específico",
                    value=tem_filtros_salvos,
                    help="Ative para que este texto só apareça em casos com a sub-glosa/procedimento escolhido. Deixe desmarcado para um texto geral."
                )

                label_to_valor_sub = {}
                f_sub_labels = []
                label_to_valor_proc = {}
                f_proc_labels = []

                if usar_filtros:
                    glosa_codes = [g.strip() for g in f_glo.split(',') if g.strip()]

                    mapa_subglosas = carregar_mapa_subglosas()
                    opcoes_sub = sorted(
                        [(f"{cod}.{sub}", f"{cod}.{sub} - {desc}") for (cod, sub), desc in mapa_subglosas.items() if cod in glosa_codes],
                        key=lambda x: x[0]
                    )
                    label_to_valor_sub = {lbl: val for val, lbl in opcoes_sub}
                    valor_to_label_sub = {val: lbl for val, lbl in opcoes_sub}
                    # O catálogo importado guarda só o número da sub-glosa ("5"); as opções levam o
                    # código da glosa na frente ("476.5"). Sem completar, o filtro salvo sumia da tela
                    # e salvar apagava a restrição.
                    default_sub_vals = []
                    for v in str(t_alvo.get("sub_glosas_relacionadas") or "").split(','):
                        v = v.strip()
                        if v:
                            default_sub_vals += [v] if "." in v else [f"{cod}.{v}" for cod in glosa_codes]
                    default_sub_labels = [valor_to_label_sub[v] for v in default_sub_vals if v in valor_to_label_sub]

                    f_sub_labels = st.multiselect(
                        "Sub-Glosas Relacionadas",
                        options=list(label_to_valor_sub.keys()),
                        default=default_sub_labels,
                        help="Cascateia a partir das Glosas Relacionadas digitadas acima."
                    )

                    mapa_procedimentos = carregar_mapa_procedimentos()
                    opcoes_proc = sorted(
                        [(cod, f"{cod} - {desc}") for cod, desc in mapa_procedimentos.items()],
                        key=lambda x: x[1]
                    )
                    label_to_valor_proc = {lbl: val for val, lbl in opcoes_proc}
                    default_proc_vals = [v.strip() for v in str(t_alvo.get("procedimentos_relacionados", "")).split(',') if v.strip()]
                    default_proc_labels = [lbl for val, lbl in opcoes_proc if val in default_proc_vals]

                    f_proc_labels = st.multiselect(
                        "Procedimentos Relacionados",
                        options=[lbl for _, lbl in opcoes_proc],
                        default=default_proc_labels,
                        help="Digite parte do código ou nome para pesquisar nos 448 procedimentos."
                    )

                st.markdown("Use `{guia}` para a frase que exibe as guias, `{glosas}` para as descrições e `{procedimentos}` para os códigos.")
                f_txt = st.text_area("Texto Padrão ao Prestador", value=t_alvo["texto"], height=100)
                st.markdown("**Mensagem com várias glosas** (o texto padrão acima vai inteiro quando é a única glosa do processo)")
                f_desvio = st.text_input("Desvio (frase curta do problema)", value=t_alvo.get("desvio_curto") or "")
                f_orient = st.text_input(
                    "Orientação (opcional)", value=t_alvo.get("orientacao_curta") or "",
                    help="Só quando o desvio não se explica sozinho. Entradas com a mesma orientação viram um item só."
                )
                    
                b1, b2, b3 = st.columns([2, 2, 8])
                if b1.button("Salvar", type="primary", use_container_width=True, key="btn_salvar_txt"):
                    if f_tit and f_glo and f_txt:
                        f_sub = ",".join(label_to_valor_sub[lbl] for lbl in f_sub_labels)
                        f_proc = ",".join(label_to_valor_proc[lbl] for lbl in f_proc_labels)
                        if em_edicao == "NOVO":
                            if db.inserir_texto_prestador(f_tit, f_glo, f_txt, nome, f_sub, f_proc, f_desvio.strip(), f_orient.strip()):
                                carregar_textos_prestador_cache.clear()
                                _flash("Texto cadastrado com sucesso!")
                                st.session_state["texto_em_edicao"] = None
                                st.rerun()
                            else:
                                st.error("Erro ao salvar no banco.")
                        else:
                            if db.atualizar_texto_prestador(t_alvo['id'], f_tit, f_glo, f_txt, nome, f_sub, f_proc, f_desvio.strip(), f_orient.strip()):
                                carregar_textos_prestador_cache.clear()
                                _flash("Texto atualizado com sucesso!")
                                st.session_state["texto_em_edicao"] = None
                                st.rerun()
                            else:
                                st.error("Erro ao atualizar no banco.")
                    else:
                        st.error("Preencha todos os campos obrigatórios.")
                        
                if b2.button("Cancelar", use_container_width=True, key="btn_canc_txt"):
                    st.session_state["texto_em_edicao"] = None
                    st.rerun()
            st.divider()

        # Lista de Resultados
        st.markdown(f"**Cadastrados ({len(resultados_txt)}):**")
        if not resultados_txt:
            st.info("Nenhum texto cadastrado ainda.")
        else:
            for t in resultados_txt:
                with st.container(border=True):
                    c1, c2, c3, c4 = st.columns([2, 2, 4, 3])
                    c1.markdown(f"**{t.get('titulo', 'Sem Título')}**")
                    c2.markdown(f" Glosas: `{t.get('glosas_relacionadas', '')}`")
                    with c3:
                        texto_curto = t.get('texto', '')[:40] + "..." if len(t.get('texto', '')) > 40 else t.get('texto', '')
                        st.markdown(f" *{texto_curto}*")
                        with st.expander("Ver Texto Completo"):
                            st.markdown(t.get('texto', ''))

                    sub_rel = str(t.get('sub_glosas_relacionadas') or '').strip()
                    proc_rel = str(t.get('procedimentos_relacionados') or '').strip()
                    if sub_rel or proc_rel:
                        detalhes = []
                        if sub_rel:
                            detalhes.append(f"Sub-glosas: `{sub_rel}`")
                        if proc_rel:
                            detalhes.append(f"Procedimentos: `{proc_rel}`")
                        st.caption(" | ".join(detalhes))

                    # Coluna de botões (Editar e Excluir)
                    b_edit, b_del = c4.columns([1, 1])
                    if b_edit.button("Editar", key=f"edit_txt_{t['id']}", use_container_width=True):
                        st.session_state["texto_em_edicao"] = t['id']
                        st.rerun()
                    if b_del.button("Excluir", key=f"btn_excluir_texto_{t['id']}", use_container_width=True):
                        if db.deletar_texto_prestador(t['id']):
                            carregar_textos_prestador_cache.clear()
                            st.rerun()

# ==========================================
# ABA 5: PERMISSÕES DE ACESSO (ADMIN/GESTOR)
# ==========================================
if "permissoes" in abas_por_id:
    if aba_selecionada == abas_por_id["permissoes"]:
        from core.settings import MODULOS_CONTROLADOS, ROLES_PERMISSAO

        st.subheader("Acesso aos Módulos por Função")
        st.markdown("Marque quais funções podem acessar cada módulo")

        permissoes_atuais = db.carregar_permissoes_modulos()
        mapa_permissoes = {(p["modulo"], p["role"]): bool(p["habilitado"]) for p in permissoes_atuais}

        with st.form("form_permissoes"):
            header_cols = st.columns([3] + [1] * len(ROLES_PERMISSAO))
            header_cols[0].markdown("**Módulo**")
            for i, r in enumerate(ROLES_PERMISSAO):
                header_cols[i + 1].markdown(f"**{r}**")

            valores = {}
            for modulo, label in MODULOS_CONTROLADOS.items():
                cols = st.columns([3] + [1] * len(ROLES_PERMISSAO))
                cols[0].markdown(label)
                for i, r in enumerate(ROLES_PERMISSAO):
                    valores[(modulo, r)] = cols[i + 1].checkbox(
                        label=f"{label} - {r}",
                        value=mapa_permissoes.get((modulo, r), False),
                        key=f"perm_{modulo}_{r}",
                        label_visibility="collapsed",
                    )

            if st.form_submit_button("Salvar Permissões", type="primary"):
                erros = 0
                for (modulo, r), habilitado in valores.items():
                    if mapa_permissoes.get((modulo, r), False) != habilitado:
                        if not db.atualizar_permissao_modulo(modulo, r, habilitado):
                            erros += 1
                if erros == 0:
                    carregar_permissoes_modulos_cache.clear()
                    _flash("Permissões atualizadas!")
                    st.rerun()
                else:
                    st.error(f"{erros} permissões falharam ao salvar.")

        st.divider()
        st.subheader("Exceção por Usuário")
        st.markdown("Abra uma exceção para liberar ou bloquear um módulo específico para um login, independente da função dele.")

        usuarios_ativos = [u for u in listar_usuarios_cache() if u.get("status") == "Ativo"]
        excecoes_atuais = db.carregar_excecoes_modulos()

        OPCOES_EXCECAO = ["Padrão (herda da função)", "Permitir", "Bloquear"]

        if not usuarios_ativos:
            st.info("Nenhum usuário ativo cadastrado.")
        else:
            opcoes_usuario = {
                f"{u['nome_completo']} ({u['usuario_sigo']})": u["id"]
                for u in usuarios_ativos
            }
            label_usuario_excecao = st.selectbox("Usuário", list(opcoes_usuario.keys()), key="excecao_usuario_select", width=300)
            usuario_id_excecao = opcoes_usuario[label_usuario_excecao]

            mapa_excecoes_usuario = {
                e["modulo"]: e["habilitado"]
                for e in excecoes_atuais
                if e.get("usuario_id") == usuario_id_excecao
            }

            with st.form("form_excecoes_usuario"):
                escolhas_modulo = {}
                for modulo, label in MODULOS_CONTROLADOS.items():
                    if modulo in mapa_excecoes_usuario:
                        idx_padrao = 1 if mapa_excecoes_usuario[modulo] else 2
                    else:
                        idx_padrao = 0
                    escolhas_modulo[modulo] = st.selectbox(
                        label, OPCOES_EXCECAO, index=idx_padrao, key=f"excecao_{usuario_id_excecao}_{modulo}",
                        width=300,
                    )

                if st.form_submit_button("Salvar Exceções", type="primary"):
                    erros_excecao = 0
                    for modulo, escolha in escolhas_modulo.items():
                        tinha_excecao = modulo in mapa_excecoes_usuario
                        if escolha == "Padrão (herda da função)":
                            if tinha_excecao:
                                if not db.remover_excecao_modulo(usuario_id_excecao, modulo):
                                    erros_excecao += 1
                        else:
                            novo_habilitado = escolha == "Permitir"
                            if not tinha_excecao or mapa_excecoes_usuario[modulo] != novo_habilitado:
                                if not db.atualizar_excecao_modulo(usuario_id_excecao, modulo, novo_habilitado):
                                    erros_excecao += 1
                    if erros_excecao == 0:
                        carregar_excecoes_modulos_cache.clear()
                        _flash("Exceções atualizadas!")
                        st.rerun()
                    else:
                        st.error(f"{erros_excecao} exceções falharam ao salvar.")

            if excecoes_atuais:
                st.markdown("**Exceções ativas no sistema**")
                mapa_usuarios_por_id = {u["id"]: u for u in usuarios_ativos}
                linhas_excecao = []
                for e in excecoes_atuais:
                    u = mapa_usuarios_por_id.get(e.get("usuario_id"))
                    linhas_excecao.append({
                        "Usuário": f"{u['nome_completo']} ({u['usuario_sigo']})" if u else e.get("usuario_id"),
                        "Módulo": MODULOS_CONTROLADOS.get(e.get("modulo"), e.get("modulo")),
                        "Acesso": "Permitir" if e.get("habilitado") else "Bloquear",
                    })
                st.dataframe(pd.DataFrame(linhas_excecao), use_container_width=True, hide_index=True)

# ==========================================
# ABA: REGRAS DE AMOSTRAGEM (ADMIN/GESTOR)
# ==========================================
if "regras_amostragem" in abas_por_id:
    if aba_selecionada == abas_por_id["regras_amostragem"]:
        from core.amostragem import carregar_regras_amostragem_cache

        st.subheader("Especialidades críticas e regra de amostragem")
        st.caption(
            "Define quais especialidades são tratadas como críticas na Amostragem e qual % das "
            "guias entra na amostra sugerida. 'Auditar todas' força 100% das guias; 'Percentual' "
            "sorteia a % informada, com opção de mínimo de guias e de procedimentos abaixo dos "
            "quais audita tudo. Desativar (sem excluir) tira a especialidade da lista de críticas "
            "sem perder a configuração salva. Em 'Percentual', dá pra configurar também quais "
            "procedimentos entram garantidos na amostra (prioridade), sem depender do sorteio."
        )

        TIPOS_REGRA = {"Auditar todas": "todas", "Percentual": "percentual"}
        TIPOS_REGRA_INV = {v: k for k, v in TIPOS_REGRA.items()}

        regras_atuais = db.carregar_regras_amostragem()

        for regra in regras_atuais:
            esp = regra["especialidade"]
            with st.container(border=True):
                c1, c2, c3, c4, c5 = st.columns([2, 2, 1.4, 1.4, 1.4])
                with c1:
                    st.markdown(f"**{esp}**")
                    r_ativo = st.checkbox("Ativa (crítica)", value=bool(regra.get("ativo", True)), key=f"ra_ativo_{esp}")
                with c2:
                    r_tipo_label = st.selectbox(
                        "Regra", list(TIPOS_REGRA.keys()),
                        index=list(TIPOS_REGRA.values()).index(regra["tipo"]),
                        key=f"ra_tipo_{esp}", width=200,
                    )
                    r_tipo = TIPOS_REGRA[r_tipo_label]
                with c3:
                    r_pct = st.number_input(
                        "% da amostra", min_value=1, max_value=100, step=5,
                        value=int(round(float(regra["pct"]) * 100)) if regra.get("pct") else 30,
                        key=f"ra_pct_{esp}", disabled=(r_tipo != "percentual"),
                    )
                with c4:
                    r_min_procs = st.number_input(
                        "Mín. procs (audita tudo abaixo)", min_value=0, step=1,
                        value=int(regra.get("minimo_procs") or 0),
                        key=f"ra_minprocs_{esp}", disabled=(r_tipo != "percentual"),
                    )
                with c5:
                    r_min_amostra = st.number_input(
                        "Mín. guias na amostra", min_value=0, step=1,
                        value=int(regra.get("minimo_amostra") or 0),
                        key=f"ra_minamostra_{esp}", disabled=(r_tipo != "percentual"),
                        help="0 = sem mínimo, só os % calculados.",
                    )

                r_procs_prioridade, r_limiar_prior, r_pct_prior = "", 5, 50
                if r_tipo == "percentual":
                    with st.expander("Prioridade de procedimento dentro da amostra (opcional)"):
                        st.caption(
                            "Guia com QUALQUER procedimento fora da lista abaixo entra garantida na "
                            "amostra (não depende do sorteio). Deixe a lista vazia pra sortear a "
                            "especialidade inteira sem separar por prioridade."
                        )
                        mapa_procedimentos_ra = carregar_mapa_procedimentos()
                        opcoes_prior = {
                            f"{cod} - {desc}": cod
                            for cod, desc in sorted(mapa_procedimentos_ra.items(), key=lambda x: x[1])
                        }
                        codigo_para_label = {cod: lbl for lbl, cod in opcoes_prior.items()}
                        codigos_salvos = [c.strip() for c in str(regra.get("procs_prioridade_normal") or "").split(",") if c.strip()]
                        default_labels_prior = [codigo_para_label[c] for c in codigos_salvos if c in codigo_para_label]
                        cp1, cp2 = st.columns(2)
                        with cp1:
                            labels_prior = st.multiselect(
                                "Procedimentos de baixa prioridade (sorteio normal)",
                                options=sorted(opcoes_prior.keys()), default=default_labels_prior,
                                key=f"ra_procsprior_{esp}",
                            )
                            r_procs_prioridade = ",".join(opcoes_prior[lbl] for lbl in labels_prior)
                        with cp2:
                            r_limiar_prior = st.number_input(
                                "Limiar de guias prioritárias (acima disso, divide a amostra)",
                                min_value=1, step=1, value=int(regra.get("limiar_guias_prioritarias") or 5),
                                key=f"ra_limiarprior_{esp}",
                            )
                            r_pct_prior = st.number_input(
                                "% da amostra p/ prioritárias (acima do limiar)",
                                min_value=1, max_value=100, step=5,
                                value=int(round(float(regra.get("pct_amostra_prioritaria") or 0.5) * 100)),
                                key=f"ra_pctprior_{esp}",
                            )

                b1, b2, _ = st.columns([2, 2, 8])
                if b1.button("Salvar", type="primary", use_container_width=True, key=f"ra_salvar_{esp}"):
                    ok = db.upsert_regra_amostragem(
                        especialidade=esp,
                        tipo=r_tipo,
                        pct=(r_pct / 100) if r_tipo == "percentual" else None,
                        minimo_procs=r_min_procs if r_tipo == "percentual" else None,
                        minimo_amostra=(r_min_amostra or None) if r_tipo == "percentual" else None,
                        ordem=regra.get("ordem", 100),
                        ativo=r_ativo,
                        atuante_role=role,
                        atuante_nome=nome,
                        procs_prioridade_normal=(r_procs_prioridade or None) if r_tipo == "percentual" else None,
                        limiar_guias_prioritarias=r_limiar_prior if r_tipo == "percentual" else 5,
                        pct_amostra_prioritaria=(r_pct_prior / 100) if r_tipo == "percentual" else 0.5,
                    )
                    if ok:
                        carregar_regras_amostragem_cache.clear()
                        _flash(f"Regra de {esp} salva!")
                        st.rerun()
                    else:
                        st.error("Erro ao salvar a regra.")
                if b2.button("Excluir", use_container_width=True, key=f"ra_excluir_{esp}"):
                    if db.excluir_regra_amostragem(esp, atuante_role=role):
                        carregar_regras_amostragem_cache.clear()
                        _flash(f"Regra de {esp} excluída.")
                        st.rerun()
                    else:
                        st.error("Erro ao excluir a regra.")

        st.divider()
        st.markdown("**Adicionar nova especialidade**")
        with st.container(border=True):
            n1, n2, n3 = st.columns([3, 2, 2])
            with n1:
                nova_esp = st.text_input("Nome da especialidade", key="ra_nova_esp", placeholder="Ex: PERIODONTIA")
            with n2:
                novo_tipo_label = st.selectbox("Regra", list(TIPOS_REGRA.keys()), key="ra_novo_tipo")
            with n3:
                nova_ordem = st.number_input("Ordem", min_value=1, value=100, step=10, key="ra_nova_ordem")

            novo_tipo = TIPOS_REGRA[novo_tipo_label]
            nova_pct, novo_min_procs, novo_min_amostra = 30, 10, 0
            if novo_tipo == "percentual":
                n4, n5, n6 = st.columns(3)
                with n4:
                    nova_pct = st.number_input(
                        "% da amostra", min_value=1, max_value=100, step=5, value=30, key="ra_nova_pct",
                    )
                with n5:
                    novo_min_procs = st.number_input(
                        "Mín. procs (audita tudo abaixo)", min_value=0, step=1, value=10, key="ra_novo_minprocs",
                    )
                with n6:
                    novo_min_amostra = st.number_input(
                        "Mín. guias na amostra", min_value=0, step=1, value=0, key="ra_novo_minamostra",
                        help="0 = sem mínimo, só os % calculados.",
                    )

            novos_procs_prioridade, novo_limiar_prior, nova_pct_prior = "", 5, 50
            if novo_tipo == "percentual":
                with st.expander("Prioridade de procedimento dentro da amostra (opcional)"):
                    st.caption(
                        "Deixe vazio pra sortear a especialidade inteira sem separar por prioridade "
                        "-- pode configurar depois, editando a regra recém-criada acima."
                    )
                    mapa_procedimentos_novo = carregar_mapa_procedimentos()
                    opcoes_prior_novo = {
                        f"{cod} - {desc}": cod
                        for cod, desc in sorted(mapa_procedimentos_novo.items(), key=lambda x: x[1])
                    }
                    ncp1, ncp2 = st.columns(2)
                    with ncp1:
                        labels_prior_novo = st.multiselect(
                            "Procedimentos de baixa prioridade (sorteio normal)",
                            options=sorted(opcoes_prior_novo.keys()), key="ra_nova_procsprior",
                        )
                        novos_procs_prioridade = ",".join(opcoes_prior_novo[lbl] for lbl in labels_prior_novo)
                    with ncp2:
                        novo_limiar_prior = st.number_input(
                            "Limiar de guias prioritárias", min_value=1, step=1, value=5,
                            key="ra_nova_limiarprior",
                        )
                        nova_pct_prior = st.number_input(
                            "% da amostra p/ prioritárias", min_value=1, max_value=100, step=5,
                            value=50, key="ra_nova_pctprior",
                        )

            if st.button("Adicionar especialidade", type="primary", key="ra_btn_adicionar"):
                nome_norm = nova_esp.strip().upper()
                if not nome_norm:
                    st.warning("Informe o nome da especialidade.")
                elif any(_r["especialidade"] == nome_norm for _r in regras_atuais):
                    st.warning(f"{nome_norm} já está configurada — edite a regra existente acima.")
                else:
                    ok = db.upsert_regra_amostragem(
                        especialidade=nome_norm,
                        tipo=novo_tipo,
                        pct=(nova_pct / 100) if novo_tipo == "percentual" else None,
                        minimo_procs=novo_min_procs if novo_tipo == "percentual" else None,
                        minimo_amostra=(novo_min_amostra or None) if novo_tipo == "percentual" else None,
                        ordem=nova_ordem,
                        ativo=True,
                        atuante_role=role,
                        atuante_nome=nome,
                        procs_prioridade_normal=(novos_procs_prioridade or None) if novo_tipo == "percentual" else None,
                        limiar_guias_prioritarias=novo_limiar_prior if novo_tipo == "percentual" else 5,
                        pct_amostra_prioritaria=(nova_pct_prior / 100) if novo_tipo == "percentual" else 0.5,
                    )
                    if ok:
                        carregar_regras_amostragem_cache.clear()
                        _flash(f"{nome_norm} adicionada como crítica!")
                        st.rerun()
                    else:
                        st.error("Erro ao adicionar.")

        st.divider()
        st.subheader("Procedimentos críticos")
        st.caption(
            "Procedimento marcado como crítico sobe a especialidade dele pro topo da lista de "
            "'Detalhamento por especialidade' e força a guia na 'Sugestão de amostra', mesmo em "
            "especialidades sem regra de amostragem acima (ex.: Periodontia, Odontopediatria)."
        )

        busca_proc_critico = st.text_input(
            "Pesquisar procedimento pra marcar como crítico (código ou descrição)", key="busca_proc_critico",
            placeholder="Ex: 5010 ou exodontia",
        )
        if busca_proc_critico.strip():
            procs_encontrados = db.buscar_procedimentos(busca_proc_critico.strip(), limit=50)
            if not procs_encontrados:
                st.info("Nenhum procedimento encontrado.")
            else:
                for p in procs_encontrados:
                    pc1, pc2, pc3 = st.columns([1.5, 5, 1.5])
                    pc1.markdown(f"**{p['codigo_tuss']}**")
                    pc2.markdown(p.get("descricao", ""))
                    novo_critico = pc3.checkbox(
                        "Crítico", value=bool(p.get("critico", False)),
                        key=f"proc_critico_{p['codigo_tuss']}",
                    )
                    if novo_critico != bool(p.get("critico", False)):
                        if db.atualizar_procedimento_critico(p["codigo_tuss"], novo_critico):
                            st.rerun()
                        else:
                            st.error(f"Erro ao atualizar {p['codigo_tuss']}.")
        else:
            st.caption("Digite algo para pesquisar — a lista completa (447 procedimentos) não é exibida de uma vez.")

        st.divider()
        procs_criticos_atuais = db.listar_procedimentos_criticos()
        st.markdown(f"**Marcados atualmente ({len(procs_criticos_atuais)})**")
        if not procs_criticos_atuais:
            st.caption("Nenhum procedimento marcado como crítico no momento.")
        else:
            for p in procs_criticos_atuais:
                pc1, pc2, pc3 = st.columns([1.5, 5, 1.5])
                pc1.markdown(f"**{p['codigo_tuss']}**")
                pc2.markdown(p.get("descricao", ""))
                ainda_critico = pc3.checkbox(
                    "Crítico", value=True, key=f"proc_critico_atual_{p['codigo_tuss']}",
                )
                if not ainda_critico:
                    if db.atualizar_procedimento_critico(p["codigo_tuss"], False):
                        st.rerun()
                    else:
                        st.error(f"Erro ao atualizar {p['codigo_tuss']}.")

# ==========================================
# ABA: LINKS PADRÃO (ADMIN/GESTOR)
# ==========================================
if "links_home" in abas_por_id:
    if aba_selecionada == abas_por_id["links_home"]:
        st.subheader("Links institucionais exibidos na Home")
        st.caption("Todos os usuários logados enxergam esses links no Painel Principal, agrupados por categoria.")

        EQUIPES_LINKS = ["Contas", "Auditor", "CISO"]

        col_head_1, col_head_2 = st.columns([1, 3])
        with col_head_1:
            st.write("")
            if st.button("Adicionar Novo Link", type="primary", use_container_width=True, key="btn_add_link_padrao"):
                st.session_state["link_padrao_em_edicao"] = "NOVO"

        todos_links = listar_links_padrao_cache(incluir_inativos=True)

        em_edicao = st.session_state.get("link_padrao_em_edicao", None)
        if em_edicao:
            st.divider()
            st.subheader("Editor de Link" if em_edicao != "NOVO" else "Novo Link")
            with st.container(border=True):
                l_alvo = {
                    "id": None, "titulo": "", "url": "", "categoria": "Geral", "ordem": 100,
                    "ativo": True, "niveis_visiveis": EQUIPES_LINKS,
                }
                if em_edicao != "NOVO":
                    for l in todos_links:
                        if l['id'] == em_edicao:
                            l_alvo = l
                            break

                fc1, fc2, fc3, fc4 = st.columns([3, 4, 2, 1])
                with fc1:
                    lp_titulo = st.text_input("Título", value=l_alvo.get("titulo", ""), placeholder="Ex: SharePoint Auditoria")
                with fc2:
                    lp_url = st.text_input("URL", value=l_alvo.get("url", ""), placeholder="https://...")
                with fc3:
                    lp_categoria = st.text_input("Categoria", value=l_alvo.get("categoria", "Geral"))
                with fc4:
                    lp_ordem = st.number_input("Ordem", min_value=1, value=int(l_alvo.get("ordem", 100)), step=10)
                lp_niveis = st.multiselect(
                    "Equipes que veem este link",
                    EQUIPES_LINKS,
                    default=[n for n in l_alvo.get("niveis_visiveis") or EQUIPES_LINKS if n in EQUIPES_LINKS],
                    help="Gestor e Admin sempre veem todos os links, independente desta seleção.",
                )
                lp_ativo = st.checkbox("Ativo", value=bool(l_alvo.get("ativo", True)))

                b1, b2, b3 = st.columns([2, 2, 8])
                if b1.button("Salvar", type="primary", use_container_width=True, key="btn_salvar_lp"):
                    if not lp_titulo or not lp_url:
                        st.warning("Título e URL são obrigatórios.")
                    elif not lp_url.startswith(("http://", "https://")):
                        st.error("URL deve começar com http:// ou https://.")
                    elif not lp_niveis:
                        st.warning("Selecione ao menos uma equipe (ou Gestor/Admin não terão o que restringir).")
                    else:
                        if em_edicao == "NOVO":
                            if db.inserir_link_padrao(lp_titulo, lp_url, lp_categoria, lp_ordem, atuante_role=role, niveis_visiveis=lp_niveis):
                                listar_links_padrao_cache.clear()
                                _flash("Link adicionado!")
                                st.session_state["link_padrao_em_edicao"] = None
                                st.rerun()
                            else:
                                st.error("Erro ao salvar.")
                        else:
                            if db.atualizar_link_padrao(l_alvo["id"], lp_titulo, lp_url, lp_categoria, lp_ordem, lp_ativo, atuante_role=role, niveis_visiveis=lp_niveis):
                                listar_links_padrao_cache.clear()
                                _flash("Link atualizado!")
                                st.session_state["link_padrao_em_edicao"] = None
                                st.rerun()
                            else:
                                st.error("Erro ao atualizar.")
                if b2.button("Cancelar", use_container_width=True, key="btn_canc_lp"):
                    st.session_state["link_padrao_em_edicao"] = None
                    st.rerun()

        st.divider()
        st.markdown("**Links cadastrados**")
        if not todos_links:
            st.info("Nenhum link cadastrado ainda.")
        else:
            for l in todos_links:
                with st.container(border=True):
                    lc1, lc2, lc3, lc4 = st.columns([4, 3, 2, 3])
                    status = "🟢 Ativo" if l.get('ativo', True) else "🔴 Inativo"
                    equipes = ", ".join(l.get("niveis_visiveis") or []) or "nenhuma"
                    lc1.markdown(f"**{l.get('titulo', 'Sem Título')}**")
                    lc1.caption(f"Visível a: {equipes} (+ Gestor/Admin)")
                    lc2.markdown(f"[Acessar Link]({l.get('url', '')})")
                    lc3.markdown(f"{l.get('categoria', 'Geral')} ({l.get('ordem', 100)}) | {status}")
                    
                    b_edit, b_del = lc4.columns([1, 1])
                    if b_edit.button("Editar", key=f"lp_edit_{l['id']}", use_container_width=True):
                        st.session_state["link_padrao_em_edicao"] = l['id']
                        st.rerun()
                    if b_del.button("Excluir", key=f"btn_excluir_linkpadrao_{l['id']}", use_container_width=True):
                        if db.deletar_link_padrao(l["id"], atuante_role=role):
                            listar_links_padrao_cache.clear()
                            st.rerun()
                        else:
                            st.error("Erro ao excluir.")

# ==========================================
# ABA: MODELO DO RELATÓRIO DE AUDITORIA (ADMIN/GESTOR)
# ==========================================
if "modelo_relatorio" in abas_por_id:
    if aba_selecionada == abas_por_id["modelo_relatorio"]:
        st.subheader("Modelo do relatório de auditoria")
        st.caption("Arquivo com 3 slides: capa, fundo do achado e fechamento. Vale para todos e é guardado cifrado.")
        envio_modelo = st.file_uploader("Novo modelo (.pptx)", type=["pptx"], key="modelo_relatorio_upload")
        if st.button("Salvar modelo", type="primary", disabled=envio_modelo is None):
            try:
                gerar_pptx({}, [], envio_modelo.getvalue())  # recusa arquivo que não serve antes de gravar
            except Exception as erro:
                st.error(f"Este arquivo não serve de modelo: {erro}")
            else:
                if db.salvar_modelo_relatorio(envio_modelo.getvalue(), nome):
                    st.session_state.pop("modelo_relatorio", None)  # a tela do relatório relê do banco
                    st.success("Modelo atualizado.")
                else:
                    st.error("Não foi possível salvar o modelo.")

# ==========================================
# ABA: IMPORTAÇÃO DE PLANILHAS (ADMIN/GESTOR)
# ==========================================
# Centraliza aqui os 3 uploads mensais que antes ficavam espalhados (2 na
# aba própria de Configurações dentro de Amostragem, 1 dentro de
# Produtividade) -- um só lugar pra quem sobe planilha, em vez de caçar o
# botão em cada módulo.
if "importar_planilhas" in abas_por_id:
    if aba_selecionada == abas_por_id["importar_planilhas"]:
        st.caption(
            "Upload centralizado das planilhas mensais que alimentam o sistema. "
            "Cada uma substitui só os dados do mês detectado, sem afetar outros meses já importados."
        )

        if role in ["Admin", "Gestor"]:
            with st.expander("Relatório 5201 (Produtividade)", expanded=False):
                st.caption(
                    "Mesmo arquivo baixado do sistema. Prestador, CPF/CNPJ e demais dados de "
                    "negócio não são armazenados — só o necessário para status e produtividade, "
                    "e mesmo assim de forma cifrada no banco."
                )
                mes_upload_5201 = st.date_input(
                    "Mês de referência deste arquivo",
                    value=date.today().replace(day=1),
                    help="Normalmente é o mês atual. Mude aqui se estiver subindo o arquivo de um mês "
                    "anterior — isso NÃO sobrescreve outros meses já importados, só substitui os dados "
                    "desse mês específico. Só os 2 meses mais recentes ficam guardados.",
                    key="mes_upload_5201",
                )
                mes_referencia_5201 = mes_upload_5201.strftime("%Y-%m")
                arquivo_5201 = st.file_uploader(
                    "Relatório REL5201 (.xlsx ou .csv)", type=["xlsx", "csv"], key="upload_rel5201"
                )
                if arquivo_5201 and st.button(f"Processar e substituir dados de {mes_referencia_5201}", type="primary"):
                    try:
                        with st.spinner("Lendo e importando o relatório..."):
                            df_bruto = ler_relatorio_5201(arquivo_5201)
                            registros_5201 = montar_registros(df_bruto)
                            total_5201 = db.importar_relatorio_5201(
                                registros_5201,
                                importado_por=st.session_state.get("usuario_id"),
                                mes_referencia=mes_referencia_5201,
                            )
                            try:
                                registros_proc = [
                                    {
                                        "processo": str(reg.get("ORDEM")).strip(),
                                        "prestador": str(reg.get("PRESTADOR") or "").strip(),
                                        "qt_procedimento": int(reg.get("QT_PROCEDIMENTO") or 0),
                                        "mes_referencia": mes_referencia_5201,
                                    }
                                    for reg in registros_5201
                                    if reg.get("ORDEM") and reg.get("PRESTADOR")
                                ]
                                if registros_proc:
                                    db.salvar_historico_procedimentos(registros_proc)
                            except Exception:
                                pass
                            # Fila operacional: falha aqui não desfaz a importação, mas é avisada
                            try:
                                calculados_fila = aplicar_relatorio_5201(db, registros_5201)
                                aviso_fila = (
                                    f" Fila operacional: {calculados_fila} processo(s) de Fechado para Calculado."
                                    if calculados_fila else ""
                                )
                            except Exception as erro_fila:
                                aviso_fila = (
                                    " A Fila operacional não foi atualizada; reimporte o arquivo "
                                    f"para tentar de novo ({erro_fila})."
                                )
                        carregar_dados_atuais.clear()
                        buscar_status_processo_cache.clear()
                        _flash(
                            f"{total_5201} processo(s) importado(s) em {mes_referencia_5201} com sucesso."
                            + aviso_fila
                        )
                        st.rerun()
                    except Exception as erro:
                        st.error(f"Falha na importação: {erro}")

        if role == "Admin":
            with st.expander("Planilha mensal da base IA (Amostragem)", expanded=False):
                st.caption(
                    "Sobe a planilha do mês (mesma que alimenta o PowerBI). Substitui "
                    "os dados do mês detectado e mantém só os 2 meses mais recentes na base. "
                    "Traz todas as linhas (liberadas e não liberadas pela IA) -- pode demorar "
                    "bem mais que antes."
                )
                arquivo_ia = st.file_uploader("Planilha mensal (.xlsx)", type=["xlsx"], key="upload_base_ia")
                retomar_ia = st.checkbox(
                    "Retomar import interrompido (reenviando o MESMO arquivo de antes -- "
                    "não apaga o que já foi salvo, só completa o resto)",
                    key="retomar_base_ia",
                )
                if arquivo_ia and st.button("Importar", key="btn_importar_base_ia"):
                    try:
                        with st.spinner("Lendo planilha..."):
                            registros_ia, mes_referencia_ia, total_bruto_ia = preparar_registros_base_ia(arquivo_ia)
                        if not registros_ia:
                            st.warning("Nenhuma linha válida encontrada nesta planilha.")
                        else:
                            barra_ia = st.progress(0.0, text=f"Importando 0/{len(registros_ia)}...")

                            def _atualizar_barra_ia(enviados, total):
                                barra_ia.progress(enviados / total, text=f"Importando {enviados}/{total}...")

                            total_inserido_ia = db.importar_base_ia(
                                registros_ia, mes_referencia_ia, ao_progredir=_atualizar_barra_ia, retomar=retomar_ia
                            )
                            # Grava também no formato de bucket (1 linha por
                            # processo, ver shared/database.py) -- em paralelo
                            # ao import de sempre acima, que continua valendo
                            # como recurso de emergência caso o bucket dê
                            # problema. Não entra no retomar/barra de progresso
                            # (lote único, processo é bem mais rápido que o
                            # import por guia).
                            db.importar_base_ia_bucket(registros_ia, mes_referencia_ia)
                            barra_ia.empty()
                            # Sem isso, a Lista de processos do mês (Amostragem), o
                            # Farol Mensal e as 4 buscas por processo continuariam
                            # mostrando o mês anterior até o cache (agora 24h, ver
                            # core/amostragem.py) expirar sozinho.
                            carregar_processos_turso.clear()
                            carregar_processos_ia.clear()
                            buscar_guias_ia_por_processo_cache.clear()
                            buscar_guias_liberadas_ia_por_processo_cache.clear()
                            buscar_imagem_por_guias_cache.clear()
                            st.success(
                                f"Mês {mes_referencia_ia}: {total_inserido_ia} de {total_bruto_ia} linha(s) "
                                f"importadas com sucesso."
                            )
                    except TursoIndisponivelError:
                        alerta_turso_indisponivel()
                    except Exception as erro:
                        st.error(f"Falha na importação: {erro}")

            with st.expander("Planilha mensal de imagem (Amostragem)", expanded=False):
                st.caption(
                    "Sobe a planilha de imagem do mês (colunas obrigatórias: NU_GUIA, "
                    "DENTE_INICIAL, NOME_ARQUIVO). O mês de referência é lido do nome do "
                    "arquivo (ex: '06 2026 ... .xlsx' → junho/2026)."
                )
                arquivo_imagem = st.file_uploader("Planilha de imagem (.xlsx)", type=["xlsx"], key="upload_base_imagem")
                retomar_imagem = st.checkbox(
                    "Retomar import interrompido (reenviando o MESMO arquivo de antes -- "
                    "não apaga o que já foi salvo, só completa o resto)",
                    key="retomar_base_imagem",
                )
                if arquivo_imagem and st.button("Importar imagem", key="btn_importar_imagem"):
                    try:
                        with st.spinner("Lendo planilha..."):
                            registros_img, mes_referencia_img, total_bruto_img = preparar_registros_imagem(arquivo_imagem)
                        if not registros_img:
                            st.warning("Nenhuma linha encontrada nesta planilha.")
                        else:
                            barra_img = st.progress(0.0, text=f"Importando 0/{len(registros_img)}...")

                            def _atualizar_barra_img(enviados, total):
                                barra_img.progress(enviados / total, text=f"Importando {enviados}/{total}...")

                            total_inserido_img = db.importar_base_imagem(
                                registros_img, mes_referencia_img, ao_progredir=_atualizar_barra_img,
                                retomar=retomar_imagem,
                            )
                            barra_img.empty()
                            # Sem isso, um processo já aberto nas 24h anteriores
                            # continuaria mostrando o dado de imagem do mês
                            # anterior até o cache vencer sozinho -- achado em
                            # 2026-09-25 (a base de imagem tem cadência própria,
                            # reimportada todo mês, separada da base IA).
                            buscar_imagem_por_guias_cache.clear()
                            st.success(
                                f"Mês {mes_referencia_img}: {total_inserido_img} de {total_bruto_img} "
                                f"linha(s) importadas com sucesso."
                            )
                    except TursoIndisponivelError:
                        alerta_turso_indisponivel()
                    except Exception as erro:
                        st.error(f"Falha na importação: {erro}")

            with st.expander("Planilha REL5310 — glosas administrativas (Amostragem)", expanded=False):
                st.caption(
                    "Sobe o REL5310 já reduzido (só as linhas com glosa administrativa grave, ex.: "
                    "046, 066 — o arquivo original tem CPF/CNPJ e nome de paciente em toda linha, "
                    "não suba ele inteiro). Só o necessário pra sinalizar na Amostragem é gravado "
                    f"(processo, guia, procedimento, código e justificativa da glosa) -- linhas com "
                    "glosa ≥ 400 são ignoradas mesmo que venham no arquivo, como trava extra. O mês "
                    "de referência é lido de DATA DE PAGAMENTO."
                )
                arquivo_5310 = st.file_uploader("Relatório REL5310 (.xlsx)", type=["xlsx"], key="upload_5310")
                retomar_5310 = st.checkbox(
                    "Retomar import interrompido (reenviando o MESMO arquivo de antes -- "
                    "não apaga o que já foi salvo, só completa o resto)",
                    key="retomar_5310",
                )
                if arquivo_5310 and st.button("Importar REL5310", key="btn_importar_5310"):
                    try:
                        with st.spinner("Lendo planilha..."):
                            registros_5310, mes_referencia_5310, total_bruto_5310, nao_cruzados_5310 = preparar_registros_5310(arquivo_5310)
                        if not registros_5310:
                            st.warning(
                                "Nenhuma linha com glosa administrativa (< 400) encontrada nesse arquivo."
                            )
                        else:
                            barra_5310 = st.progress(0.0, text=f"Importando 0/{len(registros_5310)}...")

                            def _atualizar_barra_5310(enviados, total):
                                barra_5310.progress(enviados / total, text=f"Importando {enviados}/{total}...")

                            total_inserido_5310 = db.importar_5310(
                                registros_5310, mes_referencia_5310, ao_progredir=_atualizar_barra_5310,
                                retomar=retomar_5310,
                            )
                            # Bucket em paralelo (ver comentário equivalente no
                            # import da base IA acima).
                            db.importar_5310_bucket(registros_5310, mes_referencia_5310)
                            barra_5310.empty()
                            carregar_glosas_5310.clear()
                            buscar_glosas_5310_por_processo_cache.clear()
                            msg_cruzamento = (
                                f" {nao_cruzados_5310} não bateram pelo nome do procedimento e ficaram "
                                "com o código TUSS do arquivo." if nao_cruzados_5310 else " Todos os "
                                "procedimentos bateram com o catálogo pelo nome."
                            )
                            st.success(
                                f"Mês {mes_referencia_5310}: {total_inserido_5310} glosa(s) administrativa(s) "
                                f"importada(s) (de {total_bruto_5310} linha(s) no arquivo).{msg_cruzamento}"
                            )
                    except TursoIndisponivelError:
                        alerta_turso_indisponivel()
                    except Exception as erro:
                        st.error(f"Falha na importação: {erro}")

            with st.expander("Lista PAR — Análise Integral (Amostragem)", expanded=False):
                st.caption(
                    "Sobe a lista mensal de prestadores de Análise de Risco (PAR), recebida "
                    "previamente por nome e cruzada aqui pelo número de processo. Usa a 1ª aba "
                    "do arquivo e só as 3 primeiras colunas (Execução, Processo, Prestador). "
                    "SUBSTITUI a lista inteira de Análise Integral — processos do mês anterior "
                    "que não estiverem nesta planilha deixam de ser Análise Integral."
                )
                mes_par = st.date_input(
                    "Mês de referência desta lista PAR",
                    value=date.today().replace(day=1),
                    key="mes_upload_par",
                )
                arquivo_par = st.file_uploader(
                    "Lista PAR (.xlsx)", type=["xlsx"], key="upload_par"
                )
                if arquivo_par and st.button("Importar lista PAR", key="btn_importar_par", type="primary"):
                    try:
                        with st.spinner("Lendo planilha e cruzando com a 5201 atual..."):
                            df_par = pd.read_excel(arquivo_par, sheet_name=0).iloc[:, :3]
                            df_par.columns = ["EXECUCAO", "PROCESSO", "PRESTADOR"]
                            df_par["PROCESSO"] = df_par["PROCESSO"].apply(
                                lambda v: str(int(v)) if pd.notna(v) else None
                            )
                            df_par["EXECUCAO_NORM"] = df_par["EXECUCAO"].apply(_norm)

                            df_5201 = carregar_dados_atuais()
                            mapa_execucao = dict(zip(df_5201["ORDEM"], df_5201["EXECUCAO"].apply(_norm))) \
                                if "EXECUCAO" in df_5201.columns else {}
                            ordens_validas = set(df_5201["ORDEM"])

                            total_linhas = len(df_par)
                            sem_processo = df_par["PROCESSO"].isna().sum()
                            df_par = df_par[df_par["PROCESSO"].notna()]
                            df_par["achou_processo"] = df_par["PROCESSO"].isin(ordens_validas)
                            nao_encontrados = (~df_par["achou_processo"]).sum()
                            df_par = df_par[df_par["achou_processo"]]
                            df_par["execucao_bate"] = df_par.apply(
                                lambda r: mapa_execucao.get(r["PROCESSO"]) == r["EXECUCAO_NORM"], axis=1
                            )
                            execucao_divergente = (~df_par["execucao_bate"]).sum()
                            df_par = df_par[df_par["execucao_bate"]]

                            processos_ok = df_par["PROCESSO"].tolist()
                        if not processos_ok:
                            st.warning("Nenhum processo da planilha bateu com a 5201 atual. Nada foi importado.")
                        else:
                            marcado_por = f"Importação PAR {mes_par.strftime('%m/%Y')}"
                            total_par = db.substituir_analise_integral(processos_ok, marcado_por)
                            buscar_analise_integral_cache.clear()
                            listar_processos_par_cache.clear()
                            descartados = total_linhas - total_par
                            msg_descarte = (
                                f" {descartados} linha(s) descartada(s) ({sem_processo} sem nº de processo, "
                                f"{nao_encontrados} não encontrado(s) na 5201 atual, "
                                f"{execucao_divergente} com execução divergente)." if descartados else ""
                            )
                            st.success(
                                f"{total_par} processo(s) marcados como Análise Integral.{msg_descarte}"
                            )
                    except Exception as erro:
                        st.error(f"Falha na importação: {erro}")

            with st.expander("Planilha de Clusterização de Município (A/B/C/D)", expanded=False):
                st.caption(
                    "Sobe a planilha 'cluster BI.xlsx' (aba 'Cluster') pra mostrar o cluster do "
                    "município do processo no cabeçalho da Amostragem. Substitui o catálogo "
                    "inteiro a cada import — não é um dado mensal, é a lista completa de "
                    "município x cluster mantida pelo BI. Cruza com o REL5201 pelo par "
                    "cidade/UF, então CIDADE/UF precisam estar no REL5201 importado."
                )
                arquivo_cluster = st.file_uploader(
                    "Planilha de clusterização (.xlsx)", type=["xlsx"], key="upload_cluster"
                )
                if arquivo_cluster and st.button("Importar clusterização", key="btn_importar_cluster"):
                    try:
                        with st.spinner("Lendo planilha..."):
                            registros_cluster = preparar_registros_cluster(arquivo_cluster)
                        if not registros_cluster:
                            st.warning("Nenhum município válido encontrado na aba 'Cluster' desse arquivo.")
                        else:
                            total_cluster = db.importar_cluster_municipios(registros_cluster)
                            carregar_mapa_cluster.clear()
                            st.success(f"{total_cluster} município(s) importado(s) com sucesso.")
                    except Exception as erro:
                        st.error(f"Falha na importação: {erro}")
