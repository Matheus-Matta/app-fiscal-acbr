"""O recibo durável da emissão (modo local; doc 10 do StarChef Desktop, seção 7.5).

A SEFAZ autorizou e a resposta não chegou ao PDV (o PDV caiu, a rede do próprio PC piscou, o tempo de espera do PDV
acabou um instante antes): sem isto, o PDV só podia consultar a SEFAZ — que devolve o protocolo, mas não o XML — e a
nota ficava "sem o XML neste terminal". Agora a resposta de cada emissão e transmissão (situação, protocolo, XML, QR
Code) fica guardada aqui, pela chave de acesso, cifrada com a chave do cofre, até o PDV dizer que gravou
(`/v1/nfe/recibo/confirmar`) ou por 7 dias. Antes de consultar a SEFAZ, o PDV pede o recibo (`/v1/nfe/recibo`).
"""
import hashlib
import json
import os
import threading
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app import configuracao

GUARDAR = 7 * 86400
SITUACOES = {"autorizada", "contingencia", "rejeitada", "denegada"}
_CABECALHO = b"ACBRREC1"
_trava = threading.Lock()


def _pasta():
    return configuracao.pasta() / "recibos"


def _arquivo(chave):
    return _pasta() / (hashlib.sha256(chave.encode()).hexdigest() + ".bin")


def _aad(chave):
    return b"acbr-recibo-v1:" + chave.encode()


def _limpar(agora):
    pasta = _pasta()
    if not pasta.exists():
        return
    for arquivo in pasta.glob("*.bin"):
        try:
            if agora - arquivo.stat().st_mtime > GUARDAR:
                arquivo.unlink()
        except OSError:
            pass


def guardar(resposta, agora=None):
    """Guarda a resposta de uma emissão que terminou (com chave e situação final). Nunca derruba a emissão."""
    if not isinstance(resposta, dict) or resposta.get("situacao") not in SITUACOES:
        return
    chave = str(resposta.get("chave") or "")
    if len(chave) != 44:
        return
    try:
        nonce = os.urandom(12)
        claro = json.dumps(resposta, ensure_ascii=False).encode()
        with _trava:
            cifrado = AESGCM(configuracao._chave()).encrypt(nonce, claro, _aad(chave))
            configuracao._gravar(_arquivo(chave), _CABECALHO + nonce + cifrado)
            _limpar(time.time() if agora is None else agora)
    except Exception:  # noqa: BLE001 — o recibo é uma garantia a mais; a resposta já está indo ao PDV
        import logging

        logging.getLogger("acbr.recibos").exception("recibo da chave %s não gravado", chave[-8:])


def ler(chave):
    """A resposta guardada desta chave, ou None."""
    arquivo = _arquivo(chave)
    if not arquivo.exists():
        return None
    bruto = arquivo.read_bytes()
    try:
        if not bruto.startswith(_CABECALHO):
            raise ValueError("cabeçalho")
        nonce, cifrado = bruto[len(_CABECALHO):len(_CABECALHO) + 12], bruto[len(_CABECALHO) + 12:]
        return json.loads(AESGCM(configuracao._chave()).decrypt(nonce, cifrado, _aad(chave)))
    except (InvalidTag, ValueError):
        return None


def confirmar(chaves):
    """O PDV gravou estas notas: os recibos saem. Devolve quantos saíram."""
    saiu = 0
    with _trava:
        for chave in chaves:
            try:
                _arquivo(chave).unlink()
                saiu += 1
            except FileNotFoundError:
                pass
    return saiu
