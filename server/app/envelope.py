"""O certificado A1 que chega do StarChef cifrado para ESTE comunicador (modo local).

Cada instalação tem uma chave X25519 própria (`identidade.bin`, na pasta de dados, cifrada com a chave do cofre). O
StarChef Desktop pede a pública (`/v1/config/identidade`) e a manda ao StarChef, que devolve o A1 e a senha num
envelope que só esta chave abre. O desktop só repassa o envelope (`/v1/config/emitente-envelope`): o arquivo e a senha
nunca passam abertos pelo PDV.

A construção é a do HPKE em modo base (RFC 9180), com as mesmas peças: X25519, HKDF-SHA256 e AES-256-GCM. A chave do
envelope sai de `HKDF(X25519(efêmera, nossa), salt = efêmera || nossa, info = INFO)`. Os metadados (CNPJ, configuração,
terminal, validade e id) vão às claras, mas autenticados (AAD): nada é trocado sem a abertura falhar. Envelope vencido,
de outra versão ou já usado é recusado. O id usado fica guardado até vencer.

O envelope vem ASSINADO pelo StarChef (Ed25519): só vale o que uma das chaves de confiança assinou — a do StarChef, que
vem aqui (`CHAVES_DO_STARCHEF`), ou outras em `ACBR_STARCHEF_CHAVES` (pública crua em base64, separadas por vírgula).

Troca em duas etapas (doc 10 do StarChef Desktop, seção 5): `preparar` abre, confere o certificado (senha, validade,
CNPJ) e guarda um candidato, sem mexer no que está em uso; `ativar` grava o candidato no emitente; `descartar` joga
fora. O candidato fica cifrado na pasta de dados por até 1 hora.
"""
import base64
import binascii
import hashlib
import json
import os
import threading
import time
import uuid

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app import certificados, configuracao, modelos, sefaz

ALGORITMO = "x25519-hkdf-sha256-aes256gcm-v1"
INFO = b"starchef-a1-envelope-v1"
#: O StarChef fecha o envelope para 10 minutos; mais que 1 hora não é envelope de verdade.
VALIDADE_MAXIMA = 3600
#: Relógio de PC de loja erra minutos: folga nos dois sentidos. O que impede repetir é o id guardado, não o relógio.
FOLGA_DO_RELOGIO = 900
#: A chave pública do StarChef que assina os envelopes (a privada é STARCHEF_A1_ENVELOPE_KEY no servidor do StarChef).
CHAVES_DO_STARCHEF = ("MAroExEwNXnuAVRDoe2WTf4QbwFNBKWpCaXLQ8hSgBY=",)
_PREFIXO_DA_ASSINATURA = b"starchef-a1-envelope-assinatura-v1\n"
#: Quanto um candidato preparado espera ser ativado.
VALIDADE_DO_CANDIDATO = 3600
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


def _confiaveis():
    extras = [x.strip() for x in os.environ.get("ACBR_STARCHEF_CHAVES", "").split(",") if x.strip()]
    chaves = []
    for texto in (*CHAVES_DO_STARCHEF, *extras):
        try:
            chaves.append(Ed25519PublicKey.from_public_bytes(base64.b64decode(texto, validate=True)))
        except (binascii.Error, ValueError):
            pass
    return chaves


def _assinado_pelo_starchef(envelope):
    assinatura = envelope.get("assinatura")
    if not isinstance(assinatura, str):
        return False
    try:
        bruta = base64.b64decode(assinatura, validate=True)
    except (binascii.Error, ValueError):
        return False
    texto = _PREFIXO_DA_ASSINATURA + aad({k: v for k, v in envelope.items() if k != "assinatura"})
    for chave in _confiaveis():
        try:
            chave.verify(bruta, texto)
            return True
        except InvalidSignature:
            continue
    return False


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
    if not _assinado_pelo_starchef(envelope):
        _recusar("sem a assinatura do StarChef (ou assinado por outra chave)")
    meta = envelope.get("meta")
    if not isinstance(meta, dict) or not all(isinstance(meta.get(k), str) and meta.get(k) for k in ("cnpj", "id")):
        _recusar("sem CNPJ ou identificação")
    expira_em = meta.get("expira_em")
    if type(expira_em) is not int or expira_em + FOLGA_DO_RELOGIO <= agora:
        _recusar("vencido (peça o certificado de novo ao StarChef; confira a hora deste computador)")
    if expira_em - agora > VALIDADE_MAXIMA + FOLGA_DO_RELOGIO:
        _recusar("validade longa demais (confira a hora deste computador)")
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
        _marcar_usado(meta["id"], expira_em + FOLGA_DO_RELOGIO, agora)  # guardado até passar a folga
    if not isinstance(claro, dict) or not isinstance(claro.get("pfx_base64"), str) or not claro["pfx_base64"]:
        _recusar("sem o certificado")
    return meta, {"pfx_base64": claro["pfx_base64"], "senha": str(claro.get("senha") or "")}


# ── troca em duas etapas ─────────────────────────────────────────────────────
def _candidatos():
    return configuracao.pasta() / "candidatos"


def _arquivo_do_candidato(id_):
    return _candidatos() / f"{uuid.UUID(id_)}.bin"


def _aad_do_candidato(id_):
    return b"acbr-candidato-v1:" + id_.encode()


def preparar(pedido: modelos.EnvelopeA1, agora=None):
    """Abre o envelope, confere o certificado e guarda o candidato. O emitente em uso não muda."""
    agora = time.time() if agora is None else agora
    meta, certificado = abrir(pedido.envelope, agora)
    emitente = modelos.Emitente(cnpj=meta["cnpj"], certificado=modelos.Certificado(**certificado))
    # As mesmas recusas da gravação comum (senha, validade, CNPJ do certificado), antes de qualquer troca.
    certificados.conferir(modelos.Contexto(cnpj=emitente.cnpj, certificado=emitente.certificado), exigir=True)
    id_ = str(uuid.uuid4())
    nonce = os.urandom(12)
    claro = json.dumps({"cnpj": emitente.cnpj, "certificado": certificado, "em": int(agora)}).encode()
    with _trava:
        pasta = _candidatos()
        for velho in pasta.glob("*.bin") if pasta.exists() else []:
            try:
                if agora - velho.stat().st_mtime > VALIDADE_DO_CANDIDATO:
                    velho.unlink()
            except OSError:
                pass
        cifrado = AESGCM(configuracao._chave()).encrypt(nonce, claro, _aad_do_candidato(id_))
        configuracao._gravar(_arquivo_do_candidato(id_), _CABECALHO + nonce + cifrado)
    sha256 = hashlib.sha256(base64.b64decode(certificado["pfx_base64"])).hexdigest()
    return {"candidato": id_, "cnpj": emitente.cnpj, "sha256": sha256,
            "certificado": certificados.descrever(certificado["pfx_base64"], certificado["senha"])}


def _ler_candidato(id_, agora):
    try:
        arquivo = _arquivo_do_candidato(id_)
    except ValueError:
        _recusar("candidato inválido")
    if not arquivo.exists() or agora - arquivo.stat().st_mtime > VALIDADE_DO_CANDIDATO:
        _recusar("candidato não encontrado ou vencido (prepare de novo)")
    bruto = arquivo.read_bytes()
    try:
        nonce, cifrado = bruto[len(_CABECALHO):len(_CABECALHO) + 12], bruto[len(_CABECALHO) + 12:]
        return arquivo, json.loads(AESGCM(configuracao._chave()).decrypt(nonce, cifrado, _aad_do_candidato(id_)))
    except (InvalidTag, ValueError):
        _recusar("candidato ilegível (prepare de novo)")


def ativar(pedido: modelos.Candidato, agora=None):
    """Grava o candidato preparado no emitente (com as conferências de sempre) e o apaga."""
    agora = time.time() if agora is None else agora
    with _trava:
        arquivo, dados = _ler_candidato(pedido.candidato, agora)
    emitente = modelos.Emitente(cnpj=dados["cnpj"], certificado=modelos.Certificado(**dados["certificado"]))
    resumo = configuracao.salvar_emitente(emitente)
    arquivo.unlink(missing_ok=True)
    return {**resumo, "sha256": hashlib.sha256(base64.b64decode(dados["certificado"]["pfx_base64"])).hexdigest()}


def descartar(pedido: modelos.Candidato):
    try:
        _arquivo_do_candidato(pedido.candidato).unlink(missing_ok=True)
    except ValueError:
        pass
    return {"descartado": True}


def importar(pedido: modelos.EnvelopeA1):
    """Preparar e ativar de uma vez (o PDV de antes da troca em duas etapas)."""
    return ativar(modelos.Candidato(candidato=preparar(pedido)["candidato"]))
