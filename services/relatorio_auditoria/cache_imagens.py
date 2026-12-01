"""Cache, na memória do servidor, das imagens do rascunho -- para não baixar do Supabase o que já passou
por aqui. A cada sessão nova (F5, reconexão, outra aba) o rascunho é restaurado; sem cache, todas as
imagens desciam de novo, e o banco já travou por cota de egress.

Uma imagem nunca muda de conteúdo sob o mesmo id (girar ou espelhar gera id novo), então não há o que
invalidar. A chave leva o usuário: um não alcança imagem de outro."""
import threading
from collections import OrderedDict

import streamlit as st

LIMITE_BYTES = 150 * 1024 * 1024


class CacheImagens:
    """Guarda até `limite` bytes, descartando o que foi usado há mais tempo."""

    def __init__(self, limite: int = LIMITE_BYTES):
        self.limite = limite
        self.total = 0
        self._itens = OrderedDict()
        self._trava = threading.Lock()  # o mesmo objeto atende todas as sessões

    def guardar(self, usuario: str, imagem_id: str, dados: bytes) -> None:
        if len(dados) > self.limite:
            return
        with self._trava:
            anterior = self._itens.pop((usuario, imagem_id), None)
            self.total -= len(anterior or b"")
            self._itens[(usuario, imagem_id)] = dados
            self.total += len(dados)
            while self.total > self.limite:
                _, velho = self._itens.popitem(last=False)
                self.total -= len(velho)

    def obter(self, usuario: str, imagem_id: str):
        with self._trava:
            dados = self._itens.get((usuario, imagem_id))
            if dados is not None:
                self._itens.move_to_end((usuario, imagem_id))
            return dados

    def esquecer(self, usuario: str, imagem_id: str = None) -> None:
        """Uma imagem, ou todas as do usuário (relatório apagado não fica na memória)."""
        with self._trava:
            chaves = [k for k in self._itens if k[0] == usuario and imagem_id in (None, k[1])]
            for chave in chaves:
                self.total -= len(self._itens.pop(chave))


@st.cache_resource(show_spinner=False)
def cache_de_imagens() -> CacheImagens:
    return CacheImagens()


def imagens_do_rascunho(db, usuario: str, ids: list, cache: CacheImagens) -> dict:
    """{id: bytes} das imagens pedidas, buscando no banco só as que não estão em memória."""
    achadas = {i: cache.obter(usuario, i) for i in ids}
    faltam = [i for i, dados in achadas.items() if dados is None]
    if faltam:
        for imagem_id, dados in db.carregar_imagens_rascunho(usuario, faltam).items():
            cache.guardar(usuario, imagem_id, dados)
            achadas[imagem_id] = dados
    return {i: dados for i, dados in achadas.items() if dados is not None}
