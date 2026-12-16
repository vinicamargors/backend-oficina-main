import assert from "node:assert/strict";
import { test } from "node:test";
import { extrairConteudo, jidSuportado, resolverTelefone } from "../src/extrair.js";

test("só conversa 1-a-1 (número ou LID)", () => {
  assert.equal(jidSuportado("5511999998888@s.whatsapp.net"), true);
  assert.equal(jidSuportado("123456789@lid"), true);
  for (const ruim of ["120363@g.us", "status@broadcast", "123@newsletter", "", undefined, null]) assert.equal(jidSuportado(ruim), false, String(ruim));
});

test("telefone: JID normal (tira o sufixo de dispositivo), LID com número alternativo, LID mapeado e LID sem número", async () => {
  const semMapa = {};
  assert.equal(await resolverTelefone(semMapa, { remoteJid: "5511999998888:12@s.whatsapp.net" }), "5511999998888");
  assert.equal(await resolverTelefone(semMapa, { remoteJid: "999@lid", remoteJidAlt: "5511999998888@s.whatsapp.net" }), "5511999998888");
  const comMapa = { signalRepository: { lidMapping: { getPNForLID: async () => "5511888887777@s.whatsapp.net" } } };
  assert.equal(await resolverTelefone(comMapa, { remoteJid: "999@lid" }), "5511888887777");
  assert.equal(await resolverTelefone(semMapa, { remoteJid: "999@lid" }), null);
  const quebrado = { signalRepository: { lidMapping: { getPNForLID: async () => { throw new Error("x"); } } } };
  assert.equal(await resolverTelefone(quebrado, { remoteJid: "999@lid" }), null);
});

test("conteúdo: texto, texto estendido, efêmera, áudio, imagem com legenda; o resto é ignorado", () => {
  assert.deepEqual(extrairConteudo({ conversation: "oi" }), { tipo: "texto", texto: "oi" });
  assert.equal(extrairConteudo({ extendedTextMessage: { text: "lança 4 óleo" } }).texto, "lança 4 óleo");
  assert.equal(extrairConteudo({ ephemeralMessage: { message: { conversation: "oi" } } }).texto, "oi");
  assert.deepEqual(extrairConteudo({ audioMessage: { mimetype: "audio/ogg; codecs=opus", fileLength: "1234" } }),
    { tipo: "audio", texto: null, mimetype: "audio/ogg; codecs=opus", tamanho: 1234 });
  const img = extrairConteudo({ imageMessage: { caption: "nota da 1239", fileLength: 99 } });
  assert.deepEqual([img.tipo, img.texto, img.mimetype, img.tamanho], ["imagem", "nota da 1239", "image/jpeg", 99]);
  assert.equal(extrairConteudo({ stickerMessage: {} }), null);
  assert.equal(extrairConteudo(undefined), null);
});
