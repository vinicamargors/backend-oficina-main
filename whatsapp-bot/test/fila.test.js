import assert from "node:assert/strict";
import { test } from "node:test";
import { criarFila } from "../src/fila.js";

const dormir = (ms) => new Promise((r) => setTimeout(r, ms));

test("mesmo telefone: em ordem, uma de cada vez, mesmo que a anterior demore ou falhe", async () => {
  const enfileirar = criarFila();
  const saida = [];
  const a = enfileirar("1", async () => { await dormir(30); saida.push("a"); });
  const b = enfileirar("1", async () => { saida.push("b"); throw new Error("falhou"); });
  const c = enfileirar("1", async () => { saida.push("c"); });
  await a;
  await assert.rejects(b, /falhou/);
  await c;
  assert.deepEqual(saida, ["a", "b", "c"]);
});

test("telefones diferentes andam em paralelo", async () => {
  const enfileirar = criarFila();
  const saida = [];
  const lento = enfileirar("1", async () => { await dormir(40); saida.push("lento"); });
  const rapido = enfileirar("2", async () => { saida.push("rapido"); });
  await Promise.all([lento, rapido]);
  assert.deepEqual(saida, ["rapido", "lento"]);
});
