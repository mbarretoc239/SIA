"""Girar e espelhar uma imagem do achado, levando junto as marcas de destaque e zoom."""
import io
import uuid

from PIL import Image

# operação -> (transposição do Pillow, como a caixa (x0, y0, x1, y1) em fração da imagem se move)
OPERACOES = {
    "girar": (Image.Transpose.ROTATE_270,  # 90 graus no sentido horário
              lambda x0, y0, x1, y1: (1 - y1, x0, 1 - y0, x1)),
    "espelhar": (Image.Transpose.FLIP_LEFT_RIGHT,
                 lambda x0, y0, x1, y1: (1 - x1, y0, 1 - x0, y1)),
}


def transformar_imagem(imagem: dict, operacao: str) -> None:
    """Altera a imagem no lugar. Ela ganha um id novo: o rascunho grava cada id uma vez só, e o cache
    de imagens conta com o conteúdo de um id nunca mudar."""
    transposicao, mover = OPERACOES[operacao]
    with Image.open(io.BytesIO(imagem["dados"])) as original:
        formato = original.format
        nova = original.transpose(transposicao)
    saida = io.BytesIO()
    if formato == "JPEG":
        nova.save(saida, "JPEG", quality=95)
    else:
        nova.save(saida, "PNG")
    imagem["dados"] = saida.getvalue()
    imagem["id"] = uuid.uuid4().hex[:8]
    imagem["destaques"] = [mover(*caixa) for caixa in imagem["destaques"]]
    imagem["zoom"] = mover(*imagem["zoom"]) if imagem["zoom"] else None
