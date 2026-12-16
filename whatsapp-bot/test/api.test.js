import assert from "node:assert/strict";
import http from "node:http";
import { test } from "node:test";
import { criarApi } from "../src/api.js";

function servidor(tratar) {
  return new Promise((resolve) => {
    const srv = http.createServer((req, res) => tratar(req, res));
    srv.listen(0, "127.0.0.1", () => resolve({ srv, url: `http://127.0.0.1:${srv.address().port}` }));
  });
}

test("evento: 200 → ok com a decisão e X-Bot-Key; 5xx e timeout → erro_servidor (Node avisa); 4xx → recusado (só log)", async () => {
  let rota = "ok";
  let chaveRecebida;
  const { srv, url } = await servidor((req, res) => {
    chaveRecebida = req.headers["x-bot-key"];
    if (rota === "timeout") return; // nunca responde
    res.writeHead(rota === "ok" ? 200 : rota === "5xx" ? 503 : 403, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ acao: "responder", texto: "oi" }));
  });
  try {
    const api = criarApi({ url, chave: "segredo", timeoutMs: 150 });
    assert.deepEqual(await api.enviarEvento({ wamid: "w" }), { tipo: "ok", decisao: { acao: "responder", texto: "oi" } });
    assert.equal(chaveRecebida, "segredo");
    rota = "5xx";
    assert.equal((await api.enviarEvento({})).tipo, "erro_servidor");
    rota = "4xx";
    assert.deepEqual(await api.enviarEvento({}), { tipo: "recusado", status: 403 });
    rota = "timeout";
    assert.equal((await api.enviarEvento({})).tipo, "erro_servidor");
  } finally {
    srv.closeAllConnections();
    srv.close();
  }
  const fora = criarApi({ url: "http://127.0.0.1:1", chave: "x", timeoutMs: 150 });
  assert.equal((await fora.enviarEvento({})).tipo, "erro_servidor"); // API desligada
  await fora.enviarAlerta("logged_out", "x"); // não pode lançar
});
