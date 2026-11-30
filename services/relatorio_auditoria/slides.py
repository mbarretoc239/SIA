"""Monta o .pptx do relatório de auditoria sobre o modelo institucional. Sem Streamlit e sem banco.

O modelo (capa, fundo do achado e fechamento) não vai pro repositório, que é público: traz dados dos
responsáveis técnicos. Fica cifrado no Supabase (tabela relatorio_modelo), enviado por um Admin;
o arquivo local em assets/ é só reserva de desenvolvimento.

Um achado é um dict:
    {"processo", "producao", "guias": [str], "relato": str, "link": str, "imagens": [imagem],
     "extras": [{"texto": str}]}   # slides complementares, só de texto, depois dos do achado
Uma imagem é um dict:
    {"dados": bytes, "legenda": str, "destaques": [caixa], "zoom": caixa | None}
Uma caixa é (x0, y0, x1, y1) em fração da imagem (0 a 1).
"""
import copy
import io
import math
import re
from pathlib import Path

from PIL import Image, ImageOps
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Pt

MODELO = Path(__file__).resolve().parents[2] / "assets" / "modelo_relatorio_auditoria.pptx"
AZUL = RGBColor(0x27, 0x43, 0x95)
VERMELHO = RGBColor(0xE0, 0x1B, 0x24)
PRETO = RGBColor(0, 0, 0)
MAX_QUADROS = 4          # imagens lado a lado num slide; uma imagem com zoom ocupa 2 quadros
LADO_MAXIMO_PX = 2000

_MARGEM = 340000
_LARGURA = 12192000 - 2 * _MARGEM
_TOPO_TEXTO = 775000
_FUNDO = 6500000         # começo da faixa azul do rodapé
_FOLGA = 180000
_CORPO_LEGENDA = 14
_ALTURA_MINIMA = 600000  # abaixo disso a figura fica ilegível, mesmo com legenda enorme
_ALTURA_LINK = 300000
_CONTROLE_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
# apresentação corporativa: emoji colado num campo não vai pro slide (setas e sinais como ≥ ficam)
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u23E9-\u23FA\u231A\u231B"
                    "\ufe0f\u200d\u20e3\U000E0020-\U000E007F]+")


def _limpar(texto) -> str:
    texto = _CONTROLE_XML.sub("", str(texto or ""))
    sem_emoji = _EMOJI.sub("", texto)
    if sem_emoji != texto:
        sem_emoji = re.sub(r"(?<=\S)  +", " ", re.sub(r" +(?=[.,;:)]|$)", "", sem_emoji, flags=re.M))
    return sem_emoji.strip()


def rotulo_documento(documento: str) -> str:
    """CPF ou CNPJ pela quantidade de dígitos -- evita o rótulo trocado."""
    digitos = len(re.sub(r"\D", "", documento or ""))
    return {11: "CPF", 14: "CNPJ"}.get(digitos, "CPF/CNPJ")


def titulo_achado(achado: dict) -> str:
    return f"Auditoria do processo {_limpar(achado.get('processo'))}, produção {_limpar(achado.get('producao'))}:"


def texto_achado(achado: dict) -> str:
    guias = [g for g in (_limpar(g) for g in achado.get("guias") or []) if g]
    relato = _limpar(achado.get("relato"))
    # o prefixo só entra se faltar alguma guia no texto: senão os números sairiam duas vezes
    if not guias or all(re.search(rf"(?<!\d){re.escape(g)}(?!\d)", relato) for g in guias):
        return relato
    if len(guias) == 1:
        prefixo = f"Guia {guias[0]}"
    else:
        prefixo = f"Guias {', '.join(guias[:-1])} e {guias[-1]}"
    return f"{prefixo} – {relato}" if relato else prefixo


def preparar_imagem(dados: bytes) -> tuple:
    """Respeita a rotação do celular, limita o tamanho e devolve (bytes, largura, altura)."""
    with Image.open(io.BytesIO(dados)) as original:
        img = ImageOps.exif_transpose(original)
        img.thumbnail((LADO_MAXIMO_PX, LADO_MAXIMO_PX))
        saida = io.BytesIO()
        if img.mode in ("RGBA", "LA", "P"):
            img.convert("RGBA").save(saida, "PNG")
        else:
            img.convert("RGB").save(saida, "JPEG", quality=90)
        return saida.getvalue(), img.width, img.height


def dividir_imagens(imagens: list) -> list:
    """Separa as imagens em páginas de até MAX_QUADROS quadros. Sempre devolve ao menos uma página."""
    paginas, atual, usados = [], [], 0
    for imagem in imagens:
        peso = 2 if imagem.get("zoom") else 1
        if atual and usados + peso > MAX_QUADROS:
            paginas.append(atual)
            atual, usados = [], 0
        atual.append(imagem)
        usados += peso
    paginas.append(atual)
    return paginas


def paginas_do_achado(achado: dict) -> list:
    """Slides do achado, como (leva o texto?, imagens). Com `imagens_separadas`, o texto vai sozinho no
    primeiro slide e as imagens nos seguintes."""
    imagens = achado.get("imagens") or []
    paginas = dividir_imagens(imagens)
    if not (achado.get("imagens_separadas") and imagens):
        return [(True, pagina) for pagina in paginas]
    tem_texto = bool(texto_achado(achado) or _limpar(achado.get("link")))
    return ([(True, [])] if tem_texto else []) + [(False, pagina) for pagina in paginas]


def _caixa_texto(slide, x, y, w, h, texto, tamanho, cor=AZUL, alinhamento=None, negrito=None,
                 entrelinha=None, ancora=MSO_ANCHOR.TOP, link=None):
    caixa = slide.shapes.add_textbox(Emu(x), Emu(y), Emu(w), Emu(h))
    quadro = caixa.text_frame
    quadro.word_wrap = True
    quadro.vertical_anchor = ancora
    for i, linha in enumerate(texto.split("\n")):
        paragrafo = quadro.paragraphs[0] if i == 0 else quadro.add_paragraph()
        if alinhamento is not None:
            paragrafo.alignment = alinhamento
        if entrelinha:
            paragrafo.line_spacing = entrelinha
        trecho = paragrafo.add_run()
        trecho.text = linha
        fonte = trecho.font
        fonte.name, fonte.size, fonte.bold = "Arial", Pt(tamanho), negrito
        fonte.color.rgb = cor
        if link:
            trecho.hyperlink.address = link
    return caixa


def _altura_texto(texto: str, tamanho: int, entrelinha: float) -> int:
    """Estimativa (python-pptx não mede texto): Arial usa em média ~0,52 do corpo por caractere."""
    por_linha = max(1, int((_LARGURA / 12700) / (tamanho * 0.52)))
    linhas = sum(max(1, math.ceil(len(p) / por_linha)) for p in texto.split("\n"))
    return int(linhas * tamanho * 1.2 * entrelinha * 12700) + 100000


def _altura_legenda(texto: str, largura: int) -> int:
    """Altura que a legenda ocupa quebrada na largura da figura. Folga de propósito: o PowerPoint quebra
    por palavra, e errar pra menos joga o texto em cima do rodapé."""
    if not texto:
        return 0
    por_linha = max(1, int((largura / 12700 - 14.4) / (_CORPO_LEGENDA * 0.55)))  # 14,4 pt = margens da caixa
    linhas = 0
    for paragrafo in texto.split("\n"):
        linhas, ocupado = linhas + 1, 0
        for palavra in paragrafo.split():
            if ocupado and ocupado + 1 + len(palavra) > por_linha:
                linhas, ocupado = linhas + 1, 0
            ocupado += len(palavra) + (1 if ocupado else 0)
    return int(linhas * _CORPO_LEGENDA * 1.2 * 12700) + 100000


def _caber(larg_px, alt_px, larg_max, alt_max):
    escala = min(larg_max / larg_px, alt_max / alt_px)
    return int(larg_px * escala), int(alt_px * escala)


def _contorno(slide, x, y, w, h):
    forma = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Emu(x), Emu(y), Emu(max(w, 1)), Emu(max(h, 1)))
    forma.fill.background()
    forma.line.color.rgb = VERMELHO
    forma.line.width = Pt(2.25)
    forma.shadow.inherit = False


def _dimensionar(imagens, largura_quadro, altura_max):
    """Tamanho de cada figura (e do seu zoom) e a largura total ocupada."""
    prontas = []
    for imagem in imagens:
        dados, wpx, hpx = preparar_imagem(imagem["dados"])
        pw, ph = _caber(wpx, hpx, largura_quadro, altura_max)
        zoom = imagem.get("zoom")
        zw = zh = 0
        if zoom:
            x0, y0, x1, y1 = zoom
            zw, zh = _caber(wpx * (x1 - x0), hpx * (y1 - y0), largura_quadro, altura_max)
        prontas.append((imagem, dados, pw, ph, zw, zh))

    folga_zoom = _FOLGA * 3  # espaço para a seta entre a imagem e o recorte
    total = sum(pw + (zw + folga_zoom if zw else 0) for _, _, pw, _, zw, _ in prontas)
    total += _FOLGA * (len(prontas) - 1)
    if total > _LARGURA:  # a seta pode estourar a largura; encolhe só as figuras
        fixo = _FOLGA * (len(prontas) - 1) + folga_zoom * sum(1 for p in prontas if p[4])
        fator = (_LARGURA - fixo) / (total - fixo)
        prontas = [(i, d, int(pw * fator), int(ph * fator), int(zw * fator), int(zh * fator))
                   for i, d, pw, ph, zw, zh in prontas]
        total = _LARGURA
    return prontas, total


def _desenhar_imagens(slide, imagens, topo, fundo):
    if not imagens:
        return
    quadros = sum(2 if i.get("zoom") else 1 for i in imagens)
    largura_quadro = (_LARGURA - _FOLGA * (quadros - 1)) // quadros
    folga_zoom = _FOLGA * 3

    # a altura da legenda depende da largura da figura, que depende da altura que sobra: ajusta em voltas
    reserva = 0
    while True:
        altura_max = max(fundo - topo - reserva, _ALTURA_MINIMA)
        prontas, total = _dimensionar(imagens, largura_quadro, altura_max)
        precisa = max(_altura_legenda(_limpar(imagem.get("legenda")), pw + (zw + folga_zoom if zw else 0))
                      for imagem, _, pw, _, zw, _ in prontas)
        if precisa <= reserva:
            break
        if altura_max == _ALTURA_MINIMA:
            reserva = precisa
            break
        reserva = precisa

    x = _MARGEM + (_LARGURA - total) // 2
    for imagem, dados, pw, ph, zw, zh in prontas:
        y = topo + (altura_max - ph) // 2
        slide.shapes.add_picture(io.BytesIO(dados), Emu(x), Emu(y), Emu(pw), Emu(ph))
        marcas = list(imagem.get("destaques") or [])
        if imagem.get("zoom"):
            marcas.append(imagem["zoom"])
        for x0, y0, x1, y1 in marcas:
            _contorno(slide, x + int(pw * x0), y + int(ph * y0), int(pw * (x1 - x0)), int(ph * (y1 - y0)))
        largura_grupo = pw
        if zw:
            x0, y0, x1, y1 = imagem["zoom"]
            xz = x + pw + folga_zoom
            recorte = slide.shapes.add_picture(
                io.BytesIO(dados), Emu(xz), Emu(topo + (altura_max - zh) // 2), Emu(zw), Emu(zh))
            # recorte nativo do PowerPoint: dá pra reajustar depois no arquivo
            recorte.crop_left, recorte.crop_top = x0, y0
            recorte.crop_right, recorte.crop_bottom = 1 - x1, 1 - y1
            seta = slide.shapes.add_shape(
                MSO_SHAPE.RIGHT_ARROW, Emu(x + pw + _FOLGA // 2), Emu(topo + altura_max // 2 - _FOLGA // 2),
                Emu(folga_zoom - _FOLGA), Emu(_FOLGA))
            seta.fill.solid()
            seta.fill.fore_color.rgb = PRETO
            seta.line.fill.background()
            seta.shadow.inherit = False
            largura_grupo = pw + folga_zoom + zw
        legenda = _limpar(imagem.get("legenda"))
        if legenda:
            _caixa_texto(slide, x, topo + altura_max, largura_grupo, reserva, legenda, _CORPO_LEGENDA,
                         cor=PRETO, alinhamento=PP_ALIGN.CENTER)
        x += largura_grupo + _FOLGA


def _clonar_fundo(prs, modelo):
    """Novo slide com a mesma decoração (SVGs) do slide de achado do modelo."""
    slide = prs.slides.add_slide(modelo.slide_layout)
    for forma in list(slide.shapes):
        forma._element.getparent().remove(forma._element)
    for forma in modelo.shapes:
        elemento = copy.deepcopy(forma._element)
        for no in elemento.iter():
            for atributo in (qn("r:embed"), qn("r:link")):
                rid = no.get(atributo)
                if rid:
                    rel = modelo.part.rels[rid]
                    no.set(atributo, slide.part.relate_to(rel.target_part, rel.reltype))
        slide.shapes._spTree.append(elemento)
    return slide


def _preencher_capa(slide, capa: dict):
    _caixa_texto(slide, 382000, 1850000, 11310000, 1500000,
                 f"PRESTADOR – {_limpar(capa.get('prestador'))}", 36, ancora=MSO_ANCHOR.BOTTOM)
    linhas = []
    documento = _limpar(capa.get("documento"))
    if documento:
        linhas.append(f"{rotulo_documento(documento)} – {documento}")
    local = " – ".join(v for v in (_limpar(capa.get("cidade")), _limpar(capa.get("uf"))) if v)
    if local:
        linhas.append(local)
    if linhas:
        _caixa_texto(slide, 382000, 3850000, 11310000, 1200000, "\n".join(linhas), 30)
    mes = _limpar(capa.get("mes"))
    if mes:
        _caixa_texto(slide, 39600, 6245000, 12110000, 460000, mes, 24, alinhamento=PP_ALIGN.CENTER, negrito=True)


def textos_extras(achado: dict) -> list:
    return [t for t in (_limpar(e.get("texto")) for e in achado.get("extras") or []) if t]


def _slide_complementar(prs, modelo, achado, texto):
    slide = _clonar_fundo(prs, modelo)
    _caixa_texto(slide, 337000, 187000, 11000000, 585000, titulo_achado(achado), 30)
    _caixa_texto(slide, _MARGEM, _TOPO_TEXTO, _LARGURA, _FUNDO - _TOPO_TEXTO, texto,
                 20 if len(texto) <= 600 else 16, cor=PRETO, alinhamento=PP_ALIGN.CENTER,
                 entrelinha=1.5 if len(texto) <= 350 else 1.15, ancora=MSO_ANCHOR.MIDDLE)


def gerar_pptx(capa: dict, achados: list, modelo: bytes = None) -> bytes:
    prs = Presentation(io.BytesIO(modelo) if modelo else str(MODELO))
    if len(prs.slides) != 3:
        raise ValueError("o modelo precisa ter 3 slides: capa, fundo do achado e fechamento")
    slide_capa, slide_modelo, _fechamento = prs.slides[0], prs.slides[1], prs.slides[2]
    _preencher_capa(slide_capa, capa)

    for achado in achados:
        texto = texto_achado(achado)
        so_texto = bool(achado.get("imagens_separadas") and achado.get("imagens"))
        # sozinho no slide, o texto pode usar corpo maior e a altura toda
        tamanho = (20 if so_texto else 16) if len(texto) <= 600 else (16 if so_texto else 13)
        entrelinha = 1.5 if len(texto) <= 350 else 1.15
        link = _limpar(achado.get("link"))
        altura_limite = _FUNDO - _TOPO_TEXTO - (_ALTURA_LINK if link else 0) if so_texto else 3000000
        altura = min(_altura_texto(texto, tamanho, entrelinha), altura_limite)
        for leva_texto, pagina in paginas_do_achado(achado):
            slide = _clonar_fundo(prs, slide_modelo)
            _caixa_texto(slide, 337000, 187000, 11000000, 585000, titulo_achado(achado), 30)
            if texto and leva_texto:
                # sozinho no slide, o texto fica no centro da área entre o título e o link/rodapé
                _caixa_texto(slide, _MARGEM, _TOPO_TEXTO, _LARGURA, altura_limite if so_texto else altura,
                             texto, tamanho, cor=PRETO, entrelinha=entrelinha,
                             alinhamento=PP_ALIGN.CENTER if so_texto else PP_ALIGN.JUSTIFY,
                             ancora=MSO_ANCHOR.MIDDLE if so_texto else MSO_ANCHOR.TOP)
            link_aqui = link if leva_texto else ""
            fundo = _FUNDO - (_ALTURA_LINK if link_aqui else 0)
            topo = _TOPO_TEXTO + (altura + 80000 if leva_texto else 0)
            _desenhar_imagens(slide, pagina, topo, fundo)
            if link_aqui:
                endereco = link if link.lower().startswith(("http://", "https://")) else None
                _caixa_texto(slide, _MARGEM, fundo, _LARGURA, _ALTURA_LINK, link, 12,
                             alinhamento=PP_ALIGN.CENTER, link=endereco)

        for extra in textos_extras(achado):
            _slide_complementar(prs, slide_modelo, achado, extra)

    # o slide de fundo era só molde; o fechamento vai pro fim
    lista = prs.slides._sldIdLst
    ids = list(lista)
    molde, fechamento = ids[1], ids[2]
    lista.remove(fechamento)
    lista.append(fechamento)
    prs.part.drop_rel(molde.rId)
    lista.remove(molde)

    saida = io.BytesIO()
    prs.save(saida)
    return saida.getvalue()
