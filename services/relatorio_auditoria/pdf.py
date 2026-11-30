"""PDF do relatório, desenhado a partir do próprio .pptx gerado (o servidor não tem PowerPoint).

Cobre o que o relatório usa: imagem (PNG, JPEG ou SVG, com recorte), caixa de texto com um estilo por
parágrafo, retângulo de destaque e seta. Outro tipo de elemento, que só viria de um modelo novo, dá erro
em vez de sumir calado. O texto sai em Liberation Sans, que tem as mesmas medidas da Arial; o que ela
não tem vem da fonte reserva em assets/fontes.
"""
import io
from functools import lru_cache
from pathlib import Path

from fontTools.ttLib import TTFont
from fpdf import FPDF
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.dml import MSO_COLOR_TYPE, MSO_FILL
from pptx.enum.shapes import MSO_SHAPE, MSO_SHAPE_TYPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn

_ALINHAMENTO = {PP_ALIGN.CENTER: "C", PP_ALIGN.RIGHT: "R", PP_ALIGN.JUSTIFY: "J"}
_PRETO = RGBColor(0, 0, 0)
FONTES = Path(__file__).resolve().parents[2] / "assets" / "fontes"
# (família, arquivo normal, arquivo negrito): a primeira é a do texto, as demais completam os símbolos
_FAMILIAS = (("sans", "LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf"),
             ("simbolos", "DejaVuSans.ttf", "DejaVuSans-Bold.ttf"))
_TROCAS = str.maketrans({"\t": "    ", "\x0b": "\n"})


def _pt(emu) -> float:
    return emu / 12700


@lru_cache(maxsize=1)
def _desenhaveis() -> frozenset:
    codigos = set()
    for _, arquivo, _ in _FAMILIAS:
        with TTFont(FONTES / arquivo) as fonte:
            codigos |= set(fonte.getBestCmap())
    return frozenset(codigos)


def _texto_pdf(texto: str) -> str:
    """Caractere que nenhuma fonte desenha vira "?": sumir calado seria pior."""
    tem = _desenhaveis()
    return "".join(c if c == "\n" or ord(c) in tem else "?" for c in texto.translate(_TROCAS))


def _carregar_fontes(pdf):
    for familia, normal, negrito in _FAMILIAS:
        pdf.add_font(familia, "", FONTES / normal)
        pdf.add_font(familia, "B", FONTES / negrito)
    pdf.set_fallback_fonts([familia for familia, _, _ in _FAMILIAS[1:]], exact_match=False)


def _cor(formato) -> tuple:
    return tuple(formato.rgb if formato.type == MSO_COLOR_TYPE.RGB else _PRETO)


def _imagem(pdf, slide, forma, x, y, w, h):
    refs = {no.tag: no.get(qn("r:embed")) for no in forma._element.iter() if no.get(qn("r:embed"))}
    svg = next((rid for tag, rid in refs.items() if tag.endswith("}svgBlip")), None)
    rid = svg or next(iter(refs.values()))
    dados = slide.part.rels[rid].target_part.blob
    cortes = (forma.crop_left, forma.crop_top, forma.crop_right, forma.crop_bottom)
    if not svg and any(cortes):
        with Image.open(io.BytesIO(dados)) as original:
            larg, alt = original.size
            recorte = original.crop((round(larg * cortes[0]), round(alt * cortes[1]),
                                     round(larg * (1 - cortes[2])), round(alt * (1 - cortes[3]))))
            saida = io.BytesIO()
            recorte.save(saida, "PNG")
            dados = saida.getvalue()
    pdf.image(io.BytesIO(dados), x=x, y=y, w=w, h=h)


def _paragrafos(pdf, quadro) -> list:
    """[(texto, estilo, tamanho, cor, alinhamento, altura da linha, link)]"""
    prontos = []
    for paragrafo in quadro.paragraphs:
        trecho = paragrafo.runs[0] if paragrafo.runs else None
        tamanho = trecho.font.size.pt if trecho is not None and trecho.font.size else 18
        entrelinha = paragrafo.line_spacing if isinstance(paragrafo.line_spacing, float) else 1.0
        prontos.append((
            _texto_pdf(paragrafo.text), "B" if trecho is not None and trecho.font.bold else "", tamanho,
            _cor(trecho.font.color) if trecho is not None else tuple(_PRETO),
            _ALINHAMENTO.get(paragrafo.alignment, "L"), tamanho * 1.2 * entrelinha,
            trecho.hyperlink.address if trecho is not None else None,
        ))
    return prontos


def _texto(pdf, forma, x, y, w, h):
    quadro = forma.text_frame
    esquerda, direita = _pt(quadro.margin_left), _pt(quadro.margin_right)
    cima, baixo = _pt(quadro.margin_top), _pt(quadro.margin_bottom)
    largura = max(w - esquerda - direita, 1)
    blocos = []
    for texto, estilo, tamanho, cor, alinhamento, altura, link in _paragrafos(pdf, quadro):
        pdf.set_font("sans", estilo, tamanho)
        larg, esq = largura, x + esquerda
        if quadro.word_wrap is False:  # caixa sem quebra: cresce a partir do alinhamento
            larg = max(largura, pdf.get_string_width(texto) + 1)
            sobra = larg - largura
            esq -= sobra / 2 if alinhamento == "C" else sobra if alinhamento == "R" else 0
        linhas = pdf.multi_cell(larg, altura, texto, align=alinhamento, dry_run=True, output="LINES") or [""]
        blocos.append((texto, estilo, tamanho, cor, alinhamento, altura, link, esq, larg, len(linhas) * altura))

    total = sum(bloco[-1] for bloco in blocos)
    topo = y + cima
    if quadro.vertical_anchor == MSO_ANCHOR.MIDDLE:
        topo = y + cima + (h - cima - baixo - total) / 2
    elif quadro.vertical_anchor == MSO_ANCHOR.BOTTOM:
        topo = y + h - baixo - total
    for texto, estilo, tamanho, cor, alinhamento, altura, link, esq, larg, ocupa in blocos:
        if texto:
            pdf.set_font("sans", estilo + ("U" if link else ""), tamanho)
            pdf.set_text_color(*cor)
            pdf.set_xy(esq, topo)
            pdf.multi_cell(larg, altura, texto, align=alinhamento)
            if link:
                pdf.link(esq, topo, larg, ocupa, link)
        topo += ocupa


def _desenho(pdf, forma, x, y, w, h):
    preenchida = forma.fill.type == MSO_FILL.SOLID
    if preenchida:
        pdf.set_fill_color(*_cor(forma.fill.fore_color))
    contorno = not preenchida
    if contorno:
        pdf.set_draw_color(*_cor(forma.line.color))
        pdf.set_line_width(_pt(forma.line.width or 12700))
    estilo = "F" if preenchida else "D"
    if forma.auto_shape_type == MSO_SHAPE.RECTANGLE:
        pdf.rect(x, y, w, h, style=estilo)
    elif forma.auto_shape_type == MSO_SHAPE.RIGHT_ARROW:
        ponta = min(h / 2, w)  # proporções padrão da seta do PowerPoint
        base = x + w - ponta
        pdf.polygon([(x, y + h / 4), (base, y + h / 4), (base, y), (x + w, y + h / 2), (base, y + h),
                     (base, y + h * 3 / 4), (x, y + h * 3 / 4)], style=estilo)
    else:
        raise ValueError(f"o PDF não sabe desenhar a forma \"{forma.name}\" do modelo")


def pptx_para_pdf(dados: bytes) -> bytes:
    prs = Presentation(io.BytesIO(dados))
    pagina = (_pt(prs.slide_width), _pt(prs.slide_height))
    pdf = FPDF(unit="pt", format=pagina)
    _carregar_fontes(pdf)
    pdf.set_auto_page_break(False)
    pdf.set_margin(0)
    pdf.c_margin = 0  # as margens da caixa vêm do próprio slide
    for slide in prs.slides:
        pdf.add_page()
        for forma in slide.shapes:
            caixa = (_pt(forma.left), _pt(forma.top), _pt(forma.width), _pt(forma.height))
            if forma.shape_type == MSO_SHAPE_TYPE.PICTURE:
                _imagem(pdf, slide, forma, *caixa)
            elif forma.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE:
                _desenho(pdf, forma, *caixa)
            elif forma.shape_type == MSO_SHAPE_TYPE.TEXT_BOX:
                _texto(pdf, forma, *caixa)
            else:
                raise ValueError(f"o PDF não sabe desenhar o elemento \"{forma.name}\" do modelo")
    return bytes(pdf.output())
