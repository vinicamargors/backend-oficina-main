-- 116: feriados projetados. Ano que a fonte ainda não publicou ganha estaduais/municipais copiados do ano anterior
-- (data fixa no mesmo dia; Carnaval, Sexta-Feira Santa e Corpus Christi acompanham a Páscoa) e nacionais calculados.
-- A coluna marca essas linhas: quando a fonte publica, a Edge Function importar-feriados apaga as projetadas do ano e tipo
-- e grava as reais. Aplicada em produção em 15/12/2026.
alter table public.feriados_brasil add column if not exists projetado boolean not null default false;

-- Rollback: alter table public.feriados_brasil drop column projetado;
