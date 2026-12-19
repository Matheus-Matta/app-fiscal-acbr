"""O A1 do StarChef cifrado para a chave deste comunicador (`app/envelope.py`), no modo local."""
import base64
import json
import os
import time
import uuid

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from tests.test_certificados import SENHA, _pfx

CNPJ = "11222333000181"
A1 = {"pfx_base64": base64.b64encode(_pfx()).decode(), "senha": SENHA}


@pytest.fixture
def api(api_local):
    return api_local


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
    return {"v": 1, "algoritmo": "x25519-hkdf-sha256-aes256gcm-v1", "meta": meta,
            "efemera": b64(efemera_crua), "nonce": b64(nonce), "dados": b64(dados)}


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
    (lambda e: e["meta"].update(cnpj="99888777000166"), "alterado no caminho"),
    (lambda e: e.update(dados=base64.b64encode(b"x" * 40).decode()), "alterado no caminho"),
    (lambda e: e["meta"].update(expira_em=int(time.time()) - 1), "vencido"),
    (lambda e: e["meta"].update(expira_em=int(time.time()) + 86400), "validade longa"),
    (lambda e: e.update(v=2), "formato"),
])
def test_envelope_mexido_vencido_ou_de_outra_versao_e_recusado(api, estrago, motivo):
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
