// node --test src/main/  — a atualização do próprio Comunicador (atualizacao.js), sem Electron.
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { test } = require('node:test');

const { alvoDaTroca, baixar, lerSomas, maisNova, procurar, roteiro } = require('./atualizacao');

const sha = (texto) => crypto.createHash('sha256').update(texto).digest('hex');
const SOMAS = [
  `${'a'.repeat(64)}  ComunicadorFiscal-1.3.0-x86_64.AppImage`,
  `${'b'.repeat(64)}  ComunicadorFiscal-1.3.0.exe`,
].join('\n');
const respostaDeTexto = (texto, status = 200) => new Response(texto, { status });

test('versões: só X.Y.Z maior conta', () => {
  assert.equal(maisNova('1.3.0', '1.2.9'), true);
  assert.equal(maisNova('1.10.0', '1.9.0'), true);
  assert.equal(maisNova('1.2.0', '1.2.0'), false);
  assert.equal(maisNova('2.0', '1.0.0'), false);
});

test('SHA256SUMS: o arquivo de cada sistema, com a versão pelo nome', () => {
  assert.deepEqual(lerSomas(SOMAS, 'win32'), { versao: '1.3.0', nome: 'ComunicadorFiscal-1.3.0.exe', sha256: 'b'.repeat(64) });
  assert.equal(lerSomas(SOMAS, 'linux').nome, 'ComunicadorFiscal-1.3.0-x86_64.AppImage');
  assert.equal(lerSomas('lixo', 'win32'), null);
});

test('troca só o app empacotado num arquivo só: o .exe portátil ou o AppImage', () => {
  assert.equal(alvoDaTroca('win32', { PORTABLE_EXECUTABLE_FILE: 'D:\\pdv\\ComunicadorFiscal-1.2.0.exe' }, true), 'D:\\pdv\\ComunicadorFiscal-1.2.0.exe');
  assert.equal(alvoDaTroca('linux', { APPIMAGE: '/home/caixa/ComunicadorFiscal.AppImage' }, true), '/home/caixa/ComunicadorFiscal.AppImage');
  assert.equal(alvoDaTroca('win32', {}, true), null, 'sem o portátil (descompactado à mão): desligada');
  assert.equal(alvoDaTroca('win32', { PORTABLE_EXECUTABLE_FILE: 'D:\\x.exe' }, false), null, 'desenvolvimento: desligada');
});

test('procurar: uma leitura do SHA256SUMS da última release; mais nova devolve o link do arquivo', async () => {
  const pedidos = [];
  const buscar = async (url) => { pedidos.push(url); return respostaDeTexto(SOMAS); };
  const nova = await procurar({ versao: '1.2.0', plataforma: 'win32', buscar });
  assert.deepEqual(pedidos, ['https://github.com/Matheus-Matta/app-fiscal-acbr/releases/latest/download/SHA256SUMS.txt']);
  assert.equal(nova.url, 'https://github.com/Matheus-Matta/app-fiscal-acbr/releases/download/v1.3.0/ComunicadorFiscal-1.3.0.exe');
  assert.equal(await procurar({ versao: '1.3.0', plataforma: 'win32', buscar }), null);
  await assert.rejects(procurar({ versao: '1.2.0', plataforma: 'win32', buscar: async () => respostaDeTexto('', 404) }), /404/);
});

test('baixar: confere o SHA-256; errado é apagado e recusado', async () => {
  const pasta = fs.mkdtempSync(path.join(os.tmpdir(), 'atualizacao-'));
  const conteudo = 'executavel novo';
  const destino = path.join(pasta, 'novo.exe');
  const vistos = [];
  await baixar({ url: 'https://x/novo.exe', sha256: sha(conteudo) }, destino, {
    buscar: async () => new Response(conteudo, { headers: { 'content-length': String(conteudo.length) } }),
    progresso: (p) => vistos.push(p),
  });
  assert.equal(fs.readFileSync(destino, 'utf8'), conteudo);
  assert.equal(vistos.at(-1), 1);
  const errado = path.join(pasta, 'errado.exe');
  await assert.rejects(baixar({ url: 'https://x/e', sha256: 'c'.repeat(64) }, errado, { buscar: async () => new Response('outro') }), /não confere/);
  assert.deepEqual(fs.readdirSync(pasta).sort(), ['novo.exe'], 'nada do errado fica');
  fs.rmSync(pasta, { recursive: true, force: true });
});

test('roteiro do Linux: espera o app, troca o AppImage pelo mv (atômico) e abre de novo', () => {
  const r = roteiro({ plataforma: 'linux', alvo: "/home/a b/Com'unicador.AppImage", novo: '/tmp/u/novo', pid: 7, pasta: '/tmp/u' });
  assert.deepEqual([r.comando, r.argumentos], ['/bin/sh', ['/tmp/u/trocar-versao.sh']]);
  assert.match(r.texto, /kill -0 7[\s\S]*mv -f "\$alvo\.novo" "\$alvo"[\s\S]*nohup "\$alvo"/);
  assert.ok(r.texto.includes("'/home/a b/Com'\\''unicador.AppImage'"), 'aspas escapadas');
});

test('roteiro do Windows funciona de verdade: troca o MESMO arquivo e abre', { skip: process.platform !== 'win32' }, () => {
  const base = fs.mkdtempSync(path.join(os.tmpdir(), 'troca-comunicador-'));
  const pasta = path.join(base, 'atualizacao');
  fs.mkdirSync(pasta);
  const alvo = path.join(base, "Comunicador d'Ana.cmd");
  const novo = path.join(pasta, 'novo.cmd');
  const marca = path.join(base, 'abriu.txt');
  fs.writeFileSync(alvo, '@echo velho\r\n');
  // "executável" de mentira: o novo marca que foi aberto
  fs.writeFileSync(novo, `@echo novo> "${marca}"\r\n`);
  const r = roteiro({ plataforma: 'win32', alvo, novo, pid: 999999, pasta });
  fs.writeFileSync(r.arquivo, r.texto);
  execFileSync(r.comando, r.argumentos.filter((a) => a !== '-WindowStyle' && a !== 'Hidden'), { stdio: 'ignore', timeout: 120_000, cwd: base });
  for (let i = 0; i < 50 && !fs.existsSync(marca); i++) execFileSync('powershell.exe', ['-NoProfile', '-Command', 'Start-Sleep -Milliseconds 100']);
  assert.ok(fs.readFileSync(alvo, 'utf8').includes('novo'), 'o mesmo arquivo, com o conteúdo novo');
  assert.equal(fs.existsSync(novo), false, 'o baixado sai da pasta de atualização');
  assert.ok(fs.existsSync(marca), 'abriu a versão nova');
  assert.deepEqual(fs.readdirSync(base).sort(), ["Comunicador d'Ana.cmd", 'abriu.txt', 'atualizacao'], 'nada ao lado');
  fs.rmSync(base, { recursive: true, force: true });
});
