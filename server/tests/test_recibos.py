"""O recibo durável da emissão (`app/recibos.py`): a resposta fica até o PDV confirmar que gravou."""
import os
import time

from tests.test_configuracao import _emitir, _gravar


def test_resposta_da_emissao_fica_guardada_cifrada_ate_o_pdv_confirmar(api_local, tmp_path):
    _gravar(api_local, certificado=None)
    corpo = _emitir(api_local).json()
    assert corpo["situacao"] == "autorizada"
    chave = corpo["chave"]

    # a resposta se perdeu: o PDV pede o recibo pela chave que já tinha gravado
    r = api_local.post("/v1/nfe/recibo", json={"chave": chave}).json()
    assert (r["recibo"], r["situacao"], r["chave"], r["xml"]) == (True, "autorizada", chave, corpo["xml"])
    arquivos = list((tmp_path / "dados" / "recibos").glob("*.bin"))
    assert len(arquivos) == 1 and corpo["xml"].encode() not in arquivos[0].read_bytes(), "cifrado no disco"

    assert api_local.post("/v1/nfe/recibo/confirmar", json={"chaves": [chave]}).json() == {"confirmados": 1}
    assert api_local.post("/v1/nfe/recibo", json={"chave": chave}).json() == {"situacao": "sem_recibo", "recibo": True}


def test_recibo_velho_sai_sozinho_e_chave_sem_recibo_responde_sem_recibo(api_local, tmp_path):
    from app import recibos

    _gravar(api_local, certificado=None)
    velha = _emitir(api_local).json()["chave"]
    for arquivo in (tmp_path / "dados" / "recibos").glob("*.bin"):
        antigo = time.time() - recibos.GUARDAR - 60
        os.utime(arquivo, (antigo, antigo))
    recibos.guardar({"situacao": "autorizada", "chave": "2" * 44})  # a próxima gravação limpa o que passou de 7 dias
    assert api_local.post("/v1/nfe/recibo", json={"chave": velha}).json()["situacao"] == "sem_recibo"
    assert api_local.post("/v1/nfe/recibo", json={"chave": "1" * 44}).json()["situacao"] == "sem_recibo"


def test_na_nuvem_nada_e_guardado_e_a_rota_nao_existe(api):
    assert api.post("/v1/nfe/recibo", json={"chave": "1" * 44}).status_code == 404
