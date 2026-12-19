"""O certificado A1 que chega do StarChef cifrado para ESTE comunicador (modo local).

Cada instalação tem uma chave X25519 própria (`identidade.bin`, na pasta de dados, cifrada com a chave do cofre). O
StarChef Desktop pede a pública (`/v1/config/identidade`) e a manda ao StarChef, que devolve o A1 e a senha num
envelope que só esta chave abre. O desktop só repassa o envelope (`/v1/config/emitente-envelope`): o arquivo e a senha
nunca passam abertos pelo PDV.

A construção é a do HPKE em modo base (RFC 9180), com as mesmas peças: X25519, HKDF-SHA256 e AES-256-GCM. A chave do
envelope sai de `HKDF(X25519(efêmera, nossa), salt = efêmera || nossa, info = INFO)`. Os metadados (CNPJ, configuração,
terminal, validade e id) vão às claras, mas autenticados (AAD): nada é trocado sem a abertura falhar. Envelope vencido,
de outra versão ou já usado é recusado. O id usado fica guardado até vencer.
"""
import base64
import binascii
import json
import os
import threading
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app import configuracao, modelos, sefaz

ALGORITMO = "x25519-hkdf-sha256-aes256gcm-v1"
INFO = b"starchef-a1-envelope-v1"
#: O StarChef fecha o envelope para 10 minutos; mais que 1 hora não é envelope de verdade.
VALIDADE_MAXIMA = 3600
_CABECALHO = b"ACBRID01"
_AAD = b"acbr-identidade-v1"
_trava = threading.Lock()


def _arquivo():
    return configuracao.pasta() / "identidade.bin"


def _usados():
    return configuracao.pasta() / "envelopes-usados.json"


def _privada():
    """A chave desta instalação: lida do arquivo, ou criada na primeira vez (cifrada com a chave do cofre)."""
    chave = configuracao._chave()
    arquivo = _arquivo()
    if arquivo.exists():
        bruto = arquivo.read_bytes()
        try:
            if not bruto.startswith(_CABECALHO):
                raise ValueError("cabeçalho")
            nonce, cifrado = bruto[len(_CABECALHO):len(_CABECALHO) + 12], bruto[len(_CABECALHO) + 12:]
            return X25519PrivateKey.from_private_bytes(AESGCM(chave).decrypt(nonce, cifrado, _AAD))
        except (InvalidTag, ValueError):
            # A chave do cofre mudou: a identidade antiga não abre. Uma nova vale para os próximos envelopes.
            pass
    nova = X25519PrivateKey.generate()
    crua = nova.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    nonce = os.urandom(12)
    configuracao._gravar(arquivo, _CABECALHO + nonce + AESGCM(chave).encrypt(nonce, crua, _AAD))
    return nova


def _publica_crua(privada):
    return privada.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def identidade(_pedido=None):
    """A chave pública desta instalação (para o StarChef cifrar o A1 só para ela)."""
    with _trava:
        privada = _privada()
    return {"chave": base64.b64encode(_publica_crua(privada)).decode(), "algoritmo": ALGORITMO}


def aad(meta):
    """Os metadados autenticados: JSON canônico (chaves em ordem, sem espaços), o mesmo que o StarChef monta."""
    return json.dumps(meta, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _b64(valor, tamanho=None):
    try:
        bruto = base64.b64decode(str(valor), validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("base64") from None
    if tamanho is not None and len(bruto) != tamanho:
        raise ValueError("tamanho")
    return bruto


def _recusar(motivo):
    raise sefaz.FalhaDeConfiguracao(f"Envelope do certificado recusado: {motivo}.", "envelope_recusado")


def _marcar_usado(id_, expira_em, agora):
    arquivo = _usados()
    try:
        usados = json.loads(arquivo.read_text(encoding="utf-8")) if arquivo.exists() else {}
    except (OSError, ValueError):
        usados = {}
    usados = {k: v for k, v in usados.items() if isinstance(v, int) and v > agora}
    if id_ in usados:
        _recusar("este envelope já foi usado (peça o certificado de novo ao StarChef)")
    usados[id_] = expira_em
    configuracao._gravar(arquivo, json.dumps(usados).encode())


def abrir(envelope, agora=None):
    """Confere e abre o envelope. Devolve (metadados, {"pfx_base64", "senha"})."""
    agora = int(time.time() if agora is None else agora)
    if not isinstance(envelope, dict) or envelope.get("v") != 1 or envelope.get("algoritmo") != ALGORITMO:
        _recusar("formato ou versão desconhecidos")
    meta = envelope.get("meta")
    if not isinstance(meta, dict) or not all(isinstance(meta.get(k), str) and meta.get(k) for k in ("cnpj", "id")):
        _recusar("sem CNPJ ou identificação")
    expira_em = meta.get("expira_em")
    if type(expira_em) is not int or expira_em <= agora:
        _recusar("vencido (peça o certificado de novo ao StarChef)")
    if expira_em - agora > VALIDADE_MAXIMA:
        _recusar("validade longa demais")
    try:
        efemera = _b64(envelope.get("efemera"), 32)
        nonce = _b64(envelope.get("nonce"), 12)
        cifrado = _b64(envelope.get("dados"))
    except ValueError:
        _recusar("campos inválidos")
    with _trava:
        privada = _privada()
        nossa = _publica_crua(privada)
        try:
            segredo = privada.exchange(X25519PublicKey.from_public_bytes(efemera))
            chave = HKDF(algorithm=hashes.SHA256(), length=32, salt=efemera + nossa, info=INFO).derive(segredo)
            claro = json.loads(AESGCM(chave).decrypt(nonce, cifrado, aad(meta)))
        except (InvalidTag, ValueError):
            _recusar("não foi cifrado para este comunicador, ou foi alterado no caminho")
        _marcar_usado(meta["id"], expira_em, agora)
    if not isinstance(claro, dict) or not isinstance(claro.get("pfx_base64"), str) or not claro["pfx_base64"]:
        _recusar("sem o certificado")
    return meta, {"pfx_base64": claro["pfx_base64"], "senha": str(claro.get("senha") or "")}


def importar(pedido: modelos.EnvelopeA1):
    """Grava o A1 do envelope no emitente do CNPJ dele, com as mesmas conferências da gravação comum."""
    meta, certificado = abrir(pedido.envelope)
    return configuracao.salvar_emitente(modelos.Emitente(cnpj=meta["cnpj"], certificado=modelos.Certificado(**certificado)))
