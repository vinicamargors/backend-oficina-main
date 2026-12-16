import { normalizeMessageContent } from "@whiskeysockets/baileys";

export const MAX_MIDIA_BYTES = 5 * 1024 * 1024;

const digitos = (jid) => jid.split("@")[0].split(":")[0].replace(/\D/g, "");

/** Só conversa 1-a-1: grupos, status, canais e listas de transmissão ficam de fora. */
export const jidSuportado = (jid) => typeof jid === "string" && (jid.endsWith("@s.whatsapp.net") || jid.endsWith("@lid"));

/**
 * Telefone (só dígitos) de quem escreveu, ou null.
 * O WhatsApp está trocando o número por um LID (123456789@lid): usa o número alternativo que vem na mensagem
 * ou o mapa LID→número do Baileys. Sem número real, null (o chamador ignora e registra `lid_sem_pn`).
 */
export async function resolverTelefone(sock, key) {
  for (const jid of [key.remoteJid, key.remoteJidAlt]) {
    if (jid?.endsWith("@s.whatsapp.net")) return digitos(jid);
  }
  if (key.remoteJid?.endsWith("@lid")) {
    try {
      const pn = await sock.signalRepository?.lidMapping?.getPNForLID(key.remoteJid);
      if (pn?.endsWith("@s.whatsapp.net")) return digitos(pn);
    } catch {
      /* sem mapa: cai no null */
    }
  }
  return null;
}

/** { tipo: 'texto'|'audio'|'imagem', texto, mimetype, tamanho } ou null para o que o bot não trata (figurinha, vídeo, localização...). */
export function extrairConteudo(message) {
  const m = normalizeMessageContent(message);
  if (!m) return null;
  const texto = m.conversation ?? m.extendedTextMessage?.text;
  if (texto) return { tipo: "texto", texto };
  if (m.audioMessage) {
    return { tipo: "audio", texto: null, mimetype: m.audioMessage.mimetype || "audio/ogg", tamanho: Number(m.audioMessage.fileLength) || 0 };
  }
  if (m.imageMessage) {
    return { tipo: "imagem", texto: m.imageMessage.caption || null, mimetype: m.imageMessage.mimetype || "image/jpeg", tamanho: Number(m.imageMessage.fileLength) || 0 };
  }
  return null;
}
