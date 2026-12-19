"""O contrato com o cliente (server/README.md, "Operações").

Os dados da emissão (CNPJ, UF, ambiente, modelo, fuso; regime e CST vão no INI)
chegam em toda chamada, nos dois modos. No modo local, só os segredos do emitente
(certificado A1 + senha e CSC) ficam guardados no comunicador (`configuracao.py`, o
que o desktop grava); na nuvem eles também vêm na chamada.
"""
import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

UF = Literal["AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS", "MT", "PA", "PB",
             "PE", "PI", "PR", "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO"]
#: 1 = produção, 2 = homologação.
Ambiente = Literal["1", "2"]
Modelo = Literal["55", "65"]
#: Doze posições alfanuméricas e dois dígitos: vale também para o CNPJ alfanumérico.
PADRAO_CNPJ = r"^[0-9A-Z]{12}[0-9]{2}$"
PADRAO_FUSO = r"^$|^[+-]\d{2}:\d{2}$"


def normalizar_cnpj(valor):
    """Só letras e dígitos, em maiúscula: "11.222.333/0001-81" vira "11222333000181"."""
    return re.sub(r"[^0-9A-Za-z]", "", str(valor or "")).upper()


class Certificado(BaseModel):
    pfx_base64: str = ""
    senha: str = ""


class Csc(BaseModel):
    id: str = ""
    token: str = ""


class Contexto(BaseModel):
    referencia: str = ""
    modelo: Modelo = "65"
    ambiente: Ambiente = "2"
    # Vazios: recusados na emissão (`main._dados_da_chamada`); no local, sem cnpj
    # vale o único emitente guardado.
    uf: UF | Literal[""] = ""
    cnpj: str = Field(default="", pattern=r"^$|" + PADRAO_CNPJ)
    # O fuso do dhEmi ("-03:00"). Vazio = vale o do sistema.
    fuso: str = Field(default="", pattern=PADRAO_FUSO)
    certificado: Certificado = Certificado()
    csc: Csc = Csc()
    # Quanto esperar a SEFAZ nesta chamada, em segundos. 0 = o do ACBrLib.ini (30 s). O caixa pede
    # menos na emissão: passado o tempo, a resposta é "incerto" e ele segue em contingência.
    timeout: int = Field(default=0, ge=0, le=60)

    _cnpj = field_validator("cnpj", mode="before")(normalizar_cnpj)


class Emitir(Contexto):
    ini: str = Field(min_length=1)
    tp_emis: Literal["1", "9"] = "1"  # "9" = só assina (contingência offline), não transmite


class Transmitir(Contexto):
    xml: str = Field(min_length=1)


class Consultar(Contexto):
    chave: str = Field(pattern=r"^\d{44}$")


class Cancelar(Contexto):
    chave: str = Field(pattern=r"^\d{44}$")
    protocolo: str = Field(min_length=1)
    # O limite da SEFAZ para o xJust do evento de cancelamento.
    justificativa: str = Field(min_length=15, max_length=255)


class Inutilizar(Contexto):
    """Faixa de números que nunca viraram nota. `ano` é o da numeração, com dois dígitos."""

    ano: int = Field(ge=0, le=99)
    serie: int = Field(ge=0, le=999)
    numero_inicial: int = Field(ge=1, le=999_999_999)
    numero_final: int = Field(ge=1, le=999_999_999)
    justificativa: str = Field(min_length=15, max_length=255)

    @model_validator(mode="after")
    def _faixa(self):
        # Mil por pedido é o limite da SEFAZ; faixa invertida inutilizaria o que ninguém pediu.
        if not 0 <= self.numero_final - self.numero_inicial < 1000:
            raise ValueError("faixa inválida")
        return self


# ── configuração guardada ────────────────────────────────────────────────────
class Emitente(BaseModel):
    """O que o desktop grava: só os segredos, pelo CNPJ. `certificado`/`csc` ausentes = mantém o guardado.

    UF, ambiente, modelo e fuso não se gravam: vêm em cada chamada.
    """

    cnpj: str = Field(pattern=PADRAO_CNPJ)
    certificado: Certificado | None = None
    csc: Csc | None = None

    _cnpj = field_validator("cnpj", mode="before")(normalizar_cnpj)


class Recibo(BaseModel):
    """A chave de acesso da nota cujo recibo o PDV quer."""

    chave: str = Field(pattern=r"^[0-9A-Z]{44}$")


class ConfirmarRecibos(BaseModel):
    chaves: list[str] = Field(max_length=500)


class EnvelopeA1(BaseModel):
    """O A1 cifrado pelo StarChef para a chave deste comunicador (`envelope.py`)."""

    envelope: dict


class Candidato(BaseModel):
    """O certificado preparado (`envelope.preparar`) a ativar ou descartar."""

    candidato: str = Field(pattern=r"^[0-9a-f-]{36}$")


class RemoverEmitente(BaseModel):
    cnpj: str = Field(pattern=PADRAO_CNPJ)

    _cnpj = field_validator("cnpj", mode="before")(normalizar_cnpj)


class TrocarToken(BaseModel):
    """Vazio: o comunicador gera um."""

    token: str = ""


class InstalarLib(BaseModel):
    """Vazios: o pacote configurado no ambiente (ACBRLIB_PACOTE_URL/ACBRLIB_SO_SHA256)."""

    url: str = ""
    sha256: str = ""


class Vazio(BaseModel):
    pass
