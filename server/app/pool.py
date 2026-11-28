"""Várias notas ao mesmo tempo: N instâncias da ACBrLib (versão MT), uma por chamada.

A lib MT aceita vários handles no mesmo processo, cada um com a sua configuração
(certificado, CSC, UF, ambiente). Com um só, a nota que a SEFAZ demora a responder
segurava todas as outras (e a que esperasse mais que `ESPERA_TRAVA` voltava
"comunicador ocupado"). Aqui cada chamada pega uma instância livre e a devolve no
fim; com todas ocupadas, espera a primeira que liberar — até `ESPERA_TRAVA`.
"""
import os
import queue

from app import sefaz

#: Quantas notas andam ao mesmo tempo. Cada instância é um handle da lib (alguns MB).
INSTANCIAS = max(1, min(16, int(os.environ.get("ACBR_INSTANCIAS", "4"))))


class PoolAcbrLib:
    nome = "acbrlib"

    def __init__(self, criar, quantidade=INSTANCIAS, espera=None):
        from app.acbrlib import ESPERA_TRAVA

        self.espera = ESPERA_TRAVA if espera is None else espera
        self.livres = queue.Queue()
        # A primeira falha (lib corrompida, de outra arquitetura) sobe já: `motor.criar_motor` mostra o motivo.
        self.instancias = [criar() for _ in range(quantidade)]
        for instancia in self.instancias:
            self.livres.put(instancia)

    def __getattr__(self, nome):
        # O resto (caminho da lib, schemas…) é igual em todas: vale o da primeira.
        if nome.startswith("_") or "instancias" not in self.__dict__:
            raise AttributeError(nome)
        return getattr(self.instancias[0], nome)

    def _com_uma(self, operacao, pedido):
        try:
            instancia = self.livres.get(timeout=self.espera)
        except queue.Empty:
            raise sefaz.FalhaDeComunicacao(
                f"As {len(self.instancias)} vias do comunicador estão ocupadas com outras notas; "
                "esta nem foi enviada. Tente de novo.", "comunicador_ocupado") from None
        try:
            return getattr(instancia, operacao)(pedido)
        finally:
            self.livres.put(instancia)

    def status_servico(self, pedido):
        return self._com_uma("status_servico", pedido)

    def emitir(self, pedido):
        return self._com_uma("emitir", pedido)

    def transmitir(self, pedido):
        return self._com_uma("transmitir", pedido)

    def consultar(self, pedido):
        return self._com_uma("consultar", pedido)

    def cancelar(self, pedido):
        return self._com_uma("cancelar", pedido)

    def inutilizar(self, pedido):
        return self._com_uma("inutilizar", pedido)
