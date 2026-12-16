-- 114: feriados do Brasil (nacionais, estaduais por UF e municipais por código IBGE). Tabela global, preenchida uma vez por ano
-- por scripts/importar_feriados_brasil.py; o sistema só lê daqui, nunca consulta serviço externo na hora de usar.
-- uf e codigo_ibge vazios ('') = "não se aplica": assim a chave única comum serve de alvo do upsert do importador.
-- Aditiva; sem acesso para anon/authenticated (só o backend, via service_role). Rollback no fim.
BEGIN;

CREATE TABLE IF NOT EXISTS public.feriados_brasil (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  data         date NOT NULL,
  ano          smallint NOT NULL,
  nome         text NOT NULL,
  tipo         text NOT NULL CHECK (tipo IN ('NACIONAL','ESTADUAL','MUNICIPAL')),
  uf           text NOT NULL DEFAULT '' CHECK (uf = '' OR uf ~ '^[A-Z]{2}$'),
  codigo_ibge  text NOT NULL DEFAULT '' CHECK (codigo_ibge = '' OR codigo_ibge ~ '^[0-9]{7}$'),
  CONSTRAINT feriados_brasil_escopo CHECK (
    (tipo = 'NACIONAL' AND uf = '' AND codigo_ibge = '') OR
    (tipo = 'ESTADUAL' AND uf <> '' AND codigo_ibge = '') OR
    (tipo = 'MUNICIPAL' AND codigo_ibge <> '')
  ),
  CONSTRAINT feriados_brasil_unico UNIQUE (data, tipo, uf, codigo_ibge)
);
CREATE INDEX IF NOT EXISTS feriados_brasil_ibge_idx ON public.feriados_brasil (codigo_ibge, data) WHERE tipo = 'MUNICIPAL';

ALTER TABLE public.feriados_brasil ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.feriados_brasil FROM PUBLIC, anon, authenticated;
GRANT ALL ON public.feriados_brasil TO service_role;

COMMIT;

-- ROLLBACK: DROP TABLE IF EXISTS public.feriados_brasil;
