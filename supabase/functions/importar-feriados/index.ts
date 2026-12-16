// Importa os feriados do Brasil para public.feriados_brasil. Agendada 1 vez por ano (pg_cron, 2 de janeiro).
// Porta de backend/scripts/importar_feriados_brasil.py: mesma fonte, mesma normalização, idempotente (upsert).
// Ano que a fonte ainda não publicou: nacionais calculados e estaduais/municipais projetados do ano anterior (coluna projetado);
// quando a fonte publicar, a próxima rodada apaga os projetados daquele ano e tipo e grava os reais.
// Autenticação própria: o cabeçalho x-cron-secret é conferido no banco (feriados_cron_ok), por isso verify_jwt = false.
// Publicada no projeto Supabase com verify_jwt desligado; esta cópia é o código-fonte versionado.
import { createClient } from "npm:@supabase/supabase-js@2";

const BASE = "https://raw.githubusercontent.com/joaopbini/feriados-brasil/master/dados/feriados";
const TIPOS = ["nacional", "estadual", "municipal"] as const; // facultativo é ponto facultativo, não feriado
const FIXOS: [number, number, string][] = [
  [1, 1, "Ano Novo"], [21, 4, "Dia de Tiradentes"], [1, 5, "Dia do Trabalho"], [7, 9, "Independência do Brasil"],
  [12, 10, "Nossa Senhora Aparecida"], [2, 11, "Dia de Finados"], [15, 11, "Proclamação da República"],
  [20, 11, "Consciência Negra"], [25, 12, "Natal"],
];

type Linha = { data: string; ano: number; nome: string; tipo: string; uf: string; codigo_ibge: string; projetado?: boolean };
type Bruto = { data?: string; nome?: string; tipo?: string; uf?: string; codigo_ibge?: string | number };

const iso = (a: number, m: number, d: number) => `${a}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}`;

export function normalizar(bruto: Bruto[]): Linha[] {
  const saida = new Map<string, Linha>();
  for (const r of bruto) {
    const tipo = String(r.tipo ?? "").toUpperCase();
    const m = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(String(r.data ?? ""));
    if (!m) continue;
    const [d, mes, ano] = [Number(m[1]), Number(m[2]), Number(m[3])];
    const teste = new Date(Date.UTC(ano, mes - 1, d));
    if (teste.getUTCFullYear() !== ano || teste.getUTCMonth() !== mes - 1 || teste.getUTCDate() !== d) continue;
    let uf = String(r.uf ?? "").toUpperCase();
    let ibge = String(r.codigo_ibge ?? "").trim();
    const nome = String(r.nome ?? "").trim();
    if (!nome || !["NACIONAL", "ESTADUAL", "MUNICIPAL"].includes(tipo)) continue;
    if ((tipo === "ESTADUAL" && !/^[A-Z]{2}$/.test(uf)) || (tipo === "MUNICIPAL" && !/^\d+$/.test(ibge))) continue;
    if (tipo !== "MUNICIPAL") ibge = "";
    if (tipo === "NACIONAL") uf = "";
    const linha = { data: iso(ano, mes, d), ano, nome, tipo, uf, codigo_ibge: ibge ? ibge.padStart(7, "0") : "" };
    const chave = [linha.data, linha.tipo, linha.uf, linha.codigo_ibge].join("|"); // a chave única é a mesma do banco
    if (!saida.has(chave)) saida.set(chave, linha);
  }
  return [...saida.values()];
}

export function pascoa(ano: number): [number, number] {
  const a = ano % 19, b = Math.floor(ano / 100), c = ano % 100;
  const d = Math.floor(b / 4), e = b % 4;
  const g = Math.floor((b - Math.floor((b + 8) / 25) + 1) / 3);
  const h = (19 * a + b - d - g + 15) % 30;
  const i = Math.floor(c / 4), k = c % 4;
  const l = (32 + 2 * e + 2 * i - h - k) % 7;
  const n = h + l - 7 * Math.floor((a + 11 * h + 22 * l) / 451) + 114;
  return [Math.floor(n / 31), (n % 31) + 1]; // [mês, dia]
}

function nacionaisCalculados(ano: number): Linha[] {
  const brutos: Bruto[] = FIXOS.map(([d, m, nome]) => ({ data: `${String(d).padStart(2, "0")}/${String(m).padStart(2, "0")}/${ano}`, nome, tipo: "NACIONAL" }));
  const [m, d] = pascoa(ano);
  const sexta = new Date(Date.UTC(ano, m - 1, d - 2));
  brutos.push({ data: `${String(sexta.getUTCDate()).padStart(2, "0")}/${String(sexta.getUTCMonth() + 1).padStart(2, "0")}/${ano}`, nome: "Sexta-Feira Santa", tipo: "NACIONAL" });
  return normalizar(brutos);
}

// Datas que andam com a Páscoa (dias a partir dela): Carnaval, Quarta de Cinzas, Páscoa, Sexta-Feira Santa e Corpus Christi.
const MOVEIS = new Set([-48, -47, -46, -2, 0, 60]);
const dias = (a: Date, b: Date) => Math.round((a.getTime() - b.getTime()) / 86400000);
const pascoaUTC = (ano: number) => { const [m, d] = pascoa(ano); return new Date(Date.UTC(ano, m - 1, d)); };

/** Ano que a fonte ainda não publicou: copia o ano anterior (data fixa no mesmo dia; data móvel acompanha a Páscoa). */
function projetar(anterior: Linha[], ano: number): Linha[] {
  const antes = pascoaUTC(ano - 1);
  const agora = pascoaUTC(ano);
  const saida: Linha[] = [];
  for (const l of anterior) {
    const [, mes, dia] = l.data.split("-").map(Number);
    const off = dias(new Date(Date.UTC(ano - 1, mes - 1, dia)), antes);
    const alvo = MOVEIS.has(off) ? new Date(agora.getTime() + off * 86400000) : new Date(Date.UTC(ano, mes - 1, dia));
    if (!MOVEIS.has(off) && alvo.getUTCMonth() !== mes - 1) continue; // 29 de fevereiro em ano não bissexto
    saida.push({ ...l, data: iso(alvo.getUTCFullYear(), alvo.getUTCMonth() + 1, alvo.getUTCDate()), ano: alvo.getUTCFullYear(), projetado: true });
  }
  return dedup(saida);
}
function dedup(ls: Linha[]): Linha[] {
  const m = new Map<string, Linha>();
  for (const l of ls) m.set([l.data, l.tipo, l.uf, l.codigo_ibge].join("|"), l);
  return [...m.values()];
}

async function doBanco(supabase: ReturnType<typeof createClient>, ano: number, tipo: string): Promise<Linha[]> {
  const saida: Linha[] = [];
  for (let de = 0; ; de += 1000) {
    const { data, error } = await supabase.from("feriados_brasil").select("data,ano,nome,tipo,uf,codigo_ibge").eq("ano", ano).eq("tipo", tipo).order("id").range(de, de + 999);
    if (error) throw new Error(error.message);
    saida.push(...(data as Linha[]));
    if (data.length < 1000) return saida;
  }
}

async function buscar(supabase: ReturnType<typeof createClient>, anos: number[], log: string[]): Promise<{ linhas: Linha[]; publicados: [number, string][] }> {
  const linhas: Linha[] = [];
  const publicados: [number, string][] = [];
  for (const ano of anos) {
    for (const tipo of TIPOS) {
      const T = tipo.toUpperCase();
      const resp = await fetch(`${BASE}/${tipo}/json/${ano}.json`);
      if (resp.status === 404) {
        if (tipo === "nacional") {
          linhas.push(...nacionaisCalculados(ano).map((l) => ({ ...l, projetado: true })));
          log.push(`${ano} nacional: calculado`);
        } else {
          const anterior = linhas.filter((l) => l.ano === ano - 1 && l.tipo === T);
          const base = anterior.length ? anterior : await doBanco(supabase, ano - 1, T);
          const novas = projetar(base, ano);
          linhas.push(...novas);
          log.push(`${ano} ${tipo}: a fonte ainda não publicou; projetado do ano anterior (${novas.length})`);
        }
        continue;
      }
      if (!resp.ok) throw new Error(`${ano} ${tipo}: fonte respondeu ${resp.status}`);
      linhas.push(...normalizar(await resp.json()).map((l) => ({ ...l, projetado: false })));
      publicados.push([ano, T]);
    }
  }
  return { linhas, publicados };
}

Deno.serve(async (req) => {
  const url = Deno.env.get("SUPABASE_URL")!;
  const supabase = createClient(url, Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!);
  const { data: ok } = await supabase.rpc("feriados_cron_ok", { p: req.headers.get("x-cron-secret") ?? "" });
  if (ok !== true) return new Response("não autorizado", { status: 401 });

  try {
    const corpo = await req.json().catch(() => ({}));
    const hoje = Number(new Date().toLocaleDateString("en-CA", { timeZone: "America/Sao_Paulo" }).slice(0, 4));
    const anos: number[] = Array.isArray(corpo?.anos) && corpo.anos.every((a: unknown) => Number.isInteger(a)) ? corpo.anos : [hoje, hoje + 1, hoje + 2];
    const log: string[] = [];
    const { linhas, publicados } = await buscar(supabase, anos, log);
    // a fonte publicou: o que tinha sido projetado para esse ano e tipo sai (a data real pode ser outra)
    for (const [ano, tipo] of publicados) {
      const { error } = await supabase.from("feriados_brasil").delete().eq("ano", ano).eq("tipo", tipo).eq("projetado", true);
      if (error) throw new Error(error.message);
    }
    for (let i = 0; i < linhas.length; i += 1000) {
      const { error } = await supabase.from("feriados_brasil").upsert(linhas.slice(i, i + 1000), { onConflict: "data,tipo,uf,codigo_ibge" });
      if (error) throw new Error(error.message);
    }
    const porTipo: Record<string, number> = {};
    for (const l of linhas) porTipo[l.tipo] = (porTipo[l.tipo] ?? 0) + 1;
    const resumo = { anos, total: linhas.length, porTipo, log };
    console.log(JSON.stringify(resumo));
    return Response.json(resumo);
  } catch (e) {
    console.error(String(e));
    return Response.json({ erro: String(e) }, { status: 500 });
  }
});
