// Atualização do próprio Comunicador, sem baixar nada à mão. Sem Electron aqui: testável.
//
// A release mais nova no GitHub publica o .exe portátil (Windows), o AppImage (Linux) e o
// SHA256SUMS.txt. Uma leitura só desse arquivo diz a versão (pelo nome do arquivo) e o hash
// que o download precisa ter. A confiança vem do https do GitHub e do SHA-256 — como na ACBrLib
// (server/app/instalador.py) e no PDV do StarChef.
//
// A troca é do MESMO arquivo que a loja abre (atalho, "iniciar com o sistema" e caminho não
// mudam): o .exe portátil (PORTABLE_EXECUTABLE_FILE) ou o AppImage (APPIMAGE). Um roteiro à
// parte espera o app fechar, copia por cima e abre de novo; se a cópia falhar, abre o antigo.
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { Readable, Transform } = require('node:stream');
const { pipeline } = require('node:stream/promises');

const REPOSITORIO = 'Matheus-Matta/app-fiscal-acbr';
const SOMAS = `https://github.com/${REPOSITORIO}/releases/latest/download/SHA256SUMS.txt`;
const MAXIMO = 600 * 1024 * 1024;
const VERSAO = /^(\d{1,4})\.(\d{1,4})\.(\d{1,4})$/;

function maisNova(a, b) {
  const x = VERSAO.exec(a);
  const y = VERSAO.exec(b);
  if (!x || !y) return false;
  for (let i = 1; i <= 3; i++) if (Number(x[i]) !== Number(y[i])) return Number(x[i]) > Number(y[i]);
  return false;
}

/** O arquivo desta plataforma no SHA256SUMS.txt: `{ versao, nome, sha256 }` ou null. */
function lerSomas(texto, plataforma) {
  const padrao = plataforma === 'win32'
    ? /^ComunicadorFiscal-(\d+\.\d+\.\d+)\.exe$/
    : /^ComunicadorFiscal-(\d+\.\d+\.\d+)-x86_64\.AppImage$/;
  for (const linha of String(texto).split(/\r?\n/)) {
    const m = /^([0-9a-f]{64})\s+\*?(\S+)$/i.exec(linha.trim());
    const nome = m && padrao.exec(m[2]);
    if (nome) return { versao: nome[1], nome: m[2], sha256: m[1].toLowerCase() };
  }
  return null;
}

/** Qual arquivo trocar: só o app empacotado num arquivo só (o portátil ou o AppImage). */
function alvoDaTroca(plataforma, ambiente, empacotado) {
  if (!empacotado) return null;
  const alvo = plataforma === 'win32' ? ambiente.PORTABLE_EXECUTABLE_FILE : plataforma === 'linux' ? ambiente.APPIMAGE : '';
  // A regra de caminho do sistema de destino, não a de quem roda (os testes rodam os dois em qualquer sistema).
  const regra = plataforma === 'win32' ? path.win32 : path.posix;
  return alvo && regra.isAbsolute(alvo) ? alvo : null;
}

/** A versão mais nova, se for maior que a deste. `fetch` injetável (testes). */
async function procurar({ versao, plataforma, buscar = fetch }) {
  const resposta = await buscar(SOMAS, { redirect: 'follow', signal: AbortSignal.timeout(20_000) });
  if (!resposta.ok) throw new Error(`O GitHub respondeu ${resposta.status} ao procurar a atualização.`);
  const achado = lerSomas(await resposta.text(), plataforma);
  if (!achado) throw new Error('A versão mais nova não tem o arquivo deste sistema.');
  if (!maisNova(achado.versao, versao)) return null;
  return { ...achado, url: `https://github.com/${REPOSITORIO}/releases/download/v${achado.versao}/${achado.nome}` };
}

/** Baixa para `destino`, conferindo o SHA-256 no caminho. `progresso(0..1)`. Errado: apaga e recusa. */
async function baixar(arquivo, destino, { buscar = fetch, progresso = () => {} } = {}) {
  const resposta = await buscar(arquivo.url, { redirect: 'follow', signal: AbortSignal.timeout(30 * 60_000) });
  if (!resposta.ok || !resposta.body) throw new Error(`O download respondeu ${resposta.status}.`);
  const total = Number(resposta.headers.get('content-length')) || 0;
  if (total > MAXIMO) throw new Error('Arquivo da atualização grande demais.');
  fs.mkdirSync(path.dirname(destino), { recursive: true });
  const parcial = `${destino}.parcial`;
  const hash = crypto.createHash('sha256');
  let recebido = 0;
  const contar = new Transform({
    transform(pedaco, _codificacao, pronto) {
      recebido += pedaco.length;
      if (recebido > MAXIMO) return pronto(new Error('Arquivo da atualização grande demais.'));
      hash.update(pedaco);
      if (total) progresso(recebido / total);
      return pronto(null, pedaco);
    },
  });
  try {
    await pipeline(Readable.fromWeb(resposta.body), contar, fs.createWriteStream(parcial));
    if (hash.digest('hex') !== arquivo.sha256) throw new Error('O arquivo baixado não confere com o SHA-256 da versão: descartado.');
    fs.renameSync(parcial, destino);
  } catch (erro) {
    fs.rmSync(parcial, { force: true });
    throw erro;
  }
  if (process.platform !== 'win32') fs.chmodSync(destino, 0o755);
  return destino;
}

const ps = (texto) => `'${String(texto).replace(/'/g, "''")}'`;
const sh = (texto) => `'${String(texto).replace(/'/g, "'\\''")}'`;

/**
 * O roteiro que troca o arquivo depois que o app fecha. Windows: o .exe portátil fica preso
 * enquanto o app roda (e alguns segundos depois); tenta por até 60 s. Falhando, abre o antigo.
 */
function roteiro({ plataforma, alvo, novo, pid, pasta }) {
  if (plataforma === 'win32') {
    const texto = [
      "$ErrorActionPreference = 'SilentlyContinue'",
      `$alvo = ${ps(alvo)}; $novo = ${ps(novo)}`,
      `Set-Location -LiteralPath ${ps(pasta)}`,
      `Wait-Process -Id ${pid} -Timeout 120`,
      // O .exe portátil fica preso pelo lançador dele (e por qualquer cópia aberta do mesmo arquivo), não só pelo app:
      // espera todos saírem e, passados 30 s, encerra o que sobrou antes de trocar.
      "$doAlvo = { Get-Process | Where-Object { $_.Path -and $_.Path -ieq $alvo } }",
      'for ($i = 0; $i -lt 30 -and (& $doAlvo); $i++) { Start-Sleep -Seconds 1 }',
      '& $doAlvo | Stop-Process -Force',
      '$ok = $false',
      'for ($i = 0; $i -lt 60 -and -not $ok; $i++) { try { Copy-Item -LiteralPath $novo -Destination $alvo -Force -ErrorAction Stop; $ok = $true } catch { Start-Sleep -Seconds 1 } }',
      'Start-Process -FilePath $alvo',
      'if ($ok) { Remove-Item -LiteralPath $novo -Force }',
      '',
    ].join('\r\n');
    const arquivo = path.win32.join(pasta, 'trocar-versao.ps1');
    return { comando: 'powershell.exe', argumentos: ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-File', arquivo], arquivo, texto };
  }
  const texto = [
    '#!/bin/sh',
    `alvo=${sh(alvo)}; novo=${sh(novo)}`,
    `cd ${sh(pasta)}`,
    `while kill -0 ${pid} 2>/dev/null; do sleep 0.5; done`,
    // Ao lado do alvo e depois `mv`: a troca é atômica, nunca um AppImage pela metade.
    'if cp "$novo" "$alvo.novo" && chmod +x "$alvo.novo" && mv -f "$alvo.novo" "$alvo"; then rm -f "$novo"; else rm -f "$alvo.novo"; fi',
    'nohup "$alvo" >/dev/null 2>&1 &',
    '',
  ].join('\n');
  const arquivo = path.posix.join(pasta, 'trocar-versao.sh');
  return { comando: '/bin/sh', argumentos: [arquivo], arquivo, texto };
}

module.exports = { REPOSITORIO, SOMAS, alvoDaTroca, baixar, lerSomas, maisNova, procurar, roteiro };
