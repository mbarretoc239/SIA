"""Legenda preservada, ordem dos achados, egress do rascunho e girar/espelhar. Dados fictícios.

python-pptx e fpdf2 não são exercitados: a tela roda com os módulos de slides e PDF substituídos."""
import io
import json
import pathlib
import sys
import types

import pytest
from PIL import Image
from streamlit.testing.v1 import AppTest

from services.relatorio_auditoria.achados import incluir_achado
from services.relatorio_auditoria.cache_imagens import CacheImagens, cache_de_imagens, imagens_do_rascunho
from services.relatorio_auditoria.imagens import transformar_imagem
from services.relatorio_auditoria.rascunho import ids_das_imagens

TELA = str(pathlib.Path(__file__).resolve().parents[1] / "views" / "12_Relatorio_Auditoria.py")


def _foto(largura=40, altura=20) -> bytes:
    saida = io.BytesIO()
    imagem = Image.new("RGB", (largura, altura), "black")
    imagem.putpixel((0, 0), (255, 0, 0))
    imagem.save(saida, "PNG")
    return saida.getvalue()


# --- ordem dos achados -------------------------------------------------------

def _achado(nome, *glosas):
    return {"nome": nome, "guias": [nome], "itens": {nome: [{"glosa": g} for g in glosas]}}


def _nomes(achados):
    return [a["nome"] for a in achados]


def test_tecnicas_entram_antes_das_graves_na_ordem_em_que_chegam():
    achados = []
    for novo in (_achado("a", "438.33"), _achado("b", "46"), _achado("c", "480"),
                 _achado("d", "438.12"), _achado("e", "463")):
        incluir_achado(achados, novo)
    assert _nomes(achados) == ["c", "d", "a", "b", "e"]


def test_guia_com_alguma_glosa_grave_nao_passa_na_frente():
    achados = [_achado("a", "46")]
    incluir_achado(achados, _achado("b", "480", "450"))
    assert _nomes(achados) == ["a", "b"]


def test_achado_manual_vai_pro_fim():
    achados = [_achado("a", "480"), _achado("b", "46")]
    incluir_achado(achados, {"nome": "manual", "guias": [], "itens": {}})
    assert _nomes(achados) == ["a", "b", "manual"]


# --- girar e espelhar --------------------------------------------------------

def _imagem(**campos):
    return {"id": "i1", "dados": _foto(), "destaques": [], "zoom": None, "legenda": "x", **campos}


def test_girar_move_pixels_e_marcas_e_troca_o_id():
    imagem = _imagem(destaques=[(0.0, 0.0, 0.25, 0.5)], zoom=(0.5, 0.5, 1.0, 1.0))
    transformar_imagem(imagem, "girar")
    girada = Image.open(io.BytesIO(imagem["dados"]))
    assert girada.size == (20, 40)
    assert girada.getpixel((19, 0)) == (255, 0, 0)
    assert imagem["destaques"] == [(0.5, 0.0, 1.0, 0.25)]
    assert imagem["zoom"] == (0.0, 0.5, 0.5, 1.0)
    assert imagem["id"] != "i1" and imagem["legenda"] == "x"


def test_quatro_giros_voltam_ao_comeco():
    imagem = _imagem(destaques=[(0.125, 0.25, 0.5, 0.75)])
    for _ in range(4):
        transformar_imagem(imagem, "girar")
    assert imagem["destaques"] == [(0.125, 0.25, 0.5, 0.75)]
    assert Image.open(io.BytesIO(imagem["dados"])).getpixel((0, 0)) == (255, 0, 0)


def test_espelhar():
    imagem = _imagem(destaques=[(0.0, 0.0, 0.25, 0.5)])
    transformar_imagem(imagem, "espelhar")
    assert Image.open(io.BytesIO(imagem["dados"])).getpixel((39, 0)) == (255, 0, 0)
    assert imagem["destaques"] == [(0.75, 0.0, 1.0, 0.5)]
    assert imagem["zoom"] is None


# --- cache das imagens do rascunho -------------------------------------------

class BancoImagens:
    def __init__(self, imagens):
        self.imagens, self.pedidos = imagens, []

    def carregar_imagens_rascunho(self, usuario, ids=None):
        self.pedidos.append(list(ids))
        return {i: self.imagens[i] for i in ids if i in self.imagens}


def test_so_baixa_o_que_nao_esta_em_memoria():
    banco, cache = BancoImagens({"a": b"1", "b": b"2"}), CacheImagens()
    assert imagens_do_rascunho(banco, "u", ["a", "b"], cache) == {"a": b"1", "b": b"2"}
    assert imagens_do_rascunho(banco, "u", ["a", "b"], cache) == {"a": b"1", "b": b"2"}
    assert banco.pedidos == [["a", "b"]]
    imagens_do_rascunho(banco, "outro", ["a"], cache)
    assert banco.pedidos[-1] == ["a"]  # o cache é separado por usuário


def test_cache_respeita_o_limite_e_esquece():
    cache = CacheImagens(limite=10)
    cache.guardar("u", "a", b"x" * 4)
    cache.guardar("u", "b", b"x" * 4)
    cache.obter("u", "a")
    cache.guardar("u", "c", b"x" * 4)  # sai a "b", usada há mais tempo
    assert cache.obter("u", "b") is None and cache.obter("u", "a") and cache.total == 8
    cache.guardar("u", "grande", b"x" * 11)
    assert cache.obter("u", "grande") is None
    cache.esquecer("u")
    assert cache.total == 0


def test_consulta_pede_so_os_ids_informados(monkeypatch):
    from shared.database import DatabaseManager
    db = DatabaseManager.__new__(DatabaseManager)
    db.supabase_url = "https://exemplo.invalid"
    urls = []
    monkeypatch.setattr(db, "_admin_headers", lambda: {}, raising=False)
    monkeypatch.setattr(db, "_get_paginado", lambda url, **_: urls.append(url) or [], raising=False)
    assert db.carregar_imagens_rascunho("u", []) == {} and not urls
    db.carregar_imagens_rascunho("u", ["aa", "bb"])
    assert "imagem_id=in.(aa,bb)" in urls[-1] and "usuario_id=eq.u" in urls[-1]
    db.listar_ids_imagens_rascunho("u")
    assert "select=imagem_id&" in urls[-1] and "payload" not in urls[-1]


# --- tela --------------------------------------------------------------------

class BancoTela(BancoImagens):
    def __init__(self, texto=None, imagens=None):
        super().__init__(imagens or {})
        self.texto = texto
        self.apagadas = []

    def carregar_rascunho_relatorio(self, u):
        return (self.texto, "2026-11-30T12:00:00+00:00") if self.texto else None

    def listar_ids_imagens_rascunho(self, u):
        return list(self.imagens)

    def salvar_rascunho_relatorio(self, u, texto):
        self.texto = texto

    def salvar_imagem_rascunho(self, u, imagem_id, dados):
        self.imagens[imagem_id] = dados

    def apagar_imagem_rascunho(self, u, imagem_id):
        self.apagadas.append(imagem_id)
        self.imagens.pop(imagem_id, None)

    def apagar_rascunho_relatorio(self, u):
        self.texto, self.imagens = None, {}

    def carregar_modelo_relatorio(self):
        return b"modelo"


@pytest.fixture
def sem_geradores(monkeypatch):
    slides = types.ModuleType("services.relatorio_auditoria.slides")
    slides.MODELO = pathlib.Path("nao_existe.pptx")
    slides.gerar_pptx = lambda *a: b"PK"
    slides.paginas_do_achado = lambda a: [(True, a["imagens"])]
    slides.textos_extras = lambda a: []
    slides.preparar_imagem = lambda d: (d, 1, 1)
    slides.rotulo_documento = lambda d: "CPF"
    slides.titulo_achado = lambda a: "t"
    pdf = types.ModuleType("services.relatorio_auditoria.pdf")
    pdf.pptx_para_pdf = lambda d: b"%PDF"
    for modulo in (slides, pdf):
        monkeypatch.setitem(sys.modules, modulo.__name__, modulo)
    cache_de_imagens.clear()
    yield
    cache_de_imagens.clear()


def _tela(banco):
    app = AppTest.from_file(TELA, default_timeout=60)
    app.session_state["logado"] = True
    app.session_state["role_interno"] = "Admin"
    app.session_state["usuario_id"] = "u-teste"
    app.session_state["db"] = banco
    app.run()
    assert not app.exception, app.exception
    return app


def _botao(app, rotulo):
    return next(b for b in app.button if b.label == rotulo)


def _com_duas_imagens(app):
    _botao(app, "Novo achado").click().run()
    app.session_state["ra_achados"][0]["imagens"] += [
        {"id": i, "nome": i, "dados": _foto(), "legenda": "", "destaques": [], "zoom": None}
        for i in ("img1", "img2")]
    app.run()
    return app


def test_legenda_nao_se_perde_ao_clicar_direto_em_novo_achado(sem_geradores):
    app = _com_duas_imagens(_tela(BancoTela()))
    next(t for t in app.text_input if t.label == "Legenda da imagem 2").input("RX Final")
    _botao(app, "Novo achado").click().run()
    assert not app.exception
    assert app.session_state["ra_achados"][0]["imagens"][1]["legenda"] == "RX Final"


def test_girar_na_tela_troca_a_imagem_no_rascunho(sem_geradores):
    banco = BancoTela()
    app = _com_duas_imagens(_tela(banco))
    app.button(key="ra_girar_img1").click().run()
    assert not app.exception
    novo = app.session_state["ra_achados"][0]["imagens"][0]["id"]
    assert set(banco.imagens) == {novo, "img2"} and banco.apagadas == ["img1"]


def test_sessoes_seguintes_nao_baixam_as_imagens_de_novo(sem_geradores):
    banco = BancoTela()
    _com_duas_imagens(_tela(banco))  # grava o rascunho
    assert sorted(ids_das_imagens(banco.texto)) == ["img1", "img2"]
    for _ in range(3):  # recarregar a página
        app = _tela(banco)
        assert len(app.session_state["ra_achados"][0]["imagens"]) == 2
    assert banco.pedidos == []


def test_servidor_reiniciado_baixa_uma_vez_e_ignora_orfas(sem_geradores):
    achado = {"id": "a1", "processo": "", "producao": "", "guias": [], "relato": "", "relato_padrao": "",
              "link": "", "outras_guias": [], "extras": [], "referencias": {}, "itens": {},
              "imagens": [{"id": "usada", "nome": "u", "legenda": "", "destaques": [], "zoom": None}]}
    texto = json.dumps({"ra_achados": [achado], "ra_arquivos": {}, "ra_selecionado": "a1"})
    banco = BancoTela(texto, {"usada": _foto(), "orfa": _foto()})
    _tela(banco)
    _tela(banco)
    assert banco.pedidos == [["usada"]]
    assert banco.apagadas == ["orfa"]
