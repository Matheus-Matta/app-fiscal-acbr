"""O A1 do StarChef cifrado para a chave deste comunicador (`app/envelope.py`), no modo local."""
import base64
import json
import os
import time
import uuid

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from tests.test_certificados import SENHA, _pfx

CNPJ = "11222333000181"
A1 = {"pfx_base64": base64.b64encode(_pfx()).decode(), "senha": SENHA}


#: Faz o papel do StarChef: a chave que assina os envelopes dos testes (aceita por ACBR_STARCHEF_CHAVES).
STARCHEF = Ed25519PrivateKey.generate()
_PUBLICA = base64.b64encode(
    STARCHEF.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()


@pytest.fixture
def api(api_local, monkeypatch):
    monkeypatch.setenv("ACBR_STARCHEF_CHAVES", _PUBLICA)
    return api_local


def assinar(envelope, chave=STARCHEF):
    corpo = {k: v for k, v in envelope.items() if k != "assinatura"}
    canonico = json.dumps(corpo, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    texto = b"starchef-a1-envelope-assinatura-v1\n" + canonico
    return {**corpo, "assinatura": base64.b64encode(chave.sign(texto)).decode()}


def fechar(chave_b64, claro, **meta):
    """O que o StarChef faz (apps/invoices/envelope_do_certificado.py): X25519 + HKDF-SHA256 + AES-256-GCM."""
    meta = {"cnpj": CNPJ, "config": "cfg-1", "terminal": "inst-1", "expira_em": int(time.time()) + 600,
            "id": str(uuid.uuid4()), **meta}
    destino = base64.b64decode(chave_b64)
    efemera = X25519PrivateKey.generate()
    efemera_crua = efemera.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    segredo = efemera.exchange(X25519PublicKey.from_public_bytes(destino))
    chave = HKDF(algorithm=hashes.SHA256(), length=32, salt=efemera_crua + destino,
                 info=b"starchef-a1-envelope-v1").derive(segredo)
    nonce = os.urandom(12)
    aad = json.dumps(meta, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    dados = AESGCM(chave).encrypt(nonce, json.dumps(claro).encode(), aad)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return assinar({"v": 1, "algoritmo": "x25519-hkdf-sha256-aes256gcm-v1", "meta": meta,
                    "efemera": b64(efemera_crua), "nonce": b64(nonce), "dados": b64(dados)})


def _chave(api):
    r = api.post("/v1/config/identidade", json={})
    assert r.status_code == 200, r.json()
    return r.json()["chave"]


def _enviar(api, envelope):
    return api.post("/v1/config/emitente-envelope", json={"envelope": envelope})


def test_identidade_e_estavel_e_o_envelope_grava_o_a1_no_emitente(api):
    chave = _chave(api)
    assert len(base64.b64decode(chave)) == 32
    assert _chave(api) == chave, "a mesma instalação, a mesma chave"
    r = _enviar(api, fechar(chave, A1))
    assert r.status_code == 200, r.json()
    [emitente] = api.post("/v1/config/ler", json={}).json()["emitentes"]
    assert emitente["cnpj"] == CNPJ and emitente["certificado"]["presente"] is True


@pytest.mark.parametrize("estrago, motivo", [
    (lambda e: e["meta"].update(cnpj="99888777000166"), "assinatura do StarChef"),
    (lambda e: e.update(dados=base64.b64encode(b"x" * 40).decode()), "assinatura do StarChef"),
    (lambda e: e.pop("assinatura"), "assinatura do StarChef"),
    (lambda e: e.update(assinar(e, Ed25519PrivateKey.generate())), "assinatura do StarChef"),
    (lambda e: e.update(assinar({**e, "dados": base64.b64encode(b"x" * 40).decode()})), "alterado no caminho"),
    (lambda e: e.update(assinar({**e, "meta": {**e["meta"], "expira_em": int(time.time()) - 901}})), "vencido"),
    (lambda e: e.update(assinar({**e, "meta": {**e["meta"], "expira_em": int(time.time()) + 86400}})),
     "validade longa"),
    (lambda e: e.update(v=2), "formato"),
])
def test_envelope_mexido_vencido_sem_assinatura_ou_de_outra_versao_e_recusado(api, estrago, motivo):
    envelope = fechar(_chave(api), A1)
    estrago(envelope)
    r = _enviar(api, envelope)
    corpo = r.json()
    assert r.status_code == 500 and corpo["motivo"] == "envelope_recusado" and motivo in corpo["mensagem"], corpo
    assert api.post("/v1/config/ler", json={}).json()["emitentes"] == []


def test_envelope_de_outro_comunicador_ou_repetido_e_recusado(api):
    crua = X25519PrivateKey.generate().public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    outro = base64.b64encode(crua).decode()
    r = _enviar(api, fechar(outro, A1))
    assert r.status_code == 500 and "não foi cifrado para este comunicador" in r.json()["mensagem"]
    envelope = fechar(_chave(api), A1)
    assert _enviar(api, envelope).status_code == 200
    r = _enviar(api, envelope)
    assert r.status_code == 500 and "já foi usado" in r.json()["mensagem"]


def test_a_chave_desta_instalacao_fica_cifrada_no_disco(api, tmp_path):
    _chave(api)
    bruto = (tmp_path / "dados" / "identidade.bin").read_bytes()
    assert bruto.startswith(b"ACBRID01") and len(bruto) > 8 + 12 + 32


def test_em_duas_etapas_preparar_nao_mexe_no_emitente_ativar_grava_descartar_joga_fora(api):
    chave = _chave(api)
    r = api.post("/v1/config/preparar", json={"envelope": fechar(chave, A1)})
    assert r.status_code == 200, r.json()
    candidato = r.json()
    assert candidato["cnpj"] == CNPJ and candidato["certificado"]["presente"] is True
    assert len(candidato["sha256"]) == 64
    assert api.post("/v1/config/ler", json={}).json()["emitentes"] == [], "preparar não troca nada"
    r = api.post("/v1/config/ativar", json={"candidato": candidato["candidato"]})
    assert r.status_code == 200 and r.json()["sha256"] == candidato["sha256"]
    assert api.post("/v1/config/ler", json={}).json()["emitentes"][0]["certificado"]["presente"] is True
    assert api.post("/v1/config/ativar", json={"candidato": candidato["candidato"]}).status_code == 500, "ativado uma vez só"

    outro = api.post("/v1/config/preparar", json={"envelope": fechar(chave, A1)}).json()["candidato"]
    assert api.post("/v1/config/descartar", json={"candidato": outro}).json() == {"descartado": True}
    r = api.post("/v1/config/ativar", json={"candidato": outro})
    assert r.status_code == 500 and "não encontrado" in r.json()["mensagem"]


def test_preparar_recusa_certificado_ruim_sem_guardar_candidato(api, tmp_path):
    r = api.post("/v1/config/preparar", json={"envelope": fechar(_chave(api), {**A1, "senha": "errada"})})
    assert r.status_code == 500
    pasta = tmp_path / "dados" / "candidatos"
    assert not pasta.exists() or not list(pasta.glob("*.bin")), "nada guardado"


def test_relogio_do_pc_alguns_minutos_errado_nao_recusa_o_envelope(api):
    """O StarChef fecha para 10 min; o PC 12 min adiantado (envelope 'vencido' pelo relógio dele) ainda abre."""
    envelope = fechar(_chave(api), A1, expira_em=int(time.time()) - 120)
    assert _enviar(api, envelope).status_code == 200
