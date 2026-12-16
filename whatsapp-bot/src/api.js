// Cliente da API interna do Mecanify (rede do docker, sempre com X-Bot-Key).
export function criarApi({ url, chave, timeoutMs = 30_000 }) {
  async function post(caminho, corpo) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    try {
      const resp = await fetch(`${url}${caminho}`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Bot-Key": chave },
        body: JSON.stringify(corpo),
        signal: ctrl.signal,
      });
      const json = resp.ok ? await resp.json() : null;
      return { status: resp.status, ok: resp.ok, json };
    } finally {
      clearTimeout(timer);
    }
  }

  return {
    /** 'ok' (com a decisão), 'erro_servidor' (timeout, rede ou 5xx: avisar quem escreveu) ou 'recusado' (4xx: só log). */
    async enviarEvento(payload) {
      try {
        const r = await post("/api/v1/bot/evento", payload);
        if (r.ok) return { tipo: "ok", decisao: r.json };
        return r.status >= 500 ? { tipo: "erro_servidor", status: r.status } : { tipo: "recusado", status: r.status };
      } catch (erro) {
        return { tipo: "erro_servidor", erro: String(erro?.name || erro) };
      }
    },
    async enviarAlerta(tipo, detalhe) {
      try {
        await post("/api/v1/bot/alerta", { tipo, detalhe: detalhe?.slice(0, 500) });
      } catch {
        /* a própria API fora do ar: o log do container é o que sobra */
      }
    },
  };
}
