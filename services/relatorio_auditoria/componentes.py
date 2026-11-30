"""Componentes de tela do relatório de auditoria: colar imagem (Ctrl+V) e marcar arrastando.

São componentes do próprio Streamlit (components.v2), sem pacote externo. Cada ação chega como um
"evento" com número único `n`, pra tela não aplicar o mesmo evento duas vezes num rerun.
"""
import base64
import io

import streamlit as st
from PIL import Image

_LADO_PREVIA_PX = 1400

_COLAR_JS = """
export default function ({ parentElement, setTriggerValue }) {
    if (parentElement.__colar) document.removeEventListener("paste", parentElement.__colar)

    const ler = (arquivo) => new Promise((ok, falha) => {
        const leitor = new FileReader()
        leitor.onload = () => ok(leitor.result)
        leitor.onerror = falha
        leitor.readAsDataURL(arquivo)
    })
    const colar = async (evento) => {
        const arquivos = [...(evento.clipboardData?.items || [])]
            .filter((item) => item.kind === "file" && item.type.startsWith("image/"))
            .map((item) => item.getAsFile())
        if (!arquivos.length) return          // texto segue colando normalmente
        evento.preventDefault()
        const imagens = await Promise.all(arquivos.map(ler))
        setTriggerValue("evento", { n: `${Date.now()}-${Math.random()}`, imagens })
    }
    parentElement.__colar = colar
    document.addEventListener("paste", colar)
    return () => document.removeEventListener("paste", colar)
}
"""

_COLAR_HTML = """
<div class="colar" tabindex="0">Copie a imagem e pressione <b>Ctrl+V</b> nesta tela</div>
"""

_COLAR_CSS = """
.colar {
    border: 1px dashed var(--st-border-color, #888); border-radius: 8px; padding: 14px;
    text-align: center; color: var(--st-text-color); font-family: var(--st-font); font-size: 14px;
}
.colar:focus { border-color: var(--st-primary-color); outline: none; }
"""

_MARCAR_HTML = """
<div class="editor">
    <div class="barra">
        <button type="button" data-modo="destaque">Destacar</button>
        <button type="button" data-modo="zoom">Zoom</button>
        <span>Arraste sobre a imagem. O &times; apaga a marca.</span>
        <button type="button" data-limpar>Limpar tudo</button>
    </div>
    <div class="area"><img draggable="false" alt=""><div class="marcas"></div></div>
</div>
"""

_MARCAR_CSS = """
.editor { font-family: var(--st-font); font-size: 13px; color: var(--st-text-color); }
.barra { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-bottom: 8px; }
.barra span { flex: 1; opacity: .7; }
button {
    background: transparent; color: var(--st-text-color); cursor: pointer; font: inherit;
    border: 1px solid var(--st-border-color, #888); border-radius: 6px; padding: 5px 12px;
}
button[aria-pressed="true"] { background: var(--st-primary-color); border-color: var(--st-primary-color); color: #fff; }
.area { position: relative; display: inline-block; max-width: 100%; cursor: crosshair; touch-action: none; user-select: none; }
.area img { display: block; max-width: 100%; max-height: 520px; }
.marcas { position: absolute; inset: 0; }
.marca { position: absolute; box-sizing: border-box; border: 3px solid #e01b24; pointer-events: none; }
.marca.zoom { border-style: dashed; }
.marca.nova { border-color: #ffcc00; }
.marca button {
    position: absolute; top: -11px; right: -11px; width: 22px; height: 22px; padding: 0; line-height: 18px;
    border-radius: 50%; background: #e01b24; border: 1px solid #fff; color: #fff; pointer-events: auto;
}
.marca em {
    position: absolute; left: 0; bottom: 0; background: #e01b24; color: #fff; font-style: normal;
    font-size: 11px; padding: 0 4px;
}
"""

_MARCAR_JS = """
export default function ({ data, parentElement, setTriggerValue }) {
    const editor = parentElement.querySelector(".editor")
    const area = editor.querySelector(".area")
    const img = area.querySelector("img")
    const camada = area.querySelector(".marcas")
    const enviar = (evento) => setTriggerValue("evento", { n: `${Date.now()}-${Math.random()}`, ...evento })

    if (img.getAttribute("src") !== data.src) img.src = data.src
    editor.dataset.modo = editor.dataset.modo || "destaque"
    const botoes = editor.querySelectorAll("[data-modo]")
    const pintar = () => botoes.forEach((b) => b.setAttribute("aria-pressed", b.dataset.modo === editor.dataset.modo))
    botoes.forEach((b) => { b.onclick = () => { editor.dataset.modo = b.dataset.modo; pintar() } })
    pintar()
    editor.querySelector("[data-limpar]").onclick = () => enviar({ tipo: "limpar" })

    const posicionar = (el, [x0, y0, x1, y1]) => Object.assign(el.style, {
        left: `${x0 * 100}%`, top: `${y0 * 100}%`, width: `${(x1 - x0) * 100}%`, height: `${(y1 - y0) * 100}%`,
    })
    camada.replaceChildren()
    const desenhar = (caixa, indice, zoom) => {
        const marca = document.createElement("div")
        marca.className = zoom ? "marca zoom" : "marca"
        posicionar(marca, caixa)
        if (zoom) marca.appendChild(document.createElement("em")).textContent = "zoom"
        const apagar = marca.appendChild(document.createElement("button"))
        apagar.type = "button"
        apagar.textContent = "\\u00d7"
        apagar.title = "Apagar esta marca"
        apagar.onpointerdown = (e) => e.stopPropagation()
        apagar.onclick = () => enviar({ tipo: "remover", indice })
        camada.appendChild(marca)
    }
    data.destaques.forEach((caixa, i) => desenhar(caixa, i, false))
    if (data.zoom) desenhar(data.zoom, -1, true)

    const ponto = (e) => {
        const r = img.getBoundingClientRect()
        const limitar = (v) => Math.min(1, Math.max(0, v))
        return [limitar((e.clientX - r.left) / r.width), limitar((e.clientY - r.top) / r.height)]
    }
    let inicio = null, nova = null
    const caixaAte = (e) => {
        const [x, y] = ponto(e)
        return [Math.min(inicio[0], x), Math.min(inicio[1], y), Math.max(inicio[0], x), Math.max(inicio[1], y)]
    }
    area.onpointerdown = (e) => {
        if (e.button !== 0) return
        e.preventDefault()
        area.setPointerCapture(e.pointerId)
        inicio = ponto(e)
        nova = camada.appendChild(document.createElement("div"))
        nova.className = "marca nova"
        posicionar(nova, [...inicio, ...inicio])
    }
    area.onpointermove = (e) => { if (inicio) posicionar(nova, caixaAte(e)) }
    area.onpointerup = (e) => {
        if (!inicio) return
        const caixa = caixaAte(e)
        inicio = null
        // clique sem arrastar não cria marca
        if (caixa[2] - caixa[0] < 0.02 || caixa[3] - caixa[1] < 0.02) { nova.remove(); return }
        enviar({ tipo: "marcar", modo: editor.dataset.modo, caixa })
    }
    area.onpointercancel = () => { if (inicio) { inicio = null; nova.remove() } }
}
"""

_montar = {}


def registrar() -> None:
    """Chamar uma vez por execução da tela, antes de usar os componentes: o registro vale pro servidor
    em execução, e registrar só na importação do módulo se perde se ele reiniciar."""
    _montar["colar"] = st.components.v2.component("ra_colar_imagem", html=_COLAR_HTML, css=_COLAR_CSS, js=_COLAR_JS)
    _montar["marcar"] = st.components.v2.component(
        "ra_marcar_imagem", html=_MARCAR_HTML, css=_MARCAR_CSS, js=_MARCAR_JS)


def imagens_coladas(chave: str):
    """(número do evento, [bytes]) quando o auditor cola imagens; senão None."""
    evento = _montar["colar"](key=chave, on_evento_change=lambda: None).evento
    if not evento:
        return None
    return evento["n"], [base64.b64decode(url.split(",", 1)[1]) for url in evento["imagens"]]


def _previa(dados: bytes) -> str:
    with Image.open(io.BytesIO(dados)) as imagem:
        imagem.thumbnail((_LADO_PREVIA_PX, _LADO_PREVIA_PX))
        saida = io.BytesIO()
        imagem.convert("RGB").save(saida, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(saida.getvalue()).decode("ascii")


def marcar_imagem(imagem: dict, chave: str):
    """Mostra a imagem com as marcas e devolve o evento do auditor (marcar, remover, limpar) ou None."""
    dados = {"src": _previa(imagem["dados"]), "destaques": [list(c) for c in imagem["destaques"]],
             "zoom": list(imagem["zoom"]) if imagem["zoom"] else None}
    return _montar["marcar"](key=chave, data=dados, on_evento_change=lambda: None).evento
