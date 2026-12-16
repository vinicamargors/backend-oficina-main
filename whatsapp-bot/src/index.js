import http from "node:http";
import makeWASocket, { Browsers, DisconnectReason, downloadMediaMessage, useMultiFileAuthState } from "@whiskeysockets/baileys";
import pino from "pino";
import { criarApi } from "./api.js";
import { extrairConteudo, jidSuportado, MAX_MIDIA_BYTES, resolverTelefone } from "./extrair.js";
import { criarFila } from "./fila.js";

const API_URL = process.env.MECANIFY_API_URL || "http://api:8000";
const BOT_KEY = process.env.BOT_API_KEY;
const BOT_NUMERO = (process.env.BOT_NUMERO || "").replace(/\D/g, ""); // número do chip, para o código de pareamento
const AUTH_DIR = process.env.AUTH_DIR || "/data/auth";
const PORTA = Number(process.env.PORT || 3000);

const log = pino({ level: process.env.LOG_LEVEL || "info" });
if (!BOT_KEY) {
  log.fatal("BOT_API_KEY não definida");
  process.exit(1);
}

const api = criarApi({ url: API_URL, chave: BOT_KEY });
const enfileirar = criarFila();
const saude = { estado: "iniciando", conectado: false, desde: null };
const ultimoAvisoErro = new Map(); // jid → quando respondemos "não consegui processar" (no máx 1 por minuto)
let atrasoReconexao = 5_000;
let timerAlertaQueda = null;
let pedidoPareamento = false;

const fim = (jid) => `…${String(jid).split("@")[0].slice(-4)}`; // nunca loga o número inteiro

// ---------------------------------------------------------------- mensagem recebida
async function processar(sock, msg) {
  const { key } = msg;
  const telefone = await resolverTelefone(sock, key);
  if (!telefone) {
    log.warn({ jid: fim(key.remoteJid) }, "lid_sem_pn");
    return;
  }
  const conteudo = extrairConteudo(msg.message);
  if (!conteudo) return;

  const responder = (texto) => sock.sendMessage(key.remoteJid, { text: texto });
  const grande = () => responder("Arquivo muito grande, manda até 5 MB.");

  let midia_base64 = null;
  if (conteudo.tipo !== "texto") {
    if (conteudo.tamanho > MAX_MIDIA_BYTES) return grande();
    const buf = await downloadMediaMessage(msg, "buffer", {}, { logger: log, reuploadRequest: sock.updateMediaMessage });
    if (buf.length > MAX_MIDIA_BYTES) return grande();
    midia_base64 = buf.toString("base64");
  }

  const r = await api.enviarEvento({
    wamid: key.id,
    telefone,
    tipo: conteudo.tipo,
    texto: conteudo.texto,
    midia_base64,
    midia_mimetype: conteudo.mimetype ?? null,
    timestamp_epoch: Number(msg.messageTimestamp) || Math.floor(Date.now() / 1000),
  });

  if (r.tipo === "ok" && r.decisao?.acao === "responder" && r.decisao.texto) {
    await sock.readMessages([key]); // só quando o bot responde: quem não é do bot nunca fica com "lida"
    await responder(r.decisao.texto);
  } else if (r.tipo === "erro_servidor") {
    log.error({ jid: fim(key.remoteJid), ...r }, "api_indisponivel");
    const agora = Date.now();
    if (agora - (ultimoAvisoErro.get(key.remoteJid) ?? 0) > 60_000) {
      ultimoAvisoErro.set(key.remoteJid, agora);
      await responder("⚠️ Não consegui processar agora, manda de novo em 1 minuto.");
    }
  } else if (r.tipo === "recusado") {
    log.error({ status: r.status }, "api_recusou_evento"); // 403 = BOT_API_KEY diferente da API
  }
}

// ---------------------------------------------------------------- conexão
async function iniciar() {
  const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);
  const sock = makeWASocket({
    auth: state,
    logger: pino({ level: "warn" }),
    browser: Browsers.appropriate("Mecanify Bot"),
    markOnlineOnConnect: false,
    syncFullHistory: false,
  });

  sock.ev.on("creds.update", saveCreds);

  sock.ev.on("connection.update", async ({ connection, lastDisconnect, qr }) => {
    if (qr && !state.creds.registered && !pedidoPareamento) {
      if (!BOT_NUMERO) {
        log.error("Sem sessão e sem BOT_NUMERO: defina BOT_NUMERO (só dígitos, com 55) para gerar o código de pareamento.");
      } else {
        pedidoPareamento = true;
        try {
          const codigo = await sock.requestPairingCode(BOT_NUMERO);
          log.warn(`CÓDIGO DE PAREAMENTO: ${codigo} — no celular do chip: Aparelhos conectados > Conectar com número de telefone.`);
        } catch (erro) {
          pedidoPareamento = false;
          log.error({ erro: String(erro) }, "falha ao pedir o código de pareamento");
        }
      }
    }

    if (connection === "open") {
      Object.assign(saude, { estado: "conectado", conectado: true, desde: new Date().toISOString() });
      atrasoReconexao = 5_000;
      pedidoPareamento = false;
      clearTimeout(timerAlertaQueda);
      timerAlertaQueda = null;
      log.info("whatsapp conectado");
    }

    if (connection === "close") {
      const codigo = lastDisconnect?.error?.output?.statusCode;
      saude.conectado = false;
      if (codigo === DisconnectReason.loggedOut) {
        // O WhatsApp derrubou a sessão: reconectar não adianta, é preciso parear de novo (RUNBOOK).
        saude.estado = "deslogado";
        clearTimeout(timerAlertaQueda);
        log.error("sessão encerrada pelo WhatsApp (logged out)");
        await api.enviarAlerta("logged_out", `status ${codigo}`);
        return;
      }
      saude.estado = "reconectando";
      timerAlertaQueda ??= setTimeout(() => api.enviarAlerta("reconectando_ha_10min", `último status ${codigo ?? "?"}`), 10 * 60_000);
      log.warn({ status: codigo, em_ms: atrasoReconexao }, "conexão caiu; reconectando");
      setTimeout(() => iniciar().catch((e) => log.error({ erro: String(e) }, "falha ao reiniciar")), atrasoReconexao);
      atrasoReconexao = Math.min(atrasoReconexao * 2, 60_000);
    }
  });

  sock.ev.on("messages.upsert", ({ messages, type }) => {
    if (type !== "notify") return;
    for (const msg of messages) {
      const jid = msg.key.remoteJid;
      if (msg.key.fromMe || !jidSuportado(jid)) continue; // fromMe: o chip é só do bot, o que sai dele não interessa
      enfileirar(jid, () => processar(sock, msg)).catch((erro) => log.error({ jid: fim(jid), erro: String(erro) }, "falha ao processar mensagem"));
    }
  });
}

// ---------------------------------------------------------------- saúde (rede interna) e encerramento
http
  .createServer((req, res) => {
    const ok = req.url === "/health";
    res.writeHead(ok ? 200 : 404, { "Content-Type": "application/json" });
    res.end(ok ? JSON.stringify(saude) : "{}");
  })
  .listen(PORTA, "0.0.0.0");

for (const sinal of ["SIGTERM", "SIGINT"]) process.on(sinal, () => process.exit(0));
process.on("unhandledRejection", (erro) => log.error({ erro: String(erro) }, "unhandledRejection"));

iniciar().catch((erro) => {
  log.fatal({ erro: String(erro) }, "não foi possível iniciar");
  process.exit(1);
});
