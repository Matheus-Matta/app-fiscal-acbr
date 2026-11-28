"""Várias notas ao mesmo tempo (app/pool.py): uma lenta na SEFAZ não segura as outras."""
import threading
import time

import pytest

from app import sefaz
from app.modelos import Emitir
from app.pool import PoolAcbrLib


class Lenta:
    """Instância de mentira: cada emissão demora `segundos`."""

    def __init__(self, segundos, abertas):
        self.segundos, self.abertas = segundos, abertas

    def emitir(self, pedido):
        self.abertas.append(pedido)
        time.sleep(self.segundos)
        return {"situacao": "autorizada", "referencia": pedido}


def _em_paralelo(pool, pedidos):
    resultados, erros = {}, {}

    def uma(p):
        try:
            resultados[p] = pool.emitir(p)
        except sefaz.FalhaFiscal as erro:
            erros[p] = erro

    threads = [threading.Thread(target=uma, args=(p,)) for p in pedidos]
    inicio = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return resultados, erros, time.monotonic() - inicio


def test_quatro_notas_andam_juntas():
    abertas = []
    pool = PoolAcbrLib(lambda: Lenta(0.4, abertas), quantidade=4, espera=5)
    resultados, erros, levou = _em_paralelo(pool, ["a", "b", "c", "d"])
    assert not erros and sorted(resultados) == ["a", "b", "c", "d"]
    assert levou < 1.0, f"em fila levaria 1,6 s; levou {levou:.2f}"


def test_a_quinta_espera_uma_via_liberar():
    pool = PoolAcbrLib(lambda: Lenta(0.3, []), quantidade=4, espera=5)
    resultados, erros, levou = _em_paralelo(pool, list("abcde"))
    assert not erros and len(resultados) == 5
    assert 0.55 < levou < 1.2


def test_todas_ocupadas_alem_da_espera_responde_ocupado_sem_enviar():
    abertas = []
    pool = PoolAcbrLib(lambda: Lenta(0.6, abertas), quantidade=2, espera=0.1)
    _resultados, erros, _ = _em_paralelo(pool, list("abc"))
    assert len(erros) == 1
    (erro,) = erros.values()
    assert erro.motivo == "comunicador_ocupado"
    assert len(abertas) == 2, "a recusada nem chegou à lib"


def test_instancia_volta_ao_pool_mesmo_com_erro():
    class Falha:
        def emitir(self, _pedido):
            raise sefaz.DocumentoInvalido("xml ruim", "documento_invalido")

    pool = PoolAcbrLib(Falha, quantidade=1, espera=0.1)
    for _ in range(3):
        with pytest.raises(sefaz.DocumentoInvalido):
            pool.emitir("x")


def test_timeout_por_chamada_no_contrato():
    base = {"ini": "x", "uf": "RJ", "cnpj": "11222333000181"}
    assert Emitir.model_validate(base).timeout == 0
    assert Emitir.model_validate({**base, "timeout": 6}).timeout == 6
    with pytest.raises(ValueError):
        Emitir.model_validate({**base, "timeout": 120})


def test_health_confere_o_token_na_mesma_chamada_no_local(api_local):
    assert api_local.get("/health").json()["token"] == "ok"
    api_local.headers["Authorization"] = "Bearer errado"
    assert api_local.get("/health").json()["token"] == "invalido"
    api_local.headers.pop("Authorization")
    assert "token" not in api_local.get("/health").json(), "sem token: o health de sempre"
