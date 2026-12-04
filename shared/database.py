import streamlit as st
import requests
from shared.egress_metrics import supabase_get
import hashlib
import json
import time
import bcrypt
from datetime import datetime, timezone
from urllib.parse import quote
from cryptography.fernet import Fernet
import base64

# Dado bruto mensal (base_ia_guias, base_imagem_procedimentos) mora no Turso,
# não no Supabase -- são as 2 maiores tabelas e não têm dado sensível (nunca
# tiveram nome de prestador/CPF/CNPJ, só guia/procedimento/operador). Listas
# abaixo são a ÚNICA porta de entrada pro Turso: qualquer campo fora dessas
# listas é rejeitado em vez de ignorado silenciosamente (ver
# _importar_por_mes_turso) -- trava contra um campo sensível entrar por
# engano numa edição futura.
TURSO_CAMPOS_BASE_IA = (
    "nu_ordem", "nu_guia", "cd_procedimento", "ds_grupo",
    "liberacao", "mes_referencia", "total_guias_processo", "cd_operador_atend",
)
TURSO_CAMPOS_BASE_IMAGEM = (
    "nu_guia", "cd_procedimento", "dente_inicial", "status_proced",
    "tem_imagem", "mes_referencia",
)
# REL5310 (glosas administrativas graves, ex.: 046 "imagem em histórico de
# beneficiários distintos") -- só os campos necessários pra sinalizar na
# Amostragem. O arquivo original tem CPF/CNPJ e nome de paciente em toda
# linha; essa trava garante que esse dado sensível nunca entre aqui, mesmo
# que uma edição futura tente ler mais colunas do CSV.
TURSO_CAMPOS_5310 = (
    "nu_ordem", "nu_guia", "cd_procedimento", "nomenclatura_procedimento",
    "glosa", "tipo_glosa", "justificativa_glosa", "mes_referencia",
)


class SupabaseHTTPError(RuntimeError):
    """Resposta não-2xx do PostgREST numa leitura paginada (_get_paginado)."""

    def __init__(self, mensagem: str, status_code: int):
        super().__init__(mensagem)
        self.status_code = status_code


class TursoIndisponivelError(RuntimeError):
    """Turso recusou a operação por limite do PLANO (code "BLOCKED", ex.:
    cota de leitura mensal estourada) -- não é bug de query nem de dado.
    Views que dependem de Turso (Amostragem, Farol Mensal, upload de base
    IA/imagem/5310 em Configurações) capturam isso pra mostrar um aviso
    amigável em vez de deixar a tela inteira quebrar com traceback (ver
    shared.ui.alerta_turso_indisponivel)."""


class DatabaseManager:
    def __init__(self):
        # Acessa os segredos do Streamlit
        self.supabase_url = st.secrets["supabase"]["url"]
        self.supabase_key = st.secrets["supabase"]["key"]
        # service_role: chave privilegiada usada apenas em operações admin
        # (ex: reset de senha). NUNCA deve sair do servidor.
        self._service_role = st.secrets["supabase"].get("service_role", "")

        # Inicializa a criptografia Fernet
        self.fernet = Fernet(st.secrets["seguranca"]["fernet_key"].encode('utf-8'))

        # Headers padrão para a API REST do Supabase (PostgREST).
        # return=minimal: escrita não devolve a linha gravada/apagada no corpo
        # da resposta -- quase nenhum chamador usa esse retorno, e ele conta
        # como egress igual a uma leitura (ex.: cada DELETE em lote do
        # REL5201 devolvia até 5.000 linhas cifradas à toa). Quem precisa do
        # retorno (ID recém-criado) pede return=representation na própria
        # chamada -- ver criar_usuario, inserir_alinhamento, inserir_link_util.
        self.headers = {
            "apikey": self.supabase_key,
            "Authorization": f"Bearer {self.supabase_key}",
            "Content-Type": "application/json",
            "Prefer": "return=minimal"
        }

        # Turso: só as tabelas de dado bruto mensal (ver TURSO_CAMPOS_* acima).
        # URL vem como libsql://..., a API HTTP usa https://.
        turso_cfg = st.secrets.get("turso", {})
        self.turso_url = turso_cfg.get("url", "").replace("libsql://", "https://")
        self._turso_token_leitura = turso_cfg.get("token_leitura", "")
        self._turso_token_escrita = turso_cfg.get("token_escrita", "")

    def _admin_headers(self):
        """Headers com service_role para operações que exigem privilégio total.
        Nunca chamado a partir de código que possa ser acionado por usuário
        não-Admin — a checagem de role é feita antes por quem invoca."""
        if not self._service_role:
            raise RuntimeError("service_role não configurada em st.secrets['supabase']")
        return {
            "apikey": self._service_role,
            "Authorization": f"Bearer {self._service_role}",
            "Content-Type": "application/json",
            "Prefer": "return=minimal",
        }

    def _get_paginado(self, url: str, params: dict = None, headers: dict = None) -> list:
        """GET com paginação via Range header, em blocos de 1000 -- o
        PostgREST corta em 1000 linhas por padrão sem isso (já causou dado
        real sumir da tela: alinhamentos_lidos tem 1454 linhas, e sem
        paginar as confirmações que caíam depois da linha 1000 pareciam
        "pendentes" mesmo já confirmadas). Usar sempre que a tabela puder
        crescer além de 1000 linhas pra um único filtro/endpoint.

        `headers`: por padrão usa self.headers (chave anon); passe
        self._admin_headers() pras tabelas que exigem service_role (RLS sem
        policy pra anon, ex.: permissoes_modulos)."""
        base_headers = headers if headers is not None else self.headers
        todas = []
        tamanho_pagina = 1000
        inicio = 0
        while True:
            headers_paginado = {**base_headers, "Range-Unit": "items", "Range": f"{inicio}-{inicio + tamanho_pagina - 1}"}
            # nao-paginado: e a propria implementacao de _get_paginado
            r = supabase_get(url, operation="get_paginado", headers=headers_paginado, params=params)
            if r.status_code not in (200, 206):
                # Nunca devolver silenciosamente as paginas ja lidas como se
                # fossem a tabela inteira -- uma falha transitoria no meio da
                # paginacao (timeout, 5xx) faria o caller tratar dado parcial
                # como completo, exatamente o bug de "corte em 1000 linhas"
                # que essa funcao existe pra evitar, so que disparado por
                # falha de rede em vez de falta de paginacao.
                raise SupabaseHTTPError(
                    f"Falha ao paginar {url} (offset {inicio}): "
                    f"HTTP {r.status_code} -- {r.text[:200]}",
                    r.status_code,
                )
            lote = r.json()
            todas.extend(lote)
            if len(lote) < tamanho_pagina:
                break
            inicio += tamanho_pagina
        return todas

    def registrar_uso_tela(self, usuario_id, role, tela) -> None:
        """Uma linha em uso_telas quando a pessoa entra numa tela (app.py chama
        só na troca de tela, não a cada clique). Timeout curto: registro de
        uso nunca pode segurar a navegação -- quem chama também ignora erro."""
        requests.post(
            f"{self.supabase_url}/rest/v1/uso_telas",
            headers=self.headers,
            json={"usuario_id": usuario_id, "role": role, "tela": tela},
            timeout=3,
        )

    def _get(self, endpoint: str) -> list:
        return self._get_paginado(f"{self.supabase_url}/rest/v1/{endpoint}")

    # --- Turso (API HTTP /v2/pipeline) -- só base_ia_guias/base_imagem_procedimentos ---
    @staticmethod
    def _turso_arg(valor):
        """Converte um valor Python pro formato tipado que a API do Turso espera em `args`."""
        if valor is None:
            return {"type": "null"}
        if isinstance(valor, bool):
            return {"type": "integer", "value": "1" if valor else "0"}
        if isinstance(valor, int):
            return {"type": "integer", "value": str(valor)}
        if isinstance(valor, float):
            return {"type": "float", "value": valor}
        return {"type": "text", "value": str(valor)}

    @staticmethod
    def _turso_valor(celula: dict):
        """Converte uma célula tipada do resultado do Turso de volta pra Python."""
        tipo = celula.get("type")
        if tipo == "null":
            return None
        if tipo == "integer":
            return int(celula["value"])
        if tipo == "float":
            return float(celula["value"])
        return celula.get("value")

    def _turso_linhas(self, resultado: dict) -> list:
        """Converte {cols, rows} do Turso numa lista de dicts (mesmo formato
        que os métodos do Supabase já devolvem)."""
        colunas = [c["name"] for c in resultado.get("cols", [])]
        return [
            {col: self._turso_valor(cel) for col, cel in zip(colunas, linha)}
            for linha in resultado.get("rows", [])
        ]

    # Depois de um "BLOCKED" do Turso, não tenta de novo por 10min. Atributo
    # de classe = vale pro processo inteiro (todas as sessões). Sem isso, as
    # buscas sem fallback (imagem da Amostragem, Farol Mensal) refaziam a
    # chamada em todo clique: o st.cache_data não guarda erro, só resultado.
    _TURSO_PAUSA_APOS_BLOQUEIO_S = 600
    _turso_bloqueado_ate = 0.0

    def _turso_pipeline(self, statements: list, token: str) -> list:
        """Executa uma lista de statements SQL ({"sql":..., "args":[...]})
        numa única requisição HTTP ao Turso. Retorna a lista de `result`,
        um por statement, na mesma ordem."""
        if not token:
            raise RuntimeError("Token do Turso não configurado em st.secrets['turso']")
        if time.time() < DatabaseManager._turso_bloqueado_ate:
            raise TursoIndisponivelError(
                "Turso bloqueado por limite do plano (nova tentativa só depois da pausa)"
            )
        body ={"requests": [{"type": "execute", "stmt": s} for s in statements] + [{"type": "close"}]}
        resp = requests.post(
            f"{self.turso_url}/v2/pipeline",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json=body,
            # 120s (não 60s): _importar_por_mes_turso agora agrupa varios
            # INSERTs de ate `lote` linhas numa unica chamada de pipeline pra
            # reduzir ida-e-volta de rede -- um pipeline com varias
            # instrucoes de milhares de linhas pode legitimamente passar de
            # 60s numa planilha grande.
            timeout=120,
        )
        if not resp.ok:
            raise RuntimeError(f"Falha no Turso: HTTP {resp.status_code} — {resp.text[:500]}")
        data = resp.json()
        resultados = []
        for item in data["results"][:-1]:  # último item é sempre o "close"
            if item["type"] == "error":
                erro = item.get("error") or {}
                mensagem = f"Falha no Turso (SQL): {erro}"
                # code "BLOCKED" -- limite do plano estourado (ex.: leitura
                # mensal), não bug de query nem de dado (visto em produção
                # 2026-09-23: "SQL read operations are forbidden ... do you
                # need to upgrade your plan?"). Sinaliza com um tipo próprio
                # pra UI mostrar um aviso amigável em vez de deixar a página
                # inteira quebrar com traceback -- ver TursoIndisponivelError.
                if isinstance(erro, dict) and erro.get("code") == "BLOCKED":
                    DatabaseManager._turso_bloqueado_ate = time.time() + self._TURSO_PAUSA_APOS_BLOQUEIO_S
                    raise TursoIndisponivelError(mensagem)
                raise RuntimeError(mensagem)
            resultados.append(item["response"]["result"])
        return resultados

    def _importar_por_mes_turso(
        self, tabela: str, registros: list, mes_referencia: str,
        campos_permitidos: tuple, manter_meses: int = 2, lote: int = 500,
        lotes_por_requisicao: int = 16, ao_progredir=None, retomar: bool = False,
    ) -> int:
        """Equivalente ao _importar_por_mes (Supabase), mas pro Turso: apaga
        o mês informado, insere os novos registros em lotes (multi-row
        INSERT) e mantém só `manter_meses` mais recentes. Só aceita campos
        em `campos_permitidos` -- ver comentário nas constantes TURSO_CAMPOS_*
        no topo do arquivo. `ao_progredir(enviados, total)`, se informado, é
        chamado a cada lote inserido -- pra UI mostrar barra de progresso.

        `lotes_por_requisicao`: quantos INSERTs de `lote` linhas cada vão
        juntos numa ÚNICA chamada HTTP ao Turso (via _turso_pipeline, que já
        aceita uma lista de statements). Antes eram 1 requisição por lote --
        numa planilha de centenas de milhares de linhas isso vira centenas
        de idas-e-voltas de rede SEQUENCIAIS (cada uma espera a anterior
        responder), o maior gargalo real da importação. Agrupar N lotes por
        requisição corta o número de round-trips por N, sem aumentar o
        tamanho de cada INSERT individual (mesmo `lote` de sempre, já
        validado em produção).

        `retomar=True`: pula o DELETE e conta quantas linhas desse mês já
        existem na tabela, pulando essa quantidade no INÍCIO de `registros`
        antes de inserir o resto -- retoma um import que caiu no meio sem
        reenviar tudo de novo. Só é seguro se `registros` vier do MESMO
        arquivo/mesma ordem do import interrompido (a leitura do xlsx é
        sempre na mesma ordem, então reenviar o mesmo arquivo é seguro)."""
        permitidos = set(campos_permitidos)
        for reg in registros:
            extras = set(reg.keys()) - permitidos
            if extras:
                raise ValueError(
                    f"Campo(s) não permitido(s) pro Turso ({tabela}): {sorted(extras)}. "
                    f"Só {sorted(permitidos)} são aceitos."
                )

        token = self._turso_token_escrita

        def _apagar_em_lotes(mes: str, lote_delete: int = 20000):
            # Mesmo cuidado do Supabase: apaga em páginas em vez de um DELETE
            # só, pra nunca arriscar estourar timeout num mês com centenas de
            # milhares de linhas.
            while True:
                resultado = self._turso_pipeline([{
                    "sql": f"DELETE FROM {tabela} WHERE id IN "
                           f"(SELECT id FROM {tabela} WHERE mes_referencia = ? LIMIT ?)",
                    "args": [self._turso_arg(mes), self._turso_arg(lote_delete)],
                }], token)[0]
                if int(resultado.get("affected_row_count") or 0) == 0:
                    break

        total_registros = len(registros)
        ja_inseridas = 0
        if retomar:
            resultado_count = self._turso_pipeline([{
                "sql": f"SELECT COUNT(*) AS n FROM {tabela} WHERE mes_referencia = ?",
                "args": [self._turso_arg(mes_referencia)],
            }], token)[0]
            ja_inseridas = int(resultado_count["rows"][0][0]["value"])
        else:
            _apagar_em_lotes(mes_referencia)

        colunas = list(campos_permitidos)
        pendentes = registros[ja_inseridas:]
        total = ja_inseridas
        if ao_progredir and ja_inseridas:
            ao_progredir(total, total_registros)
        placeholder_linha = "(" + ",".join("?" * len(colunas)) + ")"
        lotes = [pendentes[i:i + lote] for i in range(0, len(pendentes), lote)]
        for i in range(0, len(lotes), lotes_por_requisicao):
            grupo = lotes[i:i + lotes_por_requisicao]
            statements = []
            for pedaco in grupo:
                sql = (
                    f"INSERT INTO {tabela} ({','.join(colunas)}) VALUES "
                    + ",".join([placeholder_linha] * len(pedaco))
                )
                args = [self._turso_arg(reg.get(col)) for reg in pedaco for col in colunas]
                statements.append({"sql": sql, "args": args})
            self._turso_pipeline(statements, token)
            total += sum(len(pedaco) for pedaco in grupo)
            if ao_progredir:
                ao_progredir(total, total_registros)

        # Quais meses existem, pra decidir o que apagar: consulta a
        # _controle_meses (poucas linhas) em vez de "SELECT DISTINCT
        # mes_referencia FROM tabela", que varreria a tabela inteira
        # (centenas de milhares de linhas) só pra achar 1-2 valores --
        # desperdício de read/write no Turso.
        self._turso_pipeline([{
            "sql": "INSERT INTO _controle_meses (tabela, mes_referencia) VALUES (?, ?) "
                   "ON CONFLICT(tabela, mes_referencia) DO NOTHING",
            "args": [self._turso_arg(tabela), self._turso_arg(mes_referencia)],
        }], token)
        resultado_meses = self._turso_pipeline([{
            "sql": "SELECT mes_referencia FROM _controle_meses WHERE tabela = ?",
            "args": [self._turso_arg(tabela)],
        }], token)[0]
        meses = sorted({linha[0]["value"] for linha in resultado_meses.get("rows", [])}, reverse=True)
        for mes_antigo in meses[manter_meses:]:
            _apagar_em_lotes(mes_antigo)
            self._turso_pipeline([{
                "sql": "DELETE FROM _controle_meses WHERE tabela = ? AND mes_referencia = ?",
                "args": [self._turso_arg(tabela), self._turso_arg(mes_antigo)],
            }], token)

        return total

    def buscar_guias_vistas(self, nu_guias: list) -> set:
        """Guias (NU_GUIA) já marcadas como auditadas/vistas, dentre as informadas.

        Sem vínculo a usuário — é uma marcação compartilhada entre todos.
        """
        if not nu_guias:
            return set()
        # Paginado: já existe processo com mais de 1000 itens -- o limite de
        # 1000 do PostgREST vale pra RESPOSTA, não pra quantos valores tem
        # no IN(), então um processo grande com muitas guias já marcadas
        # podia vir cortado (guia real "vista" aparecendo como não vista).
        # order= obrigatorio numa consulta paginada em varias requisicoes --
        # sem ordenacao explicita o Postgres nao garante a mesma posicao de
        # linha entre a pagina 1 e a pagina 2 se houver escrita concorrente
        # no meio (e ha: cada guia marcada como vista grava direto do
        # navegador, ver marcarVistaNoServidor), podendo fazer uma guia
        # sumir das duas paginas e voltar como "nao vista".
        # Lista de guias em lotes de 300 -- um processo com muitos milhares
        # de guias jogaria tudo num IN() só, e a URL poderia estourar limite
        # de tamanho de servidor/proxy, fazendo a busca inteira falhar.
        vistas = set()
        tamanho_lote = 300
        for i in range(0, len(nu_guias), tamanho_lote):
            lote = nu_guias[i:i + tamanho_lote]
            filtro = ",".join(str(g) for g in lote)
            url = f"{self.supabase_url}/rest/v1/amostragem_guias_vistas?nu_guia=in.({filtro})&select=nu_guia&order=nu_guia"
            vistas.update(item["nu_guia"] for item in self._get_paginado(url))
        return vistas

    # --- Base IA (Amostragem BETA): guias importadas mensalmente (todas as
    # linhas da planilha, liberadas e não liberadas -- ver
    # preparar_registros_base_ia). Tabela vive no Turso (dado bruto, sem
    # informação sensível) -- ver TURSO_CAMPOS_BASE_IA no topo do arquivo. ---
    def buscar_guias_ia_por_processo(self, nu_ordem: str) -> list:
        """Guias com LIBERACAO=N da base IA para um número de processo
        (NU_ORDEM) -- é só isso que a tela de Amostragem audita, mesmo a
        tabela guardando liberadas também (pro cálculo de % Biometria da
        lista de processos).

        Tenta o bucket (base_processo_bucket, 1 row_read por processo)
        primeiro; só cai pra tabela antiga (1 row_read por GUIA) se o
        processo ainda não tiver bucket nesse mês -- ver comentário em
        _importar_bucket_por_mes. Mantém o caminho antigo intacto de
        propósito (recurso de emergência caso o bucket dê problema)."""
        try:
            bucket = self.buscar_bucket_processo(nu_ordem)
        except TursoIndisponivelError:
            bucket = None
        if bucket and bucket["guias_ia"]:
            total = len(bucket["guias_ia"])
            return [
                {**g, "total_guias_processo": total}
                for g in bucket["guias_ia"] if g.get("liberacao") == "N"
            ]
        try:
            resultado = self._turso_pipeline([{
                "sql": "SELECT nu_guia, cd_procedimento, ds_grupo, total_guias_processo, cd_operador_atend "
                       "FROM base_ia_guias WHERE nu_ordem = ? AND liberacao = 'N'",
                "args": [self._turso_arg(str(nu_ordem))],
            }], self._turso_token_leitura)[0]
            return self._turso_linhas(resultado)
        except TursoIndisponivelError:
            return self._fallback_guias_ia_por_processo(nu_ordem, "N")

    def buscar_guias_liberadas_ia_por_processo(self, nu_ordem: str) -> list:
        """Guias com LIBERACAO=S (já liberadas pela IA) pra um processo. Por
        padrão não entram no sorteio/contagem da Amostragem, só consulta --
        exceto quando o processo está marcado como "Análise Integral" (ver
        buscar_analise_integral), caso em que a tela soma essas guias às
        pendentes (N) na análise principal.

        Mesma preferência por bucket de buscar_guias_ia_por_processo, ver lá."""
        try:
            bucket = self.buscar_bucket_processo(nu_ordem)
        except TursoIndisponivelError:
            bucket = None
        if bucket and bucket["guias_ia"]:
            return [g for g in bucket["guias_ia"] if g.get("liberacao") == "S"]
        try:
            resultado = self._turso_pipeline([{
                "sql": "SELECT nu_guia, cd_procedimento, ds_grupo, cd_operador_atend "
                       "FROM base_ia_guias WHERE nu_ordem = ? AND liberacao = 'S'",
                "args": [self._turso_arg(str(nu_ordem))],
            }], self._turso_token_leitura)[0]
            return self._turso_linhas(resultado)
        except TursoIndisponivelError:
            return self._fallback_guias_ia_por_processo(nu_ordem, "S")

    def _fallback_guias_ia_por_processo(self, nu_ordem: str, liberacao: str) -> list:
        """GAMBIARRA TEMPORÁRIA (ver docs/turso_bloqueado_2026-09-23.md):
        mesma consulta de buscar_guias_ia_por_processo/
        buscar_guias_liberadas_ia_por_processo, só que em
        turso_fallback_base_ia_guias no Supabase -- só tem o mês populado
        manualmente enquanto o Turso está bloqueado por limite do plano
        (ver scripts/popular_fallback_turso.py). Apagar esta função e a
        tabela quando o Turso normalizar."""
        ordem = str(nu_ordem).strip()
        campos = (
            "nu_guia,cd_procedimento,ds_grupo,cd_operador_atend" if liberacao == "S"
            else "nu_guia,cd_procedimento,ds_grupo,total_guias_processo,cd_operador_atend"
        )
        url = (
            f"{self.supabase_url}/rest/v1/turso_fallback_base_ia_guias"
            f"?nu_ordem=eq.{ordem}&liberacao=eq.{liberacao}&select={campos}"
        )
        return self._get_fallback_turso(url)

    def _get_fallback_turso(self, url: str) -> list:
        """Leitura nas tabelas turso_fallback_*. Tabela inexistente (HTTP 404)
        vira TursoIndisponivelError: essas tabelas são apagadas pelo job
        pg_cron `apagar_fallback_turso` (03/10/2026), e se nesse dia o Turso
        ainda estiver bloqueado a tela tem que ficar sem os dados em silêncio,
        como já fica quando o fallback falha, em vez de quebrar."""
        try:
            return self._get_paginado(url)
        except SupabaseHTTPError as erro:
            if erro.status_code == 404:
                raise TursoIndisponivelError(str(erro)) from erro
            raise

    # --- Análise Integral (prestadores de risco: analisa também as guias já liberadas pela IA) ---
    def buscar_analise_integral(self, processo) -> dict | None:
        """Registro de marcação "Análise Integral" pra esse processo, se
        existir. Processos assim precisam ter TODAS as guias revisadas
        (inclusive liberacao=S), não só as pendentes -- alguns prestadores
        de análise de risco exigem cobertura integral."""
        url = f"{self.supabase_url}/rest/v1/amostragem_analise_integral?processo=eq.{processo}&select=*"
        linhas = self._get_paginado(url)
        return linhas[0] if linhas else None

    def listar_processos_analise_integral(self) -> set:
        """Todos os processos marcados como Análise Integral (lista PAR)."""
        url = f"{self.supabase_url}/rest/v1/amostragem_analise_integral?select=processo"
        return {str(l["processo"]).strip() for l in self._get_paginado(url)}

    def substituir_analise_integral(self, processos: list[str], marcado_por: str) -> int:
        """Substitui TODA a lista de Análise Integral pelos processos dados
        (import mensal da lista PAR) -- apaga tudo que existia antes e
        insere a lista nova. Não acumula mês a mês: um prestador PAR de
        setembro que não aparece na lista de outubro deixa de ser Análise
        Integral automaticamente. Retorna quantos processos foram marcados."""
        url_delete = f"{self.supabase_url}/rest/v1/amostragem_analise_integral?processo=not.is.null"
        r_delete = requests.delete(url_delete, headers=self.headers)
        if not r_delete.ok:
            raise RuntimeError(
                f"Falha ao limpar amostragem_analise_integral: HTTP {r_delete.status_code} — {r_delete.text[:500]}"
            )
        processos_unicos = sorted({str(p).strip() for p in processos if str(p).strip()})
        if not processos_unicos:
            return 0
        url_insert = f"{self.supabase_url}/rest/v1/amostragem_analise_integral"
        registros = [{"processo": p, "marcado_por": marcado_por} for p in processos_unicos]
        r = requests.post(url_insert, headers=self.headers, json=registros)
        r.raise_for_status()
        return len(processos_unicos)

    def _bucket_mes_mais_recente(self, coluna: str = "guias_ia") -> str | None:
        """Mês mais recente que tem dado NA COLUNA pedida (guias_ia por
        padrão), ou None se nenhum mês tem -- os agregados abaixo caem pro
        caminho antigo nesse caso.

        Por coluna, não pelo bucket inteiro, porque cada fonte tem o seu mês:
        a base IA vem de DT_PRODUCAO (2026-09) e o REL5310 de DATA DE
        PAGAMENTO (2026-11). Pegar o MAX geral fazia o SIA procurar a base IA
        em 2026-11, não achar nada e deixar a lista de processos da Amostragem
        (e o Farol Mensal) vazia -- achado em produção em 2026-10-02."""
        assert coluna in ("guias_ia", "guias_5310", "imagens")
        resultado = self._turso_pipeline([{
            "sql": f"SELECT MAX(mes_referencia) AS mes FROM base_processo_bucket WHERE {coluna} != '[]'",
        }], self._turso_token_leitura)[0]
        linhas = self._turso_linhas(resultado)
        return linhas[0]["mes"] if linhas else None

    def _listar_processos_agregado_bucket(self, mes: str) -> list:
        """Equivalente a listar_processos_agregado, lendo do bucket: 1
        row_read por processo em vez de GROUP_CONCAT sobre todas as guias."""
        resultado = self._turso_pipeline([{
            "sql": "SELECT nu_ordem, guias_ia FROM base_processo_bucket "
                   "WHERE mes_referencia = ? AND guias_ia != '[]'",
            "args": [self._turso_arg(mes)],
        }], self._turso_token_leitura)[0]
        saida = []
        for linha in self._turso_linhas(resultado):
            guias = json.loads(linha["guias_ia"] or "[]")
            pendentes = [g for g in guias if g.get("liberacao") == "N"]
            if not pendentes:
                continue
            saida.append({
                "nu_ordem": linha["nu_ordem"],
                "especialidades": ",".join(sorted({g["ds_grupo"] for g in pendentes if g.get("ds_grupo")})),
                "procedimentos": ",".join(sorted({g["cd_procedimento"] for g in pendentes if g.get("cd_procedimento")})),
                "total_itens": len(guias),
                "itens_biometria": sum(1 for g in guias if g.get("cd_operador_atend") == "CONN_APPOD_NEW"),
                "itens_com_operador": sum(1 for g in guias if g.get("cd_operador_atend")),
            })
        return saida

    def _listar_processos_farol_agregado_bucket(self, mes: str) -> list:
        """Equivalente a listar_processos_farol_agregado, lendo do bucket
        (TODAS as guias, liberadas ou não -- diferente do método acima).
        Agregação em si é a mesma usada pelo Farol Mensal offline (ver
        core.farol_mensal.agregar_processos_farol) -- só achata o JSON de
        cada linha do bucket de volta pro formato flat que essa função
        espera, pra nunca duplicar a lógica de agregação."""
        from core.farol_mensal import agregar_processos_farol
        resultado = self._turso_pipeline([{
            "sql": "SELECT nu_ordem, guias_ia FROM base_processo_bucket "
                   "WHERE mes_referencia = ? AND guias_ia != '[]'",
            "args": [self._turso_arg(mes)],
        }], self._turso_token_leitura)[0]
        registros_flat = [
            {**g, "nu_ordem": linha["nu_ordem"]}
            for linha in self._turso_linhas(resultado)
            for g in json.loads(linha["guias_ia"] or "[]")
        ]
        return agregar_processos_farol(registros_flat, mes_referencia=mes)

    def listar_processos_agregado(self) -> list:
        """Um registro por NU_ORDEM (processo) do mês mais recente em
        base_ia_guias -- agregado em SQL (2 queries numa única chamada ao
        Turso), não puxa as centenas de milhares de linhas cruas pro Python.

        Usado pela lista de processos do mês (Amostragem). Duas consultas
        com escopo DIFERENTE, por propósito:

        1) Especialidades/procedimentos distintos -- só entre as guias SEM
           liberação (liberacao='N'), porque é isso que decide se o processo
           tem crítica pendente de revisão. Guia já liberada pela IA não
           entra nessa conta.
        2) total_itens/itens_biometria/itens_com_operador -- sobre TODAS as
           guias do processo (liberadas + não liberadas), porque o % de
           Biometria da lista precisa refletir o processo inteiro (mesma
           métrica que aparece no PowerBI), não só a fatia pendente de
           revisão. % = biometria/total, mas só quando `itens_com_operador
           > 0` -- processo sem nenhum operador gravado (import antigo)
           fica em branco em vez de aparentar 0%.

        Prefere o bucket (base_processo_bucket) quando ele já tem dado do
        mês mais recente -- import em paralelo grava os dois formatos (ver
        importar_base_ia_bucket), então o resultado é idêntico, só muda o
        custo de leitura (1 row_read por processo em vez de GROUP_CONCAT
        sobre todas as guias). Caminho antigo abaixo fica intocado como
        recurso de emergência."""
        try:
            mes_bucket = self._bucket_mes_mais_recente()
        except TursoIndisponivelError:
            mes_bucket = None
        if mes_bucket:
            try:
                return self._listar_processos_agregado_bucket(mes_bucket)
            except TursoIndisponivelError:
                pass
        try:
            resultado_critica, resultado_biometria = self._turso_pipeline([
                {
                    "sql": "SELECT nu_ordem, "
                           "GROUP_CONCAT(DISTINCT ds_grupo) AS especialidades, "
                           "GROUP_CONCAT(DISTINCT cd_procedimento) AS procedimentos "
                           "FROM base_ia_guias "
                           "WHERE mes_referencia = (SELECT MAX(mes_referencia) FROM base_ia_guias) "
                           "AND liberacao = 'N' "
                           "GROUP BY nu_ordem",
                },
                {
                    "sql": "SELECT nu_ordem, "
                           "COUNT(*) AS total_itens, "
                           "SUM(CASE WHEN cd_operador_atend = 'CONN_APPOD_NEW' THEN 1 ELSE 0 END) AS itens_biometria, "
                           "SUM(CASE WHEN cd_operador_atend IS NOT NULL AND cd_operador_atend != '' THEN 1 ELSE 0 END) AS itens_com_operador "
                           "FROM base_ia_guias "
                           "WHERE mes_referencia = (SELECT MAX(mes_referencia) FROM base_ia_guias) "
                           "GROUP BY nu_ordem",
                },
            ], self._turso_token_leitura)
            linhas_critica = self._turso_linhas(resultado_critica)
            linhas_biometria = {l["nu_ordem"]: l for l in self._turso_linhas(resultado_biometria)}
        except TursoIndisponivelError:
            # GAMBIARRA TEMPORÁRIA (ver docs/turso_bloqueado_2026-09-23.md):
            # mesmas 2 consultas, só que já pré-agregadas em 2 tabelas no
            # Supabase (turso_fallback_ia_criticas/turso_fallback_ia_biometria).
            # Chegaram a ser views calculando GROUP_CONCAT→string_agg na hora,
            # mas agregar ~590 mil linhas a cada leitura estourava o timeout
            # de 3s do PostgREST pra role anon de vez em quando (visto em
            # produção); viraram tabelas, calculadas uma única vez em
            # scripts/popular_fallback_turso.py. Apagar as tabelas e este
            # bloco quando o Turso normalizar.
            linhas_critica = self._get_fallback_turso(f"{self.supabase_url}/rest/v1/turso_fallback_ia_criticas?select=*")
            linhas_biometria = {
                l["nu_ordem"]: l
                for l in self._get_fallback_turso(f"{self.supabase_url}/rest/v1/turso_fallback_ia_biometria?select=*")
            }

        # Uma linha por nu_ordem que TEM guia pendente de revisão (é isso
        # que a lista de processos mostra) -- os campos de biometria vêm do
        # dict auxiliar (processo inteiro), com fallback pra 0 se por algum
        # motivo faltar (não deveria acontecer, mesma tabela/mês).
        for linha in linhas_critica:
            aux = linhas_biometria.get(linha["nu_ordem"], {})
            linha["total_itens"] = aux.get("total_itens", 0)
            linha["itens_biometria"] = aux.get("itens_biometria", 0)
            linha["itens_com_operador"] = aux.get("itens_com_operador", 0)
        return linhas_critica

    def listar_processos_farol_agregado(self) -> list:
        """Um registro por NU_ORDEM do mês mais recente em base_ia_guias,
        considerando TODAS as guias (liberadas e não liberadas) -- usado pelo
        Farol Mensal. Diferente de listar_processos_agregado (lista da
        Amostragem), que só conta especialidades/procedimentos das guias SEM
        liberação: aqui a "crítica" do processo olha o processo inteiro.
        Uma consulta só, agregada em SQL (não puxa as linhas cruas).

        Cada registro: nu_ordem, especialidades/procedimentos (distintos,
        separados por vírgula), pares (especialidade|procedimento distintos,
        separados por vírgula -- pra saber a qual especialidade pertence um
        procedimento crítico), total_itens, itens_biometria (operador
        CONN_APPOD_NEW = biometria facial, mesma regra da Amostragem),
        itens_com_operador (só > 0 quando há operador gravado -- import
        antigo fica sem) e mes_referencia.

        Prefere o bucket quando disponível, mesmo critério de
        listar_processos_agregado -- ver lá."""
        try:
            mes_bucket = self._bucket_mes_mais_recente()
        except TursoIndisponivelError:
            mes_bucket = None
        if mes_bucket:
            try:
                return self._listar_processos_farol_agregado_bucket(mes_bucket)
            except TursoIndisponivelError:
                pass
        resultado = self._turso_pipeline([{
            "sql": "SELECT nu_ordem, "
                   "GROUP_CONCAT(DISTINCT ds_grupo) AS especialidades, "
                   "GROUP_CONCAT(DISTINCT cd_procedimento) AS procedimentos, "
                   "GROUP_CONCAT(DISTINCT COALESCE(ds_grupo, '') || '|' || COALESCE(cd_procedimento, '')) AS pares, "
                   "COUNT(*) AS total_itens, "
                   "SUM(CASE WHEN cd_operador_atend = 'CONN_APPOD_NEW' THEN 1 ELSE 0 END) AS itens_biometria, "
                   "SUM(CASE WHEN cd_operador_atend IS NOT NULL AND cd_operador_atend != '' THEN 1 ELSE 0 END) AS itens_com_operador, "
                   "MAX(mes_referencia) AS mes_referencia "
                   "FROM base_ia_guias "
                   "WHERE mes_referencia = (SELECT MAX(mes_referencia) FROM base_ia_guias) "
                   "GROUP BY nu_ordem",
        }], self._turso_token_leitura)[0]
        return self._turso_linhas(resultado)

    def listar_glosas_5310_agregado(self) -> list:
        """Glosas do REL5310 agregadas por processo e código de glosa: uma
        linha por (nu_ordem, glosa) com a quantidade de guias distintas
        afetadas. Usado pela coluna OBS do Farol Mensal (uma consulta pra
        lista inteira, em vez de buscar_glosas_5310_por_processo um por um).

        NÃO lê do bucket (ainda) de propósito: essa consulta não filtra por
        mês (soma os ~2 meses retidos em base_5310_glosas), e o bucket só
        passa a ter dado a partir do mês em que essa funcionalidade entrou
        no ar -- ler só do bucket perderia o mês mais antigo que ainda está
        apenas na tabela velha, até os dois meses convergirem sozinhos pela
        retenção. Revisitar depois que o bucket cobrir os 2 meses inteiros."""
        resultado = self._turso_pipeline([{
            "sql": "SELECT nu_ordem, glosa, COUNT(DISTINCT nu_guia) AS qtd_guias "
                   "FROM base_5310_glosas "
                   "GROUP BY nu_ordem, glosa",
        }], self._turso_token_leitura)[0]
        return self._turso_linhas(resultado)

    def _importar_por_mes(
        self, tabela: str, registros: list, mes_referencia: str, lote: int = 2000, manter_meses: int = 2
    ) -> int:
        """Substitui os dados do `mes_referencia` informado numa tabela com
        coluna `mes_referencia` (reimportação idempotente) e mantém só os
        `manter_meses` mais recentes. Usado por importar_relatorio_5201 --
        base_ia_guias/base_imagem_procedimentos migraram pro Turso, ver
        _importar_por_mes_turso."""
        def _garantir_ok(response, contexto: str):
            if not response.ok:
                raise RuntimeError(
                    f"Falha no Supabase ({contexto}): HTTP {response.status_code} — "
                    f"{response.text[:500]}"
                )

        url = f"{self.supabase_url}/rest/v1/{tabela}"
        # A role anon tem statement_timeout de 3s — insuficiente pra apagar/inserir
        # centenas de milhares de linhas dessas tabelas mensais. Usa service_role
        # (sem override de timeout, cai no padrão do banco de 2min) só aqui, nas
        # operações de escrita em massa; leituras continuam com self.headers.
        headers_admin = self._admin_headers()
        headers_insert = {**headers_admin, "Prefer": "return=minimal"}

        def _apagar_em_lotes(filtro_query: str, contexto: str, lote_delete: int = 5000):
            # Um DELETE só cobrindo o mês inteiro estoura o statement_timeout
            # de 2min em tabelas grandes (ex: base_imagem_procedimentos, ~900k
            # linhas/mês). Pega o maior id de uma página ordenada e apaga tudo
            # até ali -- URL curta (não depende de listar todos os ids no
            # filtro) e cada lote rápido o bastante pra nunca chegar perto do
            # timeout.
            while True:
                # nao-paginado: limit= explicito (paginacao de DELETE em lotes, nao e leitura)
                r_pagina = requests.get(
                    f"{url}?{filtro_query}&select=id&order=id.asc&limit={lote_delete}",
                    headers=self.headers,
                )
                _garantir_ok(r_pagina, f"listar ids antigos para apagar ({contexto})")
                pagina = r_pagina.json()
                if not pagina:
                    break
                maior_id = pagina[-1]["id"]
                r_delete = requests.delete(
                    f"{url}?{filtro_query}&id=lte.{maior_id}", headers=headers_admin
                )
                _garantir_ok(r_delete, f"apagar lote antigo ({contexto})")

        _apagar_em_lotes(f"mes_referencia=eq.{mes_referencia}", f"mês {mes_referencia} em {tabela}")

        total = 0
        for i in range(0, len(registros), lote):
            pedaco = registros[i:i + lote]
            r_insert = requests.post(url, headers=headers_insert, json=pedaco)
            _garantir_ok(r_insert, f"inserir lote {i}-{i + len(pedaco)} do mês {mes_referencia} em {tabela}")
            total += len(pedaco)

        linhas_meses = self._get_paginado(f"{url}?select=mes_referencia")
        if linhas_meses:
            meses = sorted({item["mes_referencia"] for item in linhas_meses}, reverse=True)
            antigos = meses[manter_meses:]
            if antigos:
                filtro = ",".join(antigos)
                _apagar_em_lotes(f"mes_referencia=in.({filtro})", f"meses antigos ({', '.join(antigos)}) em {tabela}")

        return total

    # --- Bucket por processo (base_processo_bucket): experimento pra reduzir
    # rows_read no Turso (ver docs/turso_bloqueado_2026-09-23.md). Em vez de
    # 1 linha por GUIA (centenas de milhares/mês), 1 linha por PROCESSO, com
    # as guias daquele processo guardadas como array JSON numa coluna --
    # ler o processo inteiro custa 1 row_read em vez de uma pra cada guia.
    # Cada fonte (base IA, REL5310, futuramente imagem) escreve só a SUA
    # coluna (guias_ia/guias_5310/imagens) sem tocar nas outras -- um mesmo
    # processo pode ter linha criada por qualquer uma das 3 primeiro.
    # Filtro/parse do JSON acontece sempre em Python (nunca json_each/
    # json_extract em SQL -- testado e isso reintroduz o custo por elemento
    # que o bucket existe pra evitar). Em produção desde 2026-10 só pra
    # meses importados daqui pra frente -- meses já importados no formato
    # antigo (base_ia_guias/base_5310_glosas) não foram migrados, ficam lá
    # até expirar sozinhos pela retenção de cada tabela (decisão do usuário:
    # sem job de migração).
    def _importar_bucket_por_mes(
        self, campo: str, registros: list, mes_referencia: str, campos_guia: tuple,
        lote: int = 500, lotes_por_requisicao: int = 16, ao_progredir=None,
    ) -> int:
        """Agrupa `registros` (lista flat, 1 item por guia, com `nu_ordem`)
        por processo e grava cada grupo como array JSON na coluna `campo`
        (guias_ia ou guias_5310) de base_processo_bucket. Reseta só essa
        coluna pros processos desse `mes_referencia` antes de regravar
        (reimportação idempotente) -- não mexe nas outras colunas do bucket,
        que podem já ter sido escritas por outra fonte neste mesmo mês.
        `campos_guia`: quais chaves de cada registro entram no JSON (nu_ordem
        e mes_referencia ficam de fora -- já são a chave da linha)."""
        token = self._turso_token_escrita

        agrupado: dict[str, list] = {}
        for reg in registros:
            nu_ordem = str(reg["nu_ordem"])
            agrupado.setdefault(nu_ordem, []).append({c: reg.get(c) for c in campos_guia})

        self._turso_pipeline([{
            "sql": f"UPDATE base_processo_bucket SET {campo} = '[]' WHERE mes_referencia = ?",
            "args": [self._turso_arg(mes_referencia)],
        }], token)

        agora = datetime.now(timezone.utc).isoformat()
        itens = list(agrupado.items())
        lotes = [itens[i:i + lote] for i in range(0, len(itens), lote)]
        enviados = 0
        for i in range(0, len(lotes), lotes_por_requisicao):
            grupo = lotes[i:i + lotes_por_requisicao]
            statements = []
            for pedaco in grupo:
                placeholders = ",".join(["(?,?,?,?)"] * len(pedaco))
                sql = (
                    f"INSERT INTO base_processo_bucket (nu_ordem, mes_referencia, {campo}, atualizado_em) "
                    f"VALUES {placeholders} "
                    f"ON CONFLICT(nu_ordem, mes_referencia) DO UPDATE SET "
                    f"{campo} = excluded.{campo}, atualizado_em = excluded.atualizado_em"
                )
                args = []
                for nu_ordem, guias in pedaco:
                    args += [
                        self._turso_arg(nu_ordem), self._turso_arg(mes_referencia),
                        self._turso_arg(json.dumps(guias, ensure_ascii=False)), self._turso_arg(agora),
                    ]
                statements.append({"sql": sql, "args": args})
            self._turso_pipeline(statements, token)
            enviados += sum(len(pedaco) for pedaco in grupo)
            if ao_progredir:
                ao_progredir(enviados, len(itens))

        self._turso_pipeline([{
            "sql": "INSERT INTO _controle_meses (tabela, mes_referencia) VALUES (?, ?) "
                   "ON CONFLICT(tabela, mes_referencia) DO NOTHING",
            "args": [self._turso_arg("base_processo_bucket"), self._turso_arg(mes_referencia)],
        }], token)
        resultado_meses = self._turso_pipeline([{
            "sql": "SELECT mes_referencia FROM _controle_meses WHERE tabela = ?",
            "args": [self._turso_arg("base_processo_bucket")],
        }], token)[0]
        meses = sorted({linha[0]["value"] for linha in resultado_meses.get("rows", [])}, reverse=True)
        for mes_antigo in meses[2:]:
            while True:
                resultado = self._turso_pipeline([{
                    "sql": "DELETE FROM base_processo_bucket WHERE rowid IN "
                           "(SELECT rowid FROM base_processo_bucket WHERE mes_referencia = ? LIMIT 5000)",
                    "args": [self._turso_arg(mes_antigo)],
                }], token)[0]
                if int(resultado.get("affected_row_count") or 0) == 0:
                    break
            self._turso_pipeline([{
                "sql": "DELETE FROM _controle_meses WHERE tabela = ? AND mes_referencia = ?",
                "args": [self._turso_arg("base_processo_bucket"), self._turso_arg(mes_antigo)],
            }], token)

        return len(agrupado)

    def importar_base_ia_bucket(self, registros: list, mes_referencia: str, ao_progredir=None) -> int:
        """Grava a base IA do mês no formato de bucket (1 linha por
        processo). `registros`: mesmo formato de importar_base_ia (ver
        preparar_registros_base_ia) -- total_guias_processo não entra no
        JSON (é só len(guias_ia) na leitura)."""
        return self._importar_bucket_por_mes(
            "guias_ia", registros, mes_referencia,
            ("nu_guia", "cd_procedimento", "ds_grupo", "liberacao", "cd_operador_atend"),
            ao_progredir=ao_progredir,
        )

    def importar_5310_bucket(self, registros: list, mes_referencia: str, ao_progredir=None) -> int:
        """Grava o REL5310 do mês no formato de bucket (1 linha por
        processo). `registros`: mesmo formato de importar_5310 (ver
        preparar_registros_5310)."""
        return self._importar_bucket_por_mes(
            "guias_5310", registros, mes_referencia,
            ("nu_guia", "cd_procedimento", "nomenclatura_procedimento", "glosa", "tipo_glosa", "justificativa_glosa"),
            ao_progredir=ao_progredir,
        )

    def buscar_bucket_processo(self, nu_ordem: str) -> dict | None:
        """Dados do processo no bucket, já decodificados de JSON. Cada campo
        (guias_ia/guias_5310/imagens) vem do mês mais recente em que ELE tem
        dado -- um mesmo processo pode ter linha em meses diferentes (base IA
        em 2026-09, REL5310 em 2026-11), e a linha mais recente pode nem ter
        guias da IA. None se o processo não tem bucket em NENHUM mês retido
        -- dado anterior à migração, formato antigo (tabela por guia) ainda vale."""
        resultado = self._turso_pipeline([{
            "sql": "SELECT mes_referencia, guias_ia, guias_5310, imagens FROM base_processo_bucket "
                   "WHERE nu_ordem = ? ORDER BY mes_referencia DESC",
            "args": [self._turso_arg(str(nu_ordem))],
        }], self._turso_token_leitura)[0]
        linhas = self._turso_linhas(resultado)
        if not linhas:
            return None
        bucket = {"mes_referencia": linhas[0]["mes_referencia"], "guias_ia": [], "guias_5310": [], "imagens": []}
        for campo in ("guias_ia", "guias_5310", "imagens"):
            for linha in linhas:  # do mais recente pro mais antigo
                valor = json.loads(linha[campo] or "[]")
                if valor:
                    bucket[campo] = valor
                    break
        return bucket

    def importar_base_ia(
        self, registros: list, mes_referencia: str, lote: int = 500, ao_progredir=None, retomar: bool = False
    ) -> int:
        """Substitui os dados do `mes_referencia` informado no Turso
        (reimportação idempotente) e mantém só os 2 meses mais recentes.

        `registros`: lista de dicts com nu_ordem/nu_guia/cd_procedimento/
        ds_grupo/liberacao/mes_referencia já prontos para inserir.
        `ao_progredir(enviados, total)`: chamado a cada lote, opcional.
        `retomar`: retoma um import interrompido em vez de apagar e reinserir
        tudo -- ver docstring de _importar_por_mes_turso.
        """
        return self._importar_por_mes_turso(
            "base_ia_guias", registros, mes_referencia, TURSO_CAMPOS_BASE_IA,
            manter_meses=2, lote=lote, ao_progredir=ao_progredir, retomar=retomar,
        )

    def importar_base_imagem(
        self, registros: list, mes_referencia: str, lote: int = 500, ao_progredir=None, retomar: bool = False
    ) -> int:
        """Substitui os dados do `mes_referencia` informado no Turso
        (reimportação idempotente) e mantém só o mês mais recente -- essa é
        a maior tabela (era ~193MB, 91% do banco Supabase antes de migrar),
        então guarda só 1 mês em vez de 2 pra conter o espaço.

        `registros`: lista de dicts com nu_guia/cd_procedimento/dente_inicial/
        status_proced/tem_imagem/mes_referencia já prontos para inserir.
        `ao_progredir(enviados, total)`: chamado a cada lote, opcional.
        `retomar`: retoma um import interrompido em vez de apagar e reinserir
        tudo -- ver docstring de _importar_por_mes_turso.
        """
        # tem_imagem é bool em Python; Turso/SQLite guarda como INTEGER 0/1.
        registros = [{**r, "tem_imagem": 1 if r.get("tem_imagem") else 0} for r in registros]
        return self._importar_por_mes_turso(
            "base_imagem_procedimentos", registros, mes_referencia, TURSO_CAMPOS_BASE_IMAGEM,
            manter_meses=1, lote=lote, ao_progredir=ao_progredir, retomar=retomar,
        )

    def importar_5310(
        self, registros: list, mes_referencia: str, lote: int = 500, ao_progredir=None, retomar: bool = False
    ) -> int:
        """Substitui os dados do `mes_referencia` informado no Turso
        (reimportação idempotente) e mantém só os 2 meses mais recentes --
        mesmo padrão de importar_base_ia.

        `registros`: lista de dicts com nu_ordem/nu_guia/cd_procedimento/
        nomenclatura_procedimento/glosa/tipo_glosa/justificativa_glosa/
        mes_referencia já prontos (ver core.amostragem.preparar_registros_5310,
        que já filtra pra só glosas < 400 antes de chegar aqui -- essa função
        não filtra de novo, só grava o que vier em `registros`).
        `ao_progredir(enviados, total)`: chamado a cada lote, opcional.
        `retomar`: retoma um import interrompido em vez de apagar e reinserir
        tudo -- ver docstring de _importar_por_mes_turso.
        """
        return self._importar_por_mes_turso(
            "base_5310_glosas", registros, mes_referencia, TURSO_CAMPOS_5310,
            manter_meses=2, lote=lote, ao_progredir=ao_progredir, retomar=retomar,
        )

    def buscar_glosas_5310_por_processo(self, nu_ordem: str) -> list:
        """Glosas administrativas graves (REL5310, ex.: 046) registradas
        pra esse processo -- guias que nem aparecem na base IA (relatório
        da IA não traz guia já glosada), então é uma fonte extra de guias
        pra sinalizar na Amostragem, sem depender de especialidade nenhuma
        (a Amostragem agrupa essas guias por código de glosa, não por
        DS_GRUPO como o resto da tela).

        Prefere o bucket (ver buscar_guias_ia_por_processo); cai pro caminho
        antigo se o processo não tiver bucket nesse mês."""
        try:
            bucket = self.buscar_bucket_processo(nu_ordem)
        except TursoIndisponivelError:
            bucket = None
        if bucket and bucket["guias_5310"]:
            return bucket["guias_5310"]
        try:
            resultado = self._turso_pipeline([{
                "sql": "SELECT nu_guia, cd_procedimento, nomenclatura_procedimento, glosa, "
                       "tipo_glosa, justificativa_glosa "
                       "FROM base_5310_glosas WHERE nu_ordem = ?",
                "args": [self._turso_arg(str(nu_ordem))],
            }], self._turso_token_leitura)[0]
            return self._turso_linhas(resultado)
        except TursoIndisponivelError:
            # GAMBIARRA TEMPORÁRIA (ver docs/turso_bloqueado_2026-09-23.md):
            # mesma consulta em turso_fallback_base_5310_glosas no Supabase.
            # Apagar quando o Turso normalizar.
            ordem = str(nu_ordem).strip()
            url = (
                f"{self.supabase_url}/rest/v1/turso_fallback_base_5310_glosas"
                f"?nu_ordem=eq.{ordem}&select=nu_guia,cd_procedimento,nomenclatura_procedimento,"
                f"glosa,tipo_glosa,justificativa_glosa"
            )
            return self._get_fallback_turso(url)

    def buscar_imagem_por_guias(self, nu_guias: list) -> list:
        """Registros de imagem (guia, procedimento, dente, status, tem_imagem)
        para as guias informadas."""
        if not nu_guias:
            return []
        placeholders = ",".join("?" * len(nu_guias))
        resultado = self._turso_pipeline([{
            "sql": "SELECT nu_guia, cd_procedimento, dente_inicial, status_proced, tem_imagem "
                   f"FROM base_imagem_procedimentos WHERE nu_guia IN ({placeholders})",
            "args": [self._turso_arg(str(g)) for g in nu_guias],
        }], self._turso_token_leitura)[0]
        linhas = self._turso_linhas(resultado)
        for linha in linhas:
            linha["tem_imagem"] = bool(linha["tem_imagem"])
        return linhas

    # --- Procedimentos ignorados na Amostragem (persistente, por especialidade) ---
    def carregar_procs_ignorados(self) -> dict:
        """Retorna {especialidade: set(codigos)} com tudo que já foi salvo
        como 'não precisa analisar' em qualquer sessão anterior."""
        # order= pelo mesmo motivo de buscar_guias_vistas acima: sem
        # ordenacao explicita, paginacao em varias requisicoes nao garante
        # posicao estavel de linha entre paginas.
        url = f"{self.supabase_url}/rest/v1/amostragem_procs_ignorados?select=especialidade,cd_procedimento&order=especialidade"
        resultado = {}
        for item in self._get_paginado(url):
            resultado.setdefault(item["especialidade"], set()).add(item["cd_procedimento"])
        return resultado

    def salvar_procs_ignorados(self, pares: list) -> bool:
        """Insere pares (especialidade, cd_procedimento) como padrão a ignorar
        dali em diante. Pares já existentes são ignorados (idempotente)."""
        if not pares:
            return True
        url = f"{self.supabase_url}/rest/v1/amostragem_procs_ignorados?on_conflict=especialidade,cd_procedimento"
        headers_insert = {**self.headers, "Prefer": "resolution=ignore-duplicates,return=minimal"}
        data = [{"especialidade": esp, "cd_procedimento": cod} for esp, cod in pares]
        r = requests.post(url, headers=headers_insert, json=data)
        return r.ok

    # --- Cache de análises do 5302 (busca por processo, purgado todo dia 10) ---
    def salvar_analise_5302_cache(self, processo, prestador, mes_referencia, dados_glosas, meta, usuario_nome="") -> bool:
        """Upsert por (processo, hash do conteúdo) -- guarda a tabela de
        glosas já editada (Incluir no Relatório / Justificativa), não o
        texto final (regerado na hora ao reabrir). Reenviar o MESMO conteúdo
        pro mesmo processo não duplica (só atualiza updated_at); conteúdo
        diferente pro mesmo processo vira uma versão nova, mantendo as duas
        (a busca mostra as opções pra escolher). Purgado automaticamente
        todo dia 10 via pg_cron (job 'purga_analises_5302_cache' no
        Supabase). Não afeta o histórico de glosas permanente
        (historico_glosas_prestador), que é outra tabela."""
        dados_hash = hashlib.md5(
            json.dumps(dados_glosas, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        url = f"{self.supabase_url}/rest/v1/analises_5302_cache?on_conflict=processo,dados_hash"
        headers_upsert = {**self.headers, "Prefer": "resolution=merge-duplicates,return=minimal"}
        data = {
            "processo": str(processo),
            "prestador": prestador or "",
            "mes_referencia": mes_referencia or "",
            "dados_glosas": dados_glosas,
            "dados_hash": dados_hash,
            "meta": meta,
            "atualizado_por": usuario_nome or "",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        r = requests.post(url, headers=headers_upsert, json=data)
        return r.ok

    def buscar_analises_5302_cache(self, processo):
        """Retorna todas as versões salvas pra esse processo (pode ser mais
        de uma, se o conteúdo divergiu entre envios), mais recente primeiro."""
        url = (
            f"{self.supabase_url}/rest/v1/analises_5302_cache"
            f"?processo=eq.{processo}&select=*&order=updated_at.desc"
        )
        return self._get_paginado(url)

    # --- Histórico de glosas por prestador (risco/desvio na Amostragem) ---
    def salvar_historico_glosas(self, registros: list, lote: int = 500) -> int:
        """Insere ocorrências de glosa no histórico por prestador --
        idempotente via UNIQUE(guia, procedimento, glosa, subglosa):
        reprocessar o mesmo 5302/5310 não duplica. Usa merge-duplicates (não
        ignore): o registro em si nunca muda de identidade (a chave é o
        evento real), mas campos como justificativa/descricao_procedimento
        podem ser preenchidos/corrigidos depois -- reprocessar deve
        atualizar essas colunas, não travar no primeiro valor salvo.

        `registros`: lista de dicts com processo/prestador/mes_referencia/
        procedimento/glosa/subglosa/justificativa/descricao_procedimento/
        guia/origem já prontos. Retorna quantos registros foram enviados."""
        if not registros:
            return 0
        url = (
            f"{self.supabase_url}/rest/v1/historico_glosas_prestador"
            "?on_conflict=guia,procedimento,glosa,subglosa"
        )
        headers_insert = {**self.headers, "Prefer": "resolution=merge-duplicates,return=minimal"}
        total = 0
        for i in range(0, len(registros), lote):
            pedaco = registros[i:i + lote]
            r = requests.post(url, headers=headers_insert, json=pedaco)
            if not r.ok:
                raise RuntimeError(f"Falha ao salvar histórico de glosas: HTTP {r.status_code} — {r.text[:500]}")
            total += len(pedaco)
        return total

    def salvar_historico_procedimentos(self, registros: list, lote: int = 1000) -> int:
        """Guarda o QT_PROCEDIMENTO de cada processo por prestador -- é o
        denominador usado em obter_risco_prestador (glosas / total de
        procedimentos). Upsert por `processo` (merge-duplicates, não
        ignore): ao contrário da glosa, aqui queremos sempre o valor mais
        recente se o mesmo processo aparecer de novo num REL5201 futuro,
        não o primeiro visto. Chamado silenciosamente a cada importação do
        REL5201 (ver views/1_Configuracoes.py)."""
        if not registros:
            return 0
        url = (
            f"{self.supabase_url}/rest/v1/historico_procedimentos_prestador"
            "?on_conflict=processo"
        )
        headers_upsert = {**self.headers, "Prefer": "resolution=merge-duplicates,return=minimal"}
        total = 0
        for i in range(0, len(registros), lote):
            pedaco = registros[i:i + lote]
            r = requests.post(url, headers=headers_upsert, json=pedaco)
            if not r.ok:
                raise RuntimeError(f"Falha ao salvar histórico de procedimentos: HTTP {r.status_code} — {r.text[:500]}")
            total += len(pedaco)
        return total

    def obter_risco_prestador(self, prestador: str) -> dict:
        """Estatística de risco do prestador pro card da Amostragem (Fase 2):
        quantas glosas ele já teve no histórico, em quantos processos, e a
        média de glosas por processo -- métrica principal, porque "% dos
        procedimentos" dilui demais em prestadores de alto volume (ver
        discussão que levou a essa mudança). O %% continua disponível como
        dado secundário. Campos ficam None quando não há base de
        procedimentos pra calcular (prestador sem nenhum REL5201 importado
        ainda com essa captura)."""
        prestador = (prestador or "").strip()
        if not prestador:
            return {
                "total_glosas": 0, "total_procedimentos": 0, "total_processos": 0,
                "pct_glosa": None, "media_glosas_por_processo": None,
            }

        headers_count = {**self.headers, "Prefer": "count=exact"}

        url_glosas = f"{self.supabase_url}/rest/v1/historico_glosas_prestador"
        params_glosas = {"prestador": f"eq.{prestador}", "select": "id", "limit": "1"}
        # nao-paginado: contagem via Content-Range (limit=1, nao le corpo)
        r_glosas = requests.get(url_glosas, headers=headers_count, params=params_glosas)
        total_glosas = self._extrair_content_range(r_glosas)

        url_proc = f"{self.supabase_url}/rest/v1/historico_procedimentos_prestador"
        params_proc_count = {"prestador": f"eq.{prestador}", "select": "id", "limit": "1"}
        # nao-paginado: contagem via Content-Range (limit=1, nao le corpo)
        r_proc_count = requests.get(url_proc, headers=headers_count, params=params_proc_count)
        total_processos = self._extrair_content_range(r_proc_count)

        # Paginado: um prestador de alto volume pode ter mais de 1000
        # processos no histórico (a tabela toda tem milhares de linhas) --
        # sem paginar, a soma vinha subestimada e inflava o % de glosa.
        params_proc_soma = {"prestador": f"eq.{prestador}", "select": "qt_procedimento"}
        linhas_proc_soma = self._get_paginado(url_proc, params=params_proc_soma)
        total_procedimentos = sum(row.get("qt_procedimento") or 0 for row in linhas_proc_soma)

        pct_glosa = round(total_glosas / total_procedimentos * 100, 1) if total_procedimentos > 0 else None
        media_glosas_por_processo = round(total_glosas / total_processos, 1) if total_processos > 0 else None
        return {
            "total_glosas": total_glosas,
            "total_procedimentos": total_procedimentos,
            "total_processos": total_processos,
            "pct_glosa": pct_glosa,
            "media_glosas_por_processo": media_glosas_por_processo,
        }

    def _extrair_content_range(self, response) -> int:
        """Lê o total exato de um GET com `Prefer: count=exact` no header
        Content-Range (ex: '0-0/153') -- evita baixar as linhas só pra
        contar."""
        if not response.ok:
            return 0
        content_range = response.headers.get("Content-Range", "")
        if "/" not in content_range:
            return 0
        try:
            return int(content_range.split("/")[-1])
        except ValueError:
            return 0

    def obter_detalhe_glosas_prestador(self, prestador: str, limite: int = 8) -> dict:
        """Rankings das glosas mais frequentes desse prestador no histórico --
        por (código + justificativa) e por procedimento -- pro expander de
        detalhe no card da Amostragem. Uma única busca, duas agregações
        client-side (volume por prestador é pequeno o bastante pra isso ser
        mais simples que duas queries)."""
        prestador = (prestador or "").strip()
        if not prestador:
            return {"por_glosa": [], "por_procedimento": [], "por_mes": []}
        url = f"{self.supabase_url}/rest/v1/historico_glosas_prestador"
        params = {
            "prestador": f"eq.{prestador}",
            "select": "glosa,justificativa,procedimento,descricao_procedimento,mes_referencia",
        }
        # Paginado: um prestador de alto volume pode passar de 1000
        # ocorrências no histórico (a tabela toda tem 77 mil+ linhas).
        linhas = self._get_paginado(url, params=params)

        contagem_glosa = {}
        contagem_procedimento = {}
        contagem_proc_glosa = {}
        descricao_por_procedimento = {}
        contagem_mes = {}
        for linha in linhas:
            glosa_val = linha.get("glosa") or "—"
            justificativa_val = linha.get("justificativa") or "—"
            cod_proc = linha.get("procedimento") or "—"

            chave_glosa = (glosa_val, justificativa_val)
            contagem_glosa[chave_glosa] = contagem_glosa.get(chave_glosa, 0) + 1
            contagem_procedimento[cod_proc] = contagem_procedimento.get(cod_proc, 0) + 1
            if linha.get("descricao_procedimento"):
                descricao_por_procedimento[cod_proc] = linha["descricao_procedimento"]
            mes = linha.get("mes_referencia") or "—"
            contagem_mes[mes] = contagem_mes.get(mes, 0) + 1

            chave_proc_glosa = (cod_proc, glosa_val, justificativa_val)
            contagem_proc_glosa[chave_proc_glosa] = contagem_proc_glosa.get(chave_proc_glosa, 0) + 1

        ranking_glosa = sorted(contagem_glosa.items(), key=lambda item: item[1], reverse=True)[:limite]
        ranking_procedimento = sorted(contagem_procedimento.items(), key=lambda item: item[1], reverse=True)[:limite]
        # Por procedimento+glosa é o cruzamento das duas listas acima (qual
        # glosa pegou cada procedimento) -- ordena por procedimento (agrupa
        # visualmente) e, dentro dele, pela glosa mais frequente primeiro.
        # Sem limite pelo `limite` padrão (8): cortaria pares de procedimentos
        # menos frequentes que ainda merecem aparecer agrupados com o resto.
        ranking_proc_glosa = sorted(
            contagem_proc_glosa.items(),
            key=lambda item: (item[0][0], -item[1]),
        )
        # Por mês é linha do tempo, não ranking -- ordena cronologicamente,
        # não por quantidade.
        serie_mes = sorted(contagem_mes.items(), key=lambda item: item[0])

        return {
            "por_glosa": [
                {"glosa": glosa, "justificativa": justificativa, "quantidade": qtd}
                for (glosa, justificativa), qtd in ranking_glosa
            ],
            "por_procedimento": [
                {
                    "procedimento": cod,
                    "descricao": descricao_por_procedimento.get(cod, ""),
                    "quantidade": qtd,
                }
                for cod, qtd in ranking_procedimento
            ],
            "por_procedimento_glosa": [
                {
                    "procedimento": cod,
                    "descricao": descricao_por_procedimento.get(cod, ""),
                    "glosa": glosa,
                    "justificativa": justificativa,
                    "quantidade": qtd,
                }
                for (cod, glosa, justificativa), qtd in ranking_proc_glosa
            ],
            "por_mes": [{"mes_referencia": mes, "quantidade": qtd} for mes, qtd in serie_mes],
        }

    def remover_procs_ignorados(self, pares: list) -> bool:
        """Remove pares (especialidade, cd_procedimento) da lista salva —
        volta a considerar o procedimento na análise por padrão."""
        ok = True
        for esp, cod in pares:
            url = (
                f"{self.supabase_url}/rest/v1/amostragem_procs_ignorados"
                f"?especialidade=eq.{esp}&cd_procedimento=eq.{cod}"
            )
            r = requests.delete(url, headers=self.headers)
            ok = ok and r.ok
        return ok

    # --- Regras de amostragem por especialidade (configurável por Admin/Gestor) ---
    def carregar_regras_amostragem(self) -> list:
        """Todas as linhas de amostragem_regras_amostra, ordenadas por
        'ordem'. Usado tanto pela tela de Configurações (edição) quanto pelo
        loader com fallback em core/amostragem.py (que ignora linhas com
        ativo=false)."""
        url = f"{self.supabase_url}/rest/v1/amostragem_regras_amostra?select=*&order=ordem"
        return self._get_paginado(url)

    def upsert_regra_amostragem(self, especialidade, tipo, pct, minimo_procs,
                                 minimo_amostra, ordem, ativo, atuante_role, atuante_nome="",
                                 procs_prioridade_normal=None, limiar_guias_prioritarias=5,
                                 pct_amostra_prioritaria=0.5) -> bool:
        """Cria ou atualiza a regra de uma especialidade. Só Admin/Gestor —
        checado aqui além de na tela, porque grava direto via API pública.

        `procs_prioridade_normal`/`limiar_guias_prioritarias`/
        `pct_amostra_prioritaria`: só têm efeito em regras "percentual" (ver
        marcar_amostra em core/amostragem.py) -- guia com procedimento fora
        dessa lista entra garantida na amostra; acima do limiar de guias
        assim, a amostra vira uma composição ponderada por
        pct_amostra_prioritaria em vez de "todas entram"."""
        if atuante_role not in ("Admin", "Gestor"):
            return False
        url = f"{self.supabase_url}/rest/v1/amostragem_regras_amostra?on_conflict=especialidade"
        headers_upsert = {**self.headers, "Prefer": "resolution=merge-duplicates,return=minimal"}
        data = {
            "especialidade": especialidade.strip().upper(),
            "tipo": tipo,
            "pct": pct,
            "minimo_procs": minimo_procs,
            "minimo_amostra": minimo_amostra,
            "ordem": ordem,
            "ativo": ativo,
            "atualizado_em": datetime.now(timezone.utc).isoformat(),
            "atualizado_por": atuante_nome,
            "procs_prioridade_normal": procs_prioridade_normal,
            "limiar_guias_prioritarias": limiar_guias_prioritarias,
            "pct_amostra_prioritaria": pct_amostra_prioritaria,
        }
        r = requests.post(url, headers=headers_upsert, json=data)
        return r.ok

    def excluir_regra_amostragem(self, especialidade, atuante_role) -> bool:
        """Remove a regra por completo (a especialidade volta a ser tratada
        como não-crítica/sem regra, exatamente como se nunca tivesse sido
        configurada)."""
        if atuante_role not in ("Admin", "Gestor"):
            return False
        url = f"{self.supabase_url}/rest/v1/amostragem_regras_amostra?especialidade=eq.{especialidade}"
        r = requests.delete(url, headers=self.headers)
        return r.ok

    # --- Snapshot da "Sugestão de amostra" (controle de gestão) ---
    def buscar_snapshots_sugestao_amostra(self, processo) -> dict:
        """{especialidade: {"guias": set(NU_GUIA), "tamanho_sugerido": int,
        "criado_em": str}} com o snapshot IMUTÁVEL de cada especialidade
        desse processo -- registrado na primeira vez que a 'Sugestão de
        amostra' foi calculada, nunca sobrescrito depois (ver
        salvar_snapshot_sugestao_amostra). Uma consulta só pra todas as
        especialidades do processo, em vez de uma por especialidade."""
        url = (
            f"{self.supabase_url}/rest/v1/amostragem_sugestao_snapshot"
            f"?processo=eq.{processo}&select=especialidade,guias,tamanho_sugerido,criado_em"
        )
        resultado = {}
        for item in self._get_paginado(url):
            resultado[item["especialidade"]] = {
                "guias": {g.strip() for g in item["guias"].split(",") if g.strip()},
                "tamanho_sugerido": item["tamanho_sugerido"],
                "criado_em": item["criado_em"],
            }
        return resultado

    def salvar_snapshot_sugestao_amostra(self, processo, especialidade, guias: list) -> bool:
        """Grava a 'Sugestão de amostra' atual como o snapshot oficial dessa
        especialidade nesse processo -- só se ainda não existir um (ignore-
        duplicates via UNIQUE(processo, especialidade)): a primeira vez que
        a sugestão é calculada é o registro que fica valendo pra sempre,
        mesmo que a config de regras ou a base IA mudem depois."""
        if not guias:
            return True
        url = f"{self.supabase_url}/rest/v1/amostragem_sugestao_snapshot?on_conflict=processo,especialidade"
        headers_insert = {**self.headers, "Prefer": "resolution=ignore-duplicates,return=minimal"}
        data = {
            "processo": str(processo),
            "especialidade": especialidade,
            "guias": ",".join(str(g) for g in guias),
            "tamanho_sugerido": len(guias),
        }
        r = requests.post(url, headers=headers_insert, json=data)
        return r.ok

    # --- Procedimento crítico (tabela_procedimentos.critico) ---
    def buscar_procedimentos(self, busca: str = "", limit: int = 50) -> list:
        """Pesquisa em tabela_procedimentos por código ou descrição (usado
        na tela de Configurações pra marcar/desmarcar 'crítico')."""
        url = f"{self.supabase_url}/rest/v1/tabela_procedimentos?select=codigo_tuss,descricao,critico&order=codigo_tuss&limit={limit}"
        if busca:
            busca_escapada = busca.strip().replace(",", "")
            url += f"&or=(codigo_tuss.ilike.*{busca_escapada}*,descricao.ilike.*{busca_escapada}*)"
        # nao-paginado: limit= explicito (paginacao de busca da UI)
        r = requests.get(url, headers=self.headers)
        return r.json() if r.ok else []

    def listar_procedimentos_criticos(self) -> list:
        """Todos os procedimentos hoje marcados como críticos (sem filtro de
        busca) -- usado pra mostrar a lista atual na tela de Configurações,
        que antes só aparecia se o usuário buscasse pelo código exato."""
        url = f"{self.supabase_url}/rest/v1/tabela_procedimentos?select=codigo_tuss,descricao,critico&critico=eq.true&order=codigo_tuss"
        return self._get_paginado(url)

    def atualizar_procedimento_critico(self, codigo_tuss: str, critico: bool) -> bool:
        url = f"{self.supabase_url}/rest/v1/tabela_procedimentos?codigo_tuss=eq.{codigo_tuss}"
        r = requests.patch(url, headers=self.headers, json={"critico": critico})
        return r.ok

    def carregar_dicionario_glosas(self) -> dict:
        """Carrega o dicionário de correção de textos de glosas do Supabase"""
        url = f"{self.supabase_url}/rest/v1/glosas_dicionario?select=texto_original,texto_corrigido"
        return {item["texto_original"].lower().strip(): item["texto_corrigido"] for item in self._get_paginado(url)}

    # --- Modelo do relatório de auditoria ---
    def salvar_modelo_relatorio(self, dados: bytes, usuario: str) -> bool:
        """Grava (ou substitui) o .pptx modelo, cifrado -- ver migrations/relatorio_modelo.sql."""
        url = f"{self.supabase_url}/rest/v1/relatorio_modelo?on_conflict=id"
        headers = {**self.headers, "Prefer": "resolution=merge-duplicates,return=minimal"}
        linha = {
            "id": 1,
            "payload_cifrado": self.criptografar(base64.b64encode(dados).decode("ascii")),
            "importado_por": usuario or "",
            "importado_em": datetime.now(timezone.utc).isoformat(),
        }
        return requests.post(url, headers=headers, json=linha).ok

    def carregar_modelo_relatorio(self):
        """Bytes do .pptx modelo, ou None se ainda não foi enviado. Chave errada ou dado adulterado
        levantam exceção (não viram um arquivo quebrado)."""
        url = f"{self.supabase_url}/rest/v1/relatorio_modelo?select=payload_cifrado&id=eq.1"
        linhas = self._get_paginado(url)
        if not linhas:
            return None
        return base64.b64decode(self.fernet.decrypt(linhas[0]["payload_cifrado"].encode("utf-8")))

    # --- Rascunho do relatório de auditoria (ver migrations/relatorio_rascunho.sql) ---
    # Tabelas sem policy pra anon: tudo pelo service_role, sempre filtrado pelo usuário logado.
    def _rascunho_url(self, tabela: str, usuario: str) -> str:
        if not usuario:
            raise ValueError("rascunho sem usuário")
        return f"{self.supabase_url}/rest/v1/{tabela}?usuario_id=eq.{quote(usuario, safe='')}"

    def _rascunho_gravar(self, tabela: str, conflito: str, linha: dict):
        url = f"{self.supabase_url}/rest/v1/{tabela}?on_conflict={conflito}"
        headers = {**self._admin_headers(), "Prefer": "resolution=merge-duplicates,return=minimal"}
        resposta = requests.post(url, headers=headers, json=linha, timeout=60)
        if not resposta.ok:
            raise SupabaseHTTPError(f"Falha ao salvar o rascunho: HTTP {resposta.status_code}", resposta.status_code)

    def _rascunho_apagar(self, url: str):
        resposta = requests.delete(url, headers=self._admin_headers(), timeout=60)
        if not resposta.ok:
            raise SupabaseHTTPError(f"Falha ao apagar o rascunho: HTTP {resposta.status_code}", resposta.status_code)

    def salvar_rascunho_relatorio(self, usuario: str, texto: str):
        self._rascunho_gravar("relatorio_rascunho", "usuario_id", {
            "usuario_id": usuario, "payload_cifrado": self.criptografar(texto),
            "atualizado_em": datetime.now(timezone.utc).isoformat(),
        })

    def salvar_imagem_rascunho(self, usuario: str, imagem_id: str, dados: bytes):
        """O rascunho do usuário precisa existir antes (chave estrangeira)."""
        self._rascunho_gravar("relatorio_rascunho_imagem", "usuario_id,imagem_id", {
            "usuario_id": usuario, "imagem_id": imagem_id,
            "payload_cifrado": self.criptografar(base64.b64encode(dados).decode("ascii")),
        })

    def carregar_rascunho_relatorio(self, usuario: str):
        """(texto, atualizado_em) ou None."""
        url = self._rascunho_url("relatorio_rascunho", usuario) + "&select=payload_cifrado,atualizado_em"
        linhas = self._get_paginado(url, headers=self._admin_headers())
        if not linhas:
            return None
        texto = self.fernet.decrypt(linhas[0]["payload_cifrado"].encode("utf-8")).decode("utf-8")
        return texto, linhas[0]["atualizado_em"]

    def listar_ids_imagens_rascunho(self, usuario: str) -> list:
        """Só os ids, sem o conteúdo (barato)."""
        url = self._rascunho_url("relatorio_rascunho_imagem", usuario)
        linhas = self._get_paginado(url + "&select=imagem_id&order=imagem_id", headers=self._admin_headers())
        return [linha["imagem_id"] for linha in linhas]

    def carregar_imagens_rascunho(self, usuario: str, ids: list = None) -> dict:
        """{id: bytes}. Passe `ids` para baixar só essas (ver services/relatorio_auditoria/cache_imagens.py)."""
        url = self._rascunho_url("relatorio_rascunho_imagem", usuario)
        if ids is not None:
            if not ids:
                return {}
            url += "&imagem_id=in.(" + ",".join(quote(i, safe="") for i in ids) + ")"
        linhas = self._get_paginado(url + "&select=imagem_id,payload_cifrado&order=imagem_id",
                                    headers=self._admin_headers())
        return {
            linha["imagem_id"]: base64.b64decode(self.fernet.decrypt(linha["payload_cifrado"].encode("utf-8")))
            for linha in linhas
        }

    def apagar_imagem_rascunho(self, usuario: str, imagem_id: str):
        url = self._rascunho_url("relatorio_rascunho_imagem", usuario)
        self._rascunho_apagar(f"{url}&imagem_id=eq.{quote(imagem_id, safe='')}")

    def apagar_rascunho_relatorio(self, usuario: str):
        """As imagens vão junto (on delete cascade)."""
        self._rascunho_apagar(self._rascunho_url("relatorio_rascunho", usuario))

    # --- Segurança e Hashing ---
    def criptografar(self, texto: str) -> str:
        if not texto: return ""
        return self.fernet.encrypt(texto.encode('utf-8')).decode('utf-8')

    def descriptografar(self, texto_cifrado: str) -> str:
        if not texto_cifrado: return ""
        try:
            return self.fernet.decrypt(texto_cifrado.encode('utf-8')).decode('utf-8')
        except Exception:
            return "[ERRO: DADO CORROMPIDO OU CHAVE INVÁLIDA]"
            
    _SHA256_SALT_LEGADO = "SIA_SALT_V5_A7B2!"

    def _hash_sha256_legado(self, senha: str) -> str:
        """Hash antigo (sha256 + salt estatico). Mantido APENAS para validar
        senhas de usuarios que ainda nao foram remigrados. Nao usar para novos
        cadastros nem para escrever no banco."""
        return hashlib.sha256((senha + self._SHA256_SALT_LEGADO).encode('utf-8')).hexdigest()

    def _hash_senha(self, senha: str) -> str:
        """Gera hash bcrypt para uso atual (novos cadastros / reset / troca)."""
        return bcrypt.hashpw(senha.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')

    def _verificar_senha(self, senha_plain: str, senha_hash: str, algo: str) -> bool:
        """Valida senha respeitando o algoritmo com que ela foi gravada."""
        if algo == "bcrypt":
            try:
                return bcrypt.checkpw(senha_plain.encode('utf-8'), senha_hash.encode('utf-8'))
            except Exception:
                return False
        # Fallback: sha256 legado
        return self._hash_sha256_legado(senha_plain) == senha_hash

    # --- Autenticação e Usuários (SISTEMA DE LOGIN SIGO) ---
    def buscar_usuario_por_sigo(self, usuario_sigo):
        """Usado pelo fluxo 'Esqueci a senha' pra enriquecer o aviso com o
        nome completo, se o usuário existir. Não expõe senha/hash."""
        url = f"{self.supabase_url}/rest/v1/usuarios?usuario_sigo=eq.{usuario_sigo}&select=id,nome_completo,equipe,status"
        usuarios = self._get_paginado(url)
        return usuarios[0] if usuarios else None

    def criar_usuario(self, usuario_sigo, nome_completo, senha, equipe):
        url = f"{self.supabase_url}/rest/v1/usuarios"
        
        # Define o role_interno inicial baseado na equipe, mas tudo nasce 'Pendente'.
        # "Admin" não é uma opção de auto-cadastro: só um Admin existente pode
        # promover alguém na aba "Aprovação de Equipe".
        role_map = {
            "Contas": "Contas",
            "Auditoria": "Auditor",
            "CISO": "CISO",
            "Gestor": "Gestor",
        }
        
        data = {
            "usuario_sigo": usuario_sigo,
            "nome_completo": nome_completo,
            "senha_hash": self._hash_senha(senha),
            "senha_algo": "bcrypt",
            "equipe": equipe,
            "role_interno": role_map.get(equipe, "Contas"),
            "status": "Pendente"
        }
        
        headers_com_retorno = {**self.headers, "Prefer": "return=representation"}
        response = requests.post(url, headers=headers_com_retorno, json=data)
        if response.status_code not in [200, 201]:
            return False

        try:
            novo_id = response.json()[0]["id"]
            self.marcar_todos_alinhamentos_lidos(novo_id)
        except (IndexError, KeyError):
            pass
        return True

    def marcar_todos_alinhamentos_lidos(self, usuario_id):
        """Marca todo o histórico de alinhamentos existente como lido (e toda
        inativação existente como ciente) para um usuário recém-criado, para
        que só alinhamentos publicados ou inativados após este momento gerem
        popup obrigatório — o histórico já é conhecimento geral da equipe."""
        existentes = self.carregar_alinhamentos()
        if not existentes:
            return True

        url = f"{self.supabase_url}/rest/v1/alinhamentos_lidos"
        headers_upsert = self.headers.copy()
        headers_upsert["Prefer"] = "resolution=ignore-duplicates"
        data = [{"alinhamento_id": a["id"], "usuario_id": usuario_id} for a in existentes]
        response = requests.post(url, headers=headers_upsert, json=data)
        ok = response.status_code in [200, 201]

        inativos_com_motivo = [a for a in existentes if not a.get("ativo", True) and a.get("justificativa_inativacao")]
        if inativos_com_motivo:
            url_inat = f"{self.supabase_url}/rest/v1/alinhamentos_inativacoes_lidas"
            data_inat = [{"alinhamento_id": a["id"], "usuario_id": usuario_id} for a in inativos_com_motivo]
            response_inat = requests.post(url_inat, headers=headers_upsert, json=data_inat)
            ok = ok and response_inat.status_code in [200, 201]

        return ok

    def autenticar_usuario(self, usuario_sigo, senha):
        url = f"{self.supabase_url}/rest/v1/usuarios?usuario_sigo=eq.{usuario_sigo}&select=*"
        usuarios = self._get_paginado(url)
        if not usuarios:
            return None
        user = usuarios[0]

        algo = user.get("senha_algo") or "sha256_v5"
        if not self._verificar_senha(senha, user["senha_hash"], algo):
            return None

        # Rehash-on-login: se a senha do usuario ainda esta com o hash antigo,
        # regravamos com bcrypt agora (transparente). A senha em texto claro so
        # existe aqui neste request, ja validada.
        if algo != "bcrypt":
            try:
                novo_hash = self._hash_senha(senha)
                patch_url = f"{self.supabase_url}/rest/v1/usuarios?id=eq.{user['id']}"
                requests.patch(
                    patch_url,
                    headers=self.headers,
                    json={"senha_hash": novo_hash, "senha_algo": "bcrypt"},
                )
                user["senha_hash"] = novo_hash
                user["senha_algo"] = "bcrypt"
            except Exception:
                # Se o rehash falhar, o login prossegue normalmente com o hash
                # antigo — apenas nao migramos desta vez.
                pass

        return user

    def listar_usuarios(self):
        # select= restrito (sem senha_hash/senha_algo) -- nenhum dos 3
        # chamadores (Configuracoes.py, Alinhamentos.py) usa esses campos,
        # e nao ha motivo pra fazer o hash de senha de todo mundo trafegar
        # ate uma tela que so mostra nome/status/equipe (achado na auditoria
        # de egress de 2026-09-23, ver docs/turso_bloqueado_2026-09-23.md).
        campos = "id,nome_completo,usuario_sigo,equipe,role_interno,status,created_at"
        return self._get_paginado(f"{self.supabase_url}/rest/v1/usuarios?select={campos}")
        
    def atualizar_usuario_admin(self, usuario_id, status, role_interno, equipe):
        url = f"{self.supabase_url}/rest/v1/usuarios?id=eq.{usuario_id}"
        data = {
            "status": status,
            "role_interno": role_interno,
            "equipe": equipe
        }
        response = requests.patch(url, headers=self.headers, json=data)
        return response.status_code in [200, 204]

    def excluir_usuario(self, usuario_id, atuante_role):
        if str(atuante_role) != "Admin":
            return False
        url = f"{self.supabase_url}/rest/v1/usuarios?id=eq.{usuario_id}"
        response = requests.delete(url, headers=self._admin_headers())
        return response.status_code in [200, 204]

    def resetar_senha(self, usuario_alvo_id, nova_senha_temp, atuante_role):
        """Reseta a senha de OUTRO usuário. Só permitido para Admin.
        Grava a flag `senha_temporaria = true` para forçar troca no proximo login.
        Usa service_role para escrever ignorando RLS."""
        if str(atuante_role) != "Admin":
            return False
        url = f"{self.supabase_url}/rest/v1/usuarios?id=eq.{usuario_alvo_id}"
        data = {
            "senha_hash": self._hash_senha(nova_senha_temp),
            "senha_algo": "bcrypt",
            "senha_temporaria": True,
        }
        response = requests.patch(url, headers=self._admin_headers(), json=data)
        return response.status_code in [200, 204]

    # --- Links Padrão (institucionais, exibidos na Home) ---
    _ROLES_QUE_GERENCIAM_LINKS = {"Admin", "Gestor"}
    # Gestor e Admin sempre veem todos os links, independente de
    # niveis_visiveis — mesma convenção de "acesso total" já usada em
    # core/settings.py::tem_acesso_modulo para o Admin.
    _ROLES_QUE_VEEM_TUDO = {"Admin", "Gestor"}

    def listar_links_padrao(self, incluir_inativos: bool = False, role: str = None):
        base = f"{self.supabase_url}/rest/v1/links_padrao?select=*&order=categoria.asc,ordem.asc"
        if not incluir_inativos:
            base += "&ativo=eq.true"
        if role and role not in self._ROLES_QUE_VEEM_TUDO:
            base += f"&niveis_visiveis=cs.{{{role}}}"
        return self._get_paginado(base)

    def inserir_link_padrao(self, titulo, url, categoria, ordem, atuante_role, niveis_visiveis=None):
        if str(atuante_role) not in self._ROLES_QUE_GERENCIAM_LINKS:
            return False
        endpoint = f"{self.supabase_url}/rest/v1/links_padrao"
        data = {
            "titulo": titulo,
            "url": url,
            "categoria": categoria or "Geral",
            "ordem": int(ordem or 100),
            "niveis_visiveis": niveis_visiveis or ["Contas", "Auditor", "CISO"],
        }
        r = requests.post(endpoint, headers=self._admin_headers(), json=data)
        return r.status_code in (200, 201)

    def atualizar_link_padrao(self, link_id, titulo, url, categoria, ordem, ativo, atuante_role, niveis_visiveis=None):
        if str(atuante_role) not in self._ROLES_QUE_GERENCIAM_LINKS:
            return False
        endpoint = f"{self.supabase_url}/rest/v1/links_padrao?id=eq.{link_id}"
        data = {
            "titulo": titulo,
            "url": url,
            "categoria": categoria or "Geral",
            "ordem": int(ordem or 100),
            "ativo": bool(ativo),
            "niveis_visiveis": niveis_visiveis or ["Contas", "Auditor", "CISO"],
        }
        r = requests.patch(endpoint, headers=self._admin_headers(), json=data)
        return r.status_code in (200, 204)

    def deletar_link_padrao(self, link_id, atuante_role):
        if str(atuante_role) not in self._ROLES_QUE_GERENCIAM_LINKS:
            return False
        endpoint = f"{self.supabase_url}/rest/v1/links_padrao?id=eq.{link_id}"
        r = requests.delete(endpoint, headers=self._admin_headers())
        return r.status_code in (200, 204)

    def trocar_senha_propria(self, usuario_id, nova_senha):
        """Usuário troca a própria senha. Zera a flag `senha_temporaria`."""
        url = f"{self.supabase_url}/rest/v1/usuarios?id=eq.{usuario_id}"
        data = {
            "senha_hash": self._hash_senha(nova_senha),
            "senha_algo": "bcrypt",
            "senha_temporaria": False,
        }
        response = requests.patch(url, headers=self.headers, json=data)
        return response.status_code in [200, 204]

    # --- Operações de Banco (Tabela Procedimentos) ---
    def inserir_procedimento(self, codigo_tuss, descricao, valor_unitario):
        url = f"{self.supabase_url}/rest/v1/tabela_procedimentos"
        data = {
            "codigo_tuss": codigo_tuss,
            "descricao": descricao,
            "valor_unitario": valor_unitario
        }
        response = requests.post(url, headers=self.headers, json=data)
        return response.status_code in [200, 201]

    # --- Operações de Banco (Textos dos Prestadores) ---
    def carregar_textos_prestador(self):
        return self._get_paginado(f"{self.supabase_url}/rest/v1/textos_prestadores?select=*")
        
    def _dados_texto_prestador(self, titulo, glosas_relacionadas, texto, updated_by,
                               sub_glosas_relacionadas, procedimentos_relacionados,
                               desvio_curto, orientacao_curta) -> dict:
        data = {
            "titulo": titulo,
            "glosas_relacionadas": glosas_relacionadas,
            "texto": texto,
            "updated_by": updated_by,
            "sub_glosas_relacionadas": sub_glosas_relacionadas,
            "procedimentos_relacionados": procedimentos_relacionados
        }
        # versão curta (mensagem com várias glosas): só vai quando informada, pra não apagar nada
        if desvio_curto is not None:
            data["desvio_curto"] = desvio_curto
        if orientacao_curta is not None:
            data["orientacao_curta"] = orientacao_curta
        return data

    def inserir_texto_prestador(self, titulo, glosas_relacionadas, texto, updated_by, sub_glosas_relacionadas="", procedimentos_relacionados="", desvio_curto=None, orientacao_curta=None):
        url = f"{self.supabase_url}/rest/v1/textos_prestadores"
        data = self._dados_texto_prestador(titulo, glosas_relacionadas, texto, updated_by, sub_glosas_relacionadas,
                                           procedimentos_relacionados, desvio_curto, orientacao_curta)
        response = requests.post(url, headers=self.headers, json=data)
        return response.status_code in [200, 201]

    def atualizar_texto_prestador(self, msg_id, titulo, glosas_relacionadas, texto, updated_by, sub_glosas_relacionadas="", procedimentos_relacionados="", desvio_curto=None, orientacao_curta=None):
        url = f"{self.supabase_url}/rest/v1/textos_prestadores?id=eq.{msg_id}"
        data = self._dados_texto_prestador(titulo, glosas_relacionadas, texto, updated_by, sub_glosas_relacionadas,
                                           procedimentos_relacionados, desvio_curto, orientacao_curta)
        response = requests.patch(url, headers=self.headers, json=data)
        return response.status_code in [200, 204]

    def deletar_texto_prestador(self, msg_id):
        url = f"{self.supabase_url}/rest/v1/textos_prestadores?id=eq.{msg_id}"
        response = requests.delete(url, headers=self.headers)
        return response.status_code in [200, 204]

    # --- Operações de Banco (Glosas Customizadas / Overrides) ---
    def carregar_glosas_customizadas(self):
        return self._get_paginado(f"{self.supabase_url}/rest/v1/glosas_customizadas?select=*")
        
    def upsert_glosa_customizada(self, codigo_glosa, descricao, is_critica, tipo, updated_by):
        url = f"{self.supabase_url}/rest/v1/glosas_customizadas"
        
        # O cabeçalho 'Prefer': 'resolution=merge-duplicates' faz o POST agir como UPSERT no Supabase se houver PK conflict
        headers_upsert = self.headers.copy()
        headers_upsert["Prefer"] = "resolution=merge-duplicates"
        
        data = {
            "codigo_glosa": str(codigo_glosa).strip(),
            "descricao": descricao,
            "is_critica": is_critica,
            "tipo": tipo,
            "updated_by": updated_by
        }
        response = requests.post(url, headers=headers_upsert, json=data)
        return response.status_code in [200, 201]

    # --- Operações de Banco (Usuários / Logins Autorizados) ---
    def carregar_logins_validos(self):
        url = f"{self.supabase_url}/rest/v1/usuarios?select=usuario_sigo"
        return [str(u.get('usuario_sigo', '')).strip().upper() for u in self._get_paginado(url) if u.get('usuario_sigo')]

    # --- Operações de Banco (Links Úteis Relacionais) ---
    def inserir_link_util(self, usuario_id, titulo, url):
        # 1. Upsert na tabela links para garantir que a URL exista de forma única
        url_links = f"{self.supabase_url}/rest/v1/links"
        headers_upsert = self.headers.copy()
        headers_upsert["Prefer"] = "return=representation, resolution=merge-duplicates"
        data_link = {"url": url}
        
        r_link = requests.post(url_links, headers=headers_upsert, json=data_link)
        if r_link.status_code not in [200, 201]:
            return False
            
        try:
            link_id = r_link.json()[0]["id"]
        except (IndexError, KeyError):
            return False
            
        # 2. Inserir a relação na tabela usuario_links
        url_usr = f"{self.supabase_url}/rest/v1/usuario_links"
        data_usr = {
            "usuario_id": usuario_id,
            "link_id": link_id,
            "titulo": titulo
        }
        # Ignora se já existir essa relação exata
        headers_usr = self.headers.copy()
        headers_usr["Prefer"] = "resolution=ignore-duplicates"
        r_usr = requests.post(url_usr, headers=headers_usr, json=data_usr)
        return r_usr.status_code in [200, 201]

    def atualizar_titulo_link_util(self, id_relacao, novo_titulo):
        url = f"{self.supabase_url}/rest/v1/usuario_links?id=eq.{id_relacao}"
        data = {"titulo": novo_titulo}
        response = requests.patch(url, headers=self.headers, json=data)
        return response.status_code in [200, 204]

    def carregar_meus_links(self, usuario_id):
        # O PostgREST suporta Joins através de foreign keys:
        url = f"{self.supabase_url}/rest/v1/usuario_links?usuario_id=eq.{usuario_id}&select=id,titulo,link_id,links(url)"
        resultados = []
        for d in self._get_paginado(url):
            url_real = d.get('links', {}).get('url', '') if d.get('links') else ''
            resultados.append({
                "id": d["id"],
                "titulo": d["titulo"],
                "url": url_real
            })
        return resultados

    def deletar_link_util(self, id_relacao):
        url = f"{self.supabase_url}/rest/v1/usuario_links?id=eq.{id_relacao}"
        response = requests.delete(url, headers=self.headers)
        return response.status_code in [200, 204]

    # --- Operações de Banco (Alinhamentos Internos) ---
    def carregar_alinhamentos(self, incluir_excluidos=False):
        url = f"{self.supabase_url}/rest/v1/alinhamentos?select=*&order=created_at.desc"
        if not incluir_excluidos:
            url += "&excluido=eq.false"
        return self._get_paginado(url)

    def carregar_alinhamentos_excluidos(self):
        """Lista alinhamentos excluídos (soft-delete), mais recentes primeiro.
        Visível apenas na área "Excluídos" da tela de Alinhamentos (Gestor/Admin)."""
        url = f"{self.supabase_url}/rest/v1/alinhamentos?select=*&excluido=eq.true&order=excluido_em.desc"
        return self._get_paginado(url)

    def excluir_alinhamento_com_motivo(self, alinhamento_id, motivo, usuario_id):
        """Exclusão suave: marca como excluído com motivo obrigatório, autor e
        timestamp, mas mantém o registro (e o histórico de ciência associado)
        no banco para fins de auditoria."""
        if not str(motivo or "").strip():
            return False
        url = f"{self.supabase_url}/rest/v1/alinhamentos?id=eq.{alinhamento_id}"
        data = {
            "excluido": True,
            "motivo_exclusao": motivo.strip(),
            "excluido_em": datetime.now(timezone.utc).isoformat(),
            "excluido_por": usuario_id,
        }
        response = requests.patch(url, headers=self.headers, json=data)
        return response.status_code in (200, 204)

    def restaurar_alinhamento(self, alinhamento_id):
        url = f"{self.supabase_url}/rest/v1/alinhamentos?id=eq.{alinhamento_id}"
        data = {
            "excluido": False,
            "motivo_exclusao": None,
            "excluido_em": None,
            "excluido_por": None,
        }
        response = requests.patch(url, headers=self.headers, json=data)
        return response.status_code in (200, 204)

    def buscar_ultimo_alinhamento_visivel(self, role):
        """Só o alinhamento mais recente visível pro role -- usado na Home
        (views/0_Dashboard.py), que antes chamava carregar_alinhamentos_visiveis
        (sem cache, no topo do arquivo, em TODO rerun) e trazia a LISTA
        INTEIRA de alinhamentos visíveis (com `conteudo` completo de cada
        um) só pra usar `[0]` e descartar o resto (achado na auditoria de
        egress de 2026-09-23, ver docs/turso_bloqueado_2026-09-23.md).
        `limit=1` já na consulta -- não precisa paginar."""
        from core.settings import NIVEL_HIERARQUIA
        nivel_usuario = NIVEL_HIERARQUIA.get(role, 1)
        niveis_visiveis = [n for n, v in NIVEL_HIERARQUIA.items() if v <= nivel_usuario]
        niveis_filtro = ",".join(niveis_visiveis)
        url = (
            f"{self.supabase_url}/rest/v1/alinhamentos"
            f"?nivel_minimo=in.({niveis_filtro})&excluido=eq.false"
            f"&select=*&order=created_at.desc&limit=1"
        )
        # nao-paginado: limit=1 explicito, mesmo padrao de buscar_status_processo
        response = requests.get(url, headers=self.headers)
        if not response.ok:
            return None
        linhas = response.json()
        return linhas[0] if linhas else None

    def carregar_alinhamentos_visiveis(self, role):
        from core.settings import NIVEL_HIERARQUIA
        nivel_usuario = NIVEL_HIERARQUIA.get(role, 1)
        niveis_visiveis = [n for n, v in NIVEL_HIERARQUIA.items() if v <= nivel_usuario]
        niveis_filtro = ",".join(niveis_visiveis)
        url = (
            f"{self.supabase_url}/rest/v1/alinhamentos"
            f"?nivel_minimo=in.({niveis_filtro})&excluido=eq.false&select=*&order=created_at.desc"
        )
        return self._get_paginado(url)

    def carregar_alinhamentos_pendentes(self, usuario_id, role):
        from core.settings import NIVEL_HIERARQUIA, ROLES_CIENCIA_OBRIGATORIA
        if role not in ROLES_CIENCIA_OBRIGATORIA:
            return []

        nivel_usuario = NIVEL_HIERARQUIA.get(role, 1)
        niveis_visiveis = [n for n, v in NIVEL_HIERARQUIA.items() if v <= nivel_usuario]
        niveis_filtro = ",".join(niveis_visiveis)

        # 1ª consulta: só os campos usados pra DECIDIR quem é pendente --
        # não `select=*` (achado na auditoria de egress de 2026-09-23, ver
        # docs/turso_bloqueado_2026-09-23.md). Essa era a query mais chamada
        # da história do banco (>93 mil vezes no pg_stat_statements) e
        # trazia `conteudo` (texto inteiro do aviso) de TODO alinhamento
        # visível, inclusive os que o usuário já leu há meses -- só pros
        # poucos que sobram pendentes o conteúdo completo importa.
        url_filtro = (
            f"{self.supabase_url}/rest/v1/alinhamentos"
            f"?nivel_minimo=in.({niveis_filtro})&excluido=eq.false"
            f"&select=id,ativo,justificativa_inativacao&order=created_at.asc"
        )
        candidatos = self._get_paginado(url_filtro)
        if not candidatos:
            return []

        url_lidos = f"{self.supabase_url}/rest/v1/alinhamentos_lidos?usuario_id=eq.{usuario_id}&select=alinhamento_id"
        lidos_ids = {item["alinhamento_id"] for item in self._get_paginado(url_lidos)}

        url_inativacoes = f"{self.supabase_url}/rest/v1/alinhamentos_inativacoes_lidas?usuario_id=eq.{usuario_id}&select=alinhamento_id"
        inativacoes_lidas_ids = {item["alinhamento_id"] for item in self._get_paginado(url_inativacoes)}

        ids_pendentes = []
        for a in candidatos:
            if a.get("ativo", True):
                if a["id"] not in lidos_ids:
                    ids_pendentes.append(a["id"])
            else:
                if a.get("justificativa_inativacao") and a["id"] not in inativacoes_lidas_ids:
                    ids_pendentes.append(a["id"])

        if not ids_pendentes:
            return []

        # 2ª consulta: só agora busca o conteúdo completo, e só dos IDs que
        # realmente estão pendentes -- mantém a ordem por created_at.asc
        # (a query em si não garante ordem com `id=in.(...)`, então ordena
        # em Python pela posição em `ids_pendentes`, que já veio ordenado).
        ids_filtro = ",".join(str(i) for i in ids_pendentes)
        url_completo = f"{self.supabase_url}/rest/v1/alinhamentos?id=in.({ids_filtro})&select=*"
        completos_por_id = {a["id"]: a for a in self._get_paginado(url_completo)}
        return [completos_por_id[i] for i in ids_pendentes if i in completos_por_id]

    def inserir_alinhamento(self, titulo, conteudo, categoria, nivel_minimo, autor_id, anexo_url=""):
        url = f"{self.supabase_url}/rest/v1/alinhamentos"
        data = {
            "titulo": titulo,
            "conteudo": conteudo,
            "categoria": categoria,
            "nivel_minimo": nivel_minimo,
            "autor_id": autor_id,
            "anexo_url": anexo_url.strip() if anexo_url else None,
        }
        headers_com_retorno = {**self.headers, "Prefer": "return=representation"}
        response = requests.post(url, headers=headers_com_retorno, json=data)
        if response.status_code not in [200, 201]:
            return False

        try:
            novo_id = response.json()[0]["id"]
            self.marcar_alinhamento_lido(novo_id, autor_id)
        except (IndexError, KeyError):
            pass
        return True

    def atualizar_alinhamento(self, alinhamento_id, titulo, conteudo, categoria, nivel_minimo, created_at=None, anexo_url=""):
        url = f"{self.supabase_url}/rest/v1/alinhamentos?id=eq.{alinhamento_id}"
        data = {
            "titulo": titulo,
            "conteudo": conteudo,
            "categoria": categoria,
            "nivel_minimo": nivel_minimo,
            "anexo_url": anexo_url.strip() if anexo_url else None,
        }
        if created_at:
            data["created_at"] = created_at
        response = requests.patch(url, headers=self.headers, json=data)
        return response.status_code in [200, 204]

    def toggle_ativo_alinhamento(self, alinhamento_id, ativo, justificativa=None, usuario_id=None, usuario_nome=None):
        url = f"{self.supabase_url}/rest/v1/alinhamentos?id=eq.{alinhamento_id}"
        data = {"ativo": ativo}
        if not ativo:
            data["justificativa_inativacao"] = justificativa
        else:
            data["justificativa_inativacao"] = None

        response = requests.patch(url, headers=self.headers, json=data)
        if response.status_code in [200, 204]:
            if ativo:
                requests.delete(f"{self.supabase_url}/rest/v1/alinhamentos_inativacoes_lidas?alinhamento_id=eq.{alinhamento_id}", headers=self.headers)
            self._registrar_evento_status_alinhamento(
                alinhamento_id,
                "reativacao" if ativo else "inativacao",
                justificativa if not ativo else None,
                usuario_id,
                usuario_nome,
            )
            return True
        return False

    def _registrar_evento_status_alinhamento(self, alinhamento_id, tipo, justificativa, usuario_id, usuario_nome):
        """Loga um evento de inativação/reativação em tabela própria, sem
        tocar na linha de alinhamentos — diferente de justificativa_inativacao
        (que é zerada a cada reativação), este registro é permanente."""
        url = f"{self.supabase_url}/rest/v1/alinhamentos_historico_status"
        data = {
            "alinhamento_id": alinhamento_id,
            "tipo": tipo,
            "justificativa": justificativa,
            "usuario_id": usuario_id,
            "usuario_nome": usuario_nome,
        }
        requests.post(url, headers=self.headers, json=data)

    def carregar_historico_status_alinhamentos(self):
        """Todos os eventos de inativação/reativação, mais recentes primeiro,
        agrupados por alinhamento_id para montar a linha do tempo de cada card."""
        url = f"{self.supabase_url}/rest/v1/alinhamentos_historico_status?select=*&order=created_at.desc"
        por_alinhamento = {}
        for evento in self._get_paginado(url):
            por_alinhamento.setdefault(evento["alinhamento_id"], []).append(evento)
        return por_alinhamento

    # --- Fila operacional (tabela fila_processos, ver core/fila_operacional.py) ---
    # RLS sem policy pra anon: tudo com service_role. Quem chama confere o acesso ao módulo.
    _FILA_COLUNAS = (
        "processo,prestador,cidade,uf,tipo,procedimentos,guias,status,auditor_nome,"
        "auditor_login,assumido_em,concluido_em,obs_contas,obs_auditoria,sem_biometria,"
        "liberado_motivo,liberado_por,liberado_em,posicao"
    )

    def listar_fila(self, desde: str = None) -> list:
        """Fila inteira, ou só as linhas alteradas a partir de `desde` (ISO 8601)."""
        params = {"select": self._FILA_COLUNAS, "order": "processo"}
        if desde:
            params["atualizado_em"] = f"gte.{desde}"
        return self._get_paginado(
            f"{self.supabase_url}/rest/v1/fila_processos", params=params, headers=self._admin_headers()
        )

    def buscar_fila_processo(self, processo: str) -> dict | None:
        linhas = self._get_paginado(
            f"{self.supabase_url}/rest/v1/fila_processos",
            params={"select": self._FILA_COLUNAS, "processo": f"eq.{processo}"},
            headers=self._admin_headers(),
        )
        return linhas[0] if linhas else None

    def atualizar_fila(self, processo: str, campos: dict, condicoes: dict = None) -> dict | None:
        """UPDATE condicional numa linha da fila. Devolve a linha gravada, ou None
        se a condição não bateu (ex.: outra pessoa assumiu antes) -- a checagem e a
        gravação são o mesmo comando no banco, sem janela entre uma e outra."""
        r = requests.patch(
            f"{self.supabase_url}/rest/v1/fila_processos",
            params={"processo": f"eq.{processo}", "select": self._FILA_COLUNAS, **(condicoes or {})},
            headers={**self._admin_headers(), "Prefer": "return=representation"},
            json=campos, timeout=20,
        )
        if r.status_code != 200:
            raise SupabaseHTTPError(f"Falha ao gravar na fila: HTTP {r.status_code} -- {r.text[:200]}", r.status_code)
        linhas = r.json()
        return linhas[0] if linhas else None

    def marcar_fila_calculados(self, processos: list, lote: int = 200) -> int:
        """Passa de Fechado pra Calculado os processos informados que estão na
        fila. Qualquer outra situação (livre, em andamento, Glosado, Consistido)
        fica como está. Devolve quantos mudaram."""
        total = 0
        for i in range(0, len(processos), lote):
            filtro = ",".join(processos[i:i + lote])
            r = requests.patch(
                f"{self.supabase_url}/rest/v1/fila_processos",
                params={"processo": f"in.({filtro})", "status": "eq.Fechado", "select": "processo"},
                headers={**self._admin_headers(), "Prefer": "return=representation"},
                json={"status": "Calculado"}, timeout=30,
            )
            if r.status_code != 200:
                raise SupabaseHTTPError(
                    f"Falha ao atualizar a fila: HTTP {r.status_code} -- {r.text[:200]}", r.status_code
                )
            total += len(r.json())
        return total

    def inserir_fila(self, registros: list) -> int:
        """Acrescenta processos à fila. Processo que já está nela é ignorado (não
        apaga quem assumiu nem o status). Devolve quantos entraram."""
        if not registros:
            return 0
        r = requests.post(
            f"{self.supabase_url}/rest/v1/fila_processos",
            params={"on_conflict": "processo", "select": "processo"},
            headers={**self._admin_headers(), "Prefer": "resolution=ignore-duplicates,return=representation"},
            json=registros, timeout=60,
        )
        if r.status_code not in (200, 201):
            raise SupabaseHTTPError(f"Falha ao publicar na fila: HTTP {r.status_code} -- {r.text[:200]}", r.status_code)
        return len(r.json())

    # --- Operações de Banco (Permissões de Módulos por Role) ---
    def carregar_permissoes_modulos(self):
        # permissoes_modulos tem RLS habilitado sem nenhuma policy — só
        # service_role (que ignora RLS) consegue ler. Isso é intencional
        # (ver commit "uso de service_role para RLS"); não trocar para
        # self.headers, a chave anon simplesmente não teria acesso.
        url = f"{self.supabase_url}/rest/v1/permissoes_modulos?select=*"
        return self._get_paginado(url, headers=self._admin_headers())

    def atualizar_permissao_modulo(self, modulo, role, habilitado):
        url = f"{self.supabase_url}/rest/v1/permissoes_modulos?on_conflict=modulo,role"
        headers_upsert = self._admin_headers()
        headers_upsert["Prefer"] = "resolution=merge-duplicates"
        data = {"modulo": modulo, "role": role, "habilitado": habilitado}
        response = requests.post(url, headers=headers_upsert, json=data)
        return response.status_code in [200, 201]

    # --- Operações de Banco (Exceções de Acesso por Usuário) ---
    def carregar_excecoes_modulos(self):
        # Mesmo padrão de permissoes_modulos: RLS habilitado sem policy,
        # só service_role consegue ler.
        url = f"{self.supabase_url}/rest/v1/permissoes_modulos_excecoes?select=*"
        return self._get_paginado(url, headers=self._admin_headers())

    def atualizar_excecao_modulo(self, usuario_id, modulo, habilitado):
        url = f"{self.supabase_url}/rest/v1/permissoes_modulos_excecoes?on_conflict=usuario_id,modulo"
        headers_upsert = self._admin_headers()
        headers_upsert["Prefer"] = "resolution=merge-duplicates"
        data = {"usuario_id": usuario_id, "modulo": modulo, "habilitado": habilitado}
        response = requests.post(url, headers=headers_upsert, json=data)
        return response.status_code in [200, 201]

    def remover_excecao_modulo(self, usuario_id, modulo):
        url = f"{self.supabase_url}/rest/v1/permissoes_modulos_excecoes?usuario_id=eq.{usuario_id}&modulo=eq.{modulo}"
        response = requests.delete(url, headers=self._admin_headers())
        return response.status_code in [200, 204]

    def marcar_alinhamento_lido(self, alinhamento_id, usuario_id):
        url = f"{self.supabase_url}/rest/v1/alinhamentos_lidos?on_conflict=alinhamento_id,usuario_id"
        headers_upsert = self.headers.copy()
        headers_upsert["Prefer"] = "resolution=ignore-duplicates"
        data = {"alinhamento_id": alinhamento_id, "usuario_id": usuario_id}
        response = requests.post(url, headers=headers_upsert, json=data)
        return response.status_code in [200, 201]

    def marcar_inativacao_lida(self, alinhamento_id, usuario_id):
        url = f"{self.supabase_url}/rest/v1/alinhamentos_inativacoes_lidas?on_conflict=alinhamento_id,usuario_id"
        headers_upsert = self.headers.copy()
        headers_upsert["Prefer"] = "resolution=ignore-duplicates"
        data = {"alinhamento_id": alinhamento_id, "usuario_id": usuario_id}
        response = requests.post(url, headers=headers_upsert, json=data)
        return response.status_code in [200, 201]

    def carregar_usuarios_ativos(self):
        url = f"{self.supabase_url}/rest/v1/usuarios?status=eq.Ativo&select=id,nome_completo,role_interno"
        return self._get_paginado(url)

    def carregar_todas_leituras(self):
        """Todas as linhas de alinhamentos_lidos -- paginado via _get_paginado
        (a tabela já passou de 1000 linhas; sem isso confirmações reais
        ficavam de fora da conta, aparecendo como "Pendente" na tela de
        Gerenciar mesmo já confirmadas)."""
        return self._get_paginado(f"{self.supabase_url}/rest/v1/alinhamentos_lidos?select=alinhamento_id,usuario_id,lido_em")

    def contar_leituras_por_alinhamento(self) -> dict:
        """{alinhamento_id: total_confirmacoes}, via view pré-agregada
        (alinhamentos_lidos_contagem) -- no máximo 1 linha por alinhamento
        que já teve alguma confirmação (hoje ~130), nunca as linhas
        individuais (1454+ e crescendo). Usado pro badge "X/Y cientes" da
        lista em Gerenciar, que não precisa saber QUEM confirmou, só
        quantos."""
        url = f"{self.supabase_url}/rest/v1/alinhamentos_lidos_contagem?select=alinhamento_id,total"
        return {item["alinhamento_id"]: item["total"] for item in self._get_paginado(url)}

    def buscar_leituras_alinhamento(self, alinhamento_id) -> dict:
        """{usuario_id: lido_em} só de UM alinhamento -- usado no detalhe
        "Ver detalhes" (quem confirmou e quando), bounded pelo número de
        obrigados daquele alinhamento (poucas dezenas), nunca em risco de
        passar de 1000 não importa quanto o histórico geral cresça."""
        url = f"{self.supabase_url}/rest/v1/alinhamentos_lidos?alinhamento_id=eq.{alinhamento_id}&select=usuario_id,lido_em"
        return {item["usuario_id"]: item["lido_em"] for item in self._get_paginado(url)}

    def remover_leitura_alinhamento(self, alinhamento_id, usuario_id):
        url = f"{self.supabase_url}/rest/v1/alinhamentos_lidos?alinhamento_id=eq.{alinhamento_id}&usuario_id=eq.{usuario_id}"
        response = requests.delete(url, headers=self.headers)
        return response.status_code in [200, 204]

    def resetar_ciencia_alinhamento(self, alinhamento_id) -> bool:
        """NÃO mexe em quem já confirmou -- só atualiza ciencia_disparada_em,
        que muda o valor usado pelo guard de sessão em app.py
        (_dialog_alinhamento_id). Isso força o popup "Estou Ciente" a
        reaparecer pra quem ainda está pendente, incluindo quem fechou o
        popup sem clicar no botão (o Streamlit permite fechar clicando fora/
        no X, e sem essa marca mudando o guard nunca reabria pra essa
        pessoa, mesmo ela nunca tendo confirmado de verdade)."""
        r = requests.patch(
            f"{self.supabase_url}/rest/v1/alinhamentos?id=eq.{alinhamento_id}",
            headers=self.headers,
            json={"ciencia_disparada_em": datetime.now(timezone.utc).isoformat()},
        )
        return r.status_code in [200, 204]

    def excluir_alinhamento(self, alinhamento_id):
        url = f"{self.supabase_url}/rest/v1/alinhamentos?id=eq.{alinhamento_id}"
        response = requests.delete(url, headers=self.headers)
        return response.status_code in [200, 204]

    # --- Operações de Banco (Relatório 5201 - Status e Produtividade) ---
    # Cada linha do relatório vira UM registro com o conteúdo inteiro
    # (ORDEM/STATUS/auditor/datas) cifrado num único blob JSON (Fernet) —
    # ninguém com acesso direto ao Supabase (dashboard, chave anon vazada)
    # consegue ler o conteúdo; só o app, que tem a chave em st.secrets.
    def importar_relatorio_5201(self, registros: list, importado_por, mes_referencia: str, lote: int = 1000) -> int:
        """Substitui os dados do `mes_referencia` informado (reimportação
        idempotente) e mantém só os 2 meses mais recentes na tabela — mesmo
        padrão de importar_base_ia/importar_base_imagem (_importar_por_mes).
        Assim, subir o REL5201 de um mês não sobrescreve outro mês já
        importado, e o 3º mês mais antigo é descartado automaticamente."""
        linhas = [
            {
                "payload_cifrado": self.criptografar(json.dumps(reg, ensure_ascii=False)),
                "importado_por": importado_por,
                "mes_referencia": mes_referencia,
                # Plano (não cifrado) só pra permitir busca direta por processo
                # sem precisar decifrar a tabela inteira (ver
                # buscar_status_processo) — número de processo não é dado
                # sensível de paciente, mesma categoria de NU_GUIA.
                "ordem": reg.get("ORDEM"),
            }
            for reg in registros
        ]
        return self._importar_por_mes("relatorio_5201_processos", linhas, mes_referencia, lote)

    def buscar_status_processo(self, nu_ordem: str) -> dict | None:
        """Busca e decifra só o registro do processo informado, nos 2 meses
        mantidos na tabela — evita ler e decifrar todo o snapshot (milhares
        de linhas) só pra checar o status de UM processo."""
        ordem = str(nu_ordem).strip()
        url = f"{self.supabase_url}/rest/v1/relatorio_5201_processos"
        params = {
            "ordem": f"eq.{ordem}",
            "select": "payload_cifrado,mes_referencia",
            "order": "mes_referencia.desc",
            "limit": "1",
        }
        # nao-paginado: limit=1 explicito (status de 1 processo so)
        response = requests.get(url, headers=self.headers, params=params)
        if not response.ok:
            return None
        linhas = response.json()
        if not linhas:
            return None
        try:
            registro = json.loads(self.descriptografar(linhas[0]["payload_cifrado"]))
        except (ValueError, TypeError):
            return None
        registro["_mes_referencia"] = linhas[0].get("mes_referencia")
        return registro

    def marcar_status_manual_5201(self, nu_ordem: str, novo_status: str, marcado_por: str = "MATHBC") -> dict | None:
        """Marca manualmente um processo do REL5201 como FECHADO ou
        CALCULADO -- uso interno do Admin pra registrar progresso de
        produtividade antes do próximo import do REL5201 trazer o status
        oficial (ex.: já terminou de auditar hoje, mas o arquivo só é
        importado amanhã). Atualiza LOGIN/DATA do campo correspondente ao
        status (FECHAMENTO pra FECHADO, CONSISTENCIA pra CALCULADO -- mesmo
        par que Produtividade usa pra achar o auditor responsável, ver
        core/relatorio_5201.py::_produtivos_com_auditor_e_data).

        Atua só no registro do mês mais recente pra esse processo (mesmo
        escopo de buscar_status_processo). Sem persistência própria: se um
        REL5201 novo for reimportado depois com status diferente pra esse
        processo, a importação substitui a tabela inteira (ver
        importar_relatorio_5201/_importar_por_mes) e essa marcação manual
        se perde -- proposital, o REL5201 real sempre tem a palavra final."""
        if novo_status not in ("FECHADO", "CALCULADO"):
            raise ValueError(f"Status manual inválido: {novo_status!r} (só FECHADO ou CALCULADO)")

        ordem = str(nu_ordem).strip()
        url = f"{self.supabase_url}/rest/v1/relatorio_5201_processos"
        params = {
            "ordem": f"eq.{ordem}",
            "select": "id,payload_cifrado,mes_referencia",
            "order": "mes_referencia.desc",
            "limit": "1",
        }
        # nao-paginado: limit=1 explicito (edita 1 processo so)
        response = requests.get(url, headers=self.headers, params=params)
        if not response.ok:
            return None
        linhas = response.json()
        if not linhas:
            return None

        try:
            registro = json.loads(self.descriptografar(linhas[0]["payload_cifrado"]))
        except (ValueError, TypeError):
            return None

        agora = datetime.now().isoformat()
        registro["STATUS"] = novo_status
        if novo_status == "FECHADO":
            registro["LOGIN_FECHAMENTO"] = marcado_por
            registro["DATA_FECHAMENTO"] = agora
        else:
            registro["LOGIN_CONSISTENCIA"] = marcado_por
            registro["DATA_CONSISTENCIA"] = agora

        novo_payload = self.criptografar(json.dumps(registro, ensure_ascii=False))
        r_update = requests.patch(
            f"{url}?id=eq.{linhas[0]['id']}",
            headers=self._admin_headers(),
            json={"payload_cifrado": novo_payload},
        )
        if not r_update.ok:
            return None
        registro["_mes_referencia"] = linhas[0].get("mes_referencia")
        return registro

    def versoes_relatorio_5201(self) -> dict:
        """{mes_referencia: (maior_id, total_de_linhas)} -- muda quando o mês é
        reimportado (linhas apagadas e inseridas de novo). Lê 1 linha por
        consulta, pra saber o que precisa ser baixado sem baixar o relatório."""
        url = f"{self.supabase_url}/rest/v1/relatorio_5201_processos"
        versoes = {}
        anterior = None
        while True:
            params = {"select": "mes_referencia", "order": "mes_referencia.desc.nullslast", "limit": "1"}
            params["mes_referencia"] = f"lt.{anterior}" if anterior else "not.is.null"
            # nao-paginado: limit=1 explicito (descobre o proximo mes retido)
            r = requests.get(url, headers=self.headers, params=params)
            if not r.ok:
                raise SupabaseHTTPError(f"Falha ao listar meses do REL5201: HTTP {r.status_code}", r.status_code)
            linhas = r.json()
            if not linhas:
                return versoes
            anterior = linhas[0]["mes_referencia"]
            # nao-paginado: limit=1 explicito (o total vem no Content-Range)
            r = requests.get(
                url,
                headers={**self.headers, "Prefer": "count=exact"},
                params={"mes_referencia": f"eq.{anterior}", "select": "id", "order": "id.desc", "limit": "1"},
            )
            if not r.ok:
                raise SupabaseHTTPError(f"Falha ao conferir o REL5201 de {anterior}: HTTP {r.status_code}", r.status_code)
            ultima = r.json()
            total = r.headers.get("Content-Range", "").rpartition("/")[2]
            versoes[anterior] = (ultima[0]["id"] if ultima else None, total)

    def carregar_relatorio_5201(self, mes_referencia: str = None) -> list:
        """Busca e decifra o REL5201 -- só `mes_referencia`, ou todos os meses
        retidos. Cada item retornado é o dict original (ORDEM, STATUS,
        LOGIN_FECHAMENTO etc.) gravado no último upload."""
        url = (
            f"{self.supabase_url}/rest/v1/relatorio_5201_processos"
            "?select=payload_cifrado,importado_em,importado_por,mes_referencia&order=id.asc"
        )
        if mes_referencia:
            url += f"&mes_referencia=eq.{mes_referencia}"
        linhas = self._get_paginado(url)

        registros = []
        for item in linhas:
            texto = self.descriptografar(item["payload_cifrado"])
            try:
                registro = json.loads(texto)
            except (ValueError, TypeError):
                continue
            registro["_importado_em"] = item.get("importado_em")
            registro["_importado_por"] = item.get("importado_por")
            registro["_mes_referencia"] = item.get("mes_referencia")
            registros.append(registro)
        return registros

    # --- Clusterização de município (A/B/C/D) -- ver core/cluster_municipios.py ---
    def importar_cluster_municipios(self, registros: list, lote: int = 2000) -> int:
        """Substitui TODO o conteúdo de cluster_municipios pelos `registros`
        informados -- não é um dado mensal, é um catálogo de município que a
        planilha do BI reenvia por completo a cada atualização (sem chave de
        período pra fazer reimportação incremental)."""
        url = f"{self.supabase_url}/rest/v1/cluster_municipios"
        headers_admin = self._admin_headers()
        headers_insert = {**headers_admin, "Prefer": "return=minimal"}

        r_delete = requests.delete(f"{url}?cidade=not.is.null", headers=headers_admin)
        if not r_delete.ok:
            raise RuntimeError(f"Falha ao limpar cluster_municipios: HTTP {r_delete.status_code} — {r_delete.text[:500]}")

        total = 0
        for i in range(0, len(registros), lote):
            pedaco = registros[i:i + lote]
            r_insert = requests.post(url, headers=headers_insert, json=pedaco)
            if not r_insert.ok:
                raise RuntimeError(f"Falha ao inserir lote {i}-{i + len(pedaco)} em cluster_municipios: HTTP {r_insert.status_code} — {r_insert.text[:500]}")
            total += len(pedaco)
        return total

    def buscar_cluster_municipios(self) -> list:
        """Lista crua {cidade, uf, cluster, regiao} de todo o catálogo --
        quem chama monta o dict de lookup (ver core/cluster_municipios.py,
        cacheado lá como carregar_mapa_cluster)."""
        url = f"{self.supabase_url}/rest/v1/cluster_municipios?select=cidade,uf,cluster,regiao"
        return self._get_paginado(url)
